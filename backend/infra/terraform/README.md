# Moriton Non-Production Clinical infrastructure

This Terraform code prepares a Non-Production-only Clinical UAT slice in Sydney, `ap-southeast-2`, as the temporary Region choice. Seoul, `ap-northeast-2`, remains the intended target once the account supports it. The code and manifest keep those Regions separate by environment. No AWS resources are created until an operator runs the reviewed deployment gate and applies an approved saved plan. The manifest remains `PENDING`; Moriton must approve the UAT Region, exact resource allowlist, quantity ceilings, destructive-change rules, account, and network values before the gate will permit a plan.

## What is included

Reusable modules are provided for IAM/KMS, VPC and endpoints, private PostgreSQL RDS, S3, ECR, CodeBuild, Cognito, SQS/DLQs, ECS/Fargate, ALB/ACM/Route 53, WAF, CloudFront, CloudTrail, logs/alarms/backups, and the Non-Production RDS/ECS schedule. The Non-Production root calls only the foundation modules and the Clinical slice. Cognito, queues, application S3, ALB/DNS, WAF, CloudFront, CloudTrail and backup plan remain optional modules; they are not part of the initial deployment unless separately approved and wired into the root.

The starter network has private application subnets, isolated database subnets, no public subnets, and no NAT Gateway. It creates ECR, CloudWatch Logs and Secrets Manager interface endpoints and an S3 gateway endpoint so private Fargate tasks can pull images, write logs, and read secrets. Interface endpoints have hourly and data processing charges. Add NAT only after an explicit cost and network approval.

RDS storage is validated at a minimum of 20 GiB for standard PostgreSQL RDS. The earlier 4 GB proposal cannot be applied as RDS allocated storage. The proposed `db.t3.small` class is also not silently assumed: enter it only after the client confirms it, along with engine version, backup retention, deletion behavior and snapshot name. The Clinical service requires a separate approved CPU/memory pair; none is hard-coded.

## GitHub source and image path

The application is already in the GitHub repository. Do not upload a ZIP or copy source files into ECR. The CodeBuild project is configured with the approved GitHub repository URL, branch and AWS CodeConnections connection. When a push reaches that branch, the webhook starts CodeBuild; CodeBuild clones that revision and reads `backend/buildspec-clinical.yml` from the repository.

The buildspec builds `backend/services/clinical/Dockerfile` using `backend/services/clinical` as its context, logs into the account's private ECR repository, and pushes an immutable tag equal to `CODEBUILD_RESOLVED_SOURCE_VERSION` (the source commit). ECR scans on push and rejects tag reuse. The CodeBuild role can publish only to the one Clinical Non-Production repository. After a successful build, use the CodeBuild log output to record the account-local ECR URI, commit tag and image digest. Enter the digest-pinned image URI into the approved `clinical_service.image_uri` value for deployment; do not deploy `latest`.

The CodeConnections connection must be created/authorized for the approved GitHub organization/repository by a Moriton-authorized owner before the webhook can read source. The webhook listens only for pushes to the configured branch. The existing GitHub Actions workflow is for repository quality checks; it is not the AWS image publisher.

## Deployment order

### 0. Bootstrap and review

1. Confirm the AWS account ID, named deployment role, GitHub repository/branch, CodeConnections authorization, Sydney Availability Zones for UAT, non-overlapping VPC/subnet CIDRs, owner, cost center, log retention and spending limit with Moriton.
2. Create a dedicated versioned S3 bucket for Terraform state in the approved account/Region, block public access, enable server-side encryption, and restrict access to the Non-Production deployment role. `backend.hcl.example` is a template; replace its bucket placeholder and preserve its unique key and lockfile setting. The state bucket is a bootstrap prerequisite and is not managed by this root stack.
3. Copy `backend.hcl.example` to a private local `backend.hcl`; do not commit credentials, state, `.tfvars`, plan files, or approval records. Initialize with `terraform init -backend-config=backend.hcl` from `environments/nonproduction` using the named Non-Production role.
4. Have the client approve the manifest's resource types, maximum counts by environment, required properties/tags and destructive-change rules. Keep Production ceilings separate. Do not turn `approval_status` to `APPROVED` until the owner has signed those values.
5. Supply approved values through a private variable file. `aws_account_id` must be the Non-Production account; the provider refuses a different account. Do not put passwords or secret values in Terraform variables.

### 1. Foundation apply: KMS, network, logs, ECR, CodeBuild and roles

Set `rds_settings = null` and `clinical_service = null`. The first approved plan creates the KMS key, VPC and subnets, isolated DB route table, private application route table, security groups/endpoints, Clinical log group, immutable/scanning ECR repository, GitHub-connected CodeBuild project, and minimal ECS roles. It does not create RDS or an ECS service. Review that plan for account/Region, CIDRs, endpoint charges, IAM scope, tags and absence of NAT/public subnets before approval.

Run the saved-plan gate from the Terraform root after backend initialization:

```sh
python3 ../../../../tools/terraform_deployment_gate.py prepare \
  --directory . \
  --manifest ../../approved-manifest.example.json \
  --environment nonproduction \
  --output-dir /secure/path/nonproduction-plan \
  --var-file /secure/path/nonproduction.tfvars
```

The command order is `terraform validate` → saved plan → plan JSON → policy checks → SHA-256. Send the plan summary and hash to the authorized reviewer. Record approval in the approval JSON with matching manifest hash and plan hash. Then apply exactly that saved plan:

```sh
python3 ../../../../tools/terraform_deployment_gate.py apply \
  --directory . \
  --manifest ../../approved-manifest.example.json \
  --environment nonproduction \
  --output-dir /secure/path/nonproduction-plan \
  --approval /secure/path/nonproduction-approval.json
```

The gate applies the plan file; it does not create a new plan during apply. Approval JSON records an approval but does not cryptographically authenticate the approver. Keep the plan and approval in the client's protected review/approval system and permit only authorized reviewers to create them.

### 2. RDS apply

After Stage 1 has completed and Moriton has confirmed that subnet routes and the VPC CIDR are correct, set `rds_settings` to the approved PostgreSQL engine version, instance class, at least 20 GiB storage, master username, backup retention, deletion protection and final snapshot identifier. Keep `clinical_service = null`. The root enables PostgreSQL ingress only from the Clinical task security group, creates a DB subnet group across the isolated subnets, enables storage encryption with the customer-managed KMS key, sets `publicly_accessible = false`, and creates a managed master password in Secrets Manager. The master secret is for administration/bootstrap; the application must use a separate least-privilege database login and its own secret. Encrypt the app secrets with the same approved KMS key: the ECS execution role is granted `kms:Decrypt` only on that key and only through Secrets Manager, and its role is included in the KMS key policy.

Review the second saved plan for private DB subnets, only the Clinical security-group source on TCP 5432, encryption, Single-AZ, storage size, backup retention, no public access, and all charges. Apply only after the same approval/hash gate. Create the Clinical runtime and migration database-login secrets in Secrets Manager through the approved procedure; pass only their ARNs to Terraform, never the secret values.

### 3. Build/publish the image

Once the ECR repository, CodeBuild project, GitHub connection and build role exist, make the source changes in GitHub and merge/push to the approved branch. CodeBuild automatically starts from the webhook. Check **CodeBuild → Build projects → `moriton-nonprod-clinical-image` → Build history → build → Phase details/Logs**. A successful build prints the ECR URI, immutable Git commit tag, digest and source revision. Check **ECR → Private registry → Repositories → `moriton-nonprod-clinical` → Images** and confirm the same tag/digest and scan result. Record these as the release evidence. To rerun, make a new commit; immutable tags cannot be overwritten.

### 4. Deploy one Clinical task, then migrate

First confirm the service configuration is production-safe for Non-Production, the approved health path responds, and synthetic data is used. Odoo, Call24, imaging and all unrelated integrations remain off. The repository still lacks the approved real identity-provider signature/session implementation; keep the service inaccessible to Moriton and the internet until that behavior is completed and accepted.

Set `clinical_service` only after RDS and image build are ready. Use the digest-pinned URI, client-approved Fargate CPU and memory, runtime DB URL secret ARN, separate migration DB URL secret ARN, Django secret ARN, and explicit internal allowed hostnames. Add scheduler values only when the client has approved the start/stop windows in Moriton's operating time zone, override principals and alert recipients. Without those values, omit the schedule and perform no automated start/stop.

Review/apply the next saved plan. It creates one Fargate cluster, a service with `desired_count = 0`, an application task definition, and a separate one-shot migration task definition. The task runs in private application subnets with no public IP; its security group has no unsolicited inbound path. The execution role can pull only this ECR repository, write only this service's logs and retrieve only the provided secret ARNs. The application task role starts with no AWS API permissions. If private endpoints are not available/working, stop before launching tasks; do not make RDS public or enable NAT without approval.

Run database migrations as a one-shot Fargate task using the migration task definition in the same private subnets/security group and the approved migration secret. For the current UAT configuration, an authorized operator can run `aws ecs run-task --cluster <cluster-arn> --launch-type FARGATE --task-definition <migration-task-definition-arn> --network-configuration 'awsvpcConfiguration={subnets=[<private-app-subnet-1>,<private-app-subnet-2>],securityGroups=[<clinical-security-group-id>],assignPublicIp=DISABLED}' --region ap-southeast-2`, then inspect the task's exit code and CloudWatch stream. The Terraform outputs include those subnet and security group IDs. Then start the service only for an approved development window by updating desired count to 1 through the approved operational procedure. Terraform ignores desired-count drift so scheduled/manual daily changes are not reset by later plans. Confirm the ECS task is `RUNNING`, health check passes, logs appear, and a synthetic DB/application smoke check succeeds through an approved in-VPC runner or VPN. There is no public listener in this slice. Browser/API access requires an approved ALB, TLS/DNS and WAF setup first.

## Schedule behavior (optional, Non-Production only)

When the schedule object is supplied, EventBridge Scheduler uses the client-approved `schedule_timezone` (independent of the AWS Region) to start Step Functions. Start checks RDS state, starts it if stopped, waits until available, then sets Clinical ECS desired count to one and waits for a running task. The daily stop workflow checks the approved one-time UAT override, scales ECS to zero, waits for running/pending tasks to clear, then stops RDS. The workflow runs every day so RDS's automatic restart after seven consecutive stopped days is caught. It never targets Production. SNS email subscriptions require recipients to confirm their subscription. Schedule failures publish to the alert topic.

The weekday start expression, daily stop expression, Moriton operating time zone, business hours, exact extension process and override role principals are client inputs, not defaults. Manual UAT extension uses a time-bounded UTC expiry in the SSM parameter; the client supplies a controlled operator role. Verify workflows and alerts with an agreed development window before relying on them.

## Remaining approval/implementation gates

- Complete the manifest with Moriton-signed environment resource-type allowlists and maximum resource/change counts. The gate blocks while it is `PENDING`.
- Confirm the 20 GiB RDS minimum instead of 4 GB and approve the actual class, PostgreSQL version, backups, snapshot and retention settings.
- Approve Sydney as the temporary UAT Region (or keep the deployment blocked), plus VPC CIDRs, AZs, task CPU/memory, log retention, start/stop hours, budget, and authorized access/override/notification identities. Restore Seoul as the Non-Production default only after the owner enables that Region for the account and the client approves the change.
- Bootstrap the encrypted/versioned remote-state bucket and authorize the GitHub CodeConnections source.
- Implement and approve the real authentication/session verification before any external access. Add an approved ALB/TLS/DNS path and associate the WAF module before exposing the service; approve its managed rules and per-IP rate limit first.
- The CloudFront module is separate and requires an explicitly configured `us-east-1` provider for its ACM viewer certificate. Its required price class must include Asia Pacific; no CloudFront resources are created in the Clinical first slice.

## Static verification status

The repository's Terraform CLI is not available in the current development environment, so `terraform fmt`, `terraform init`, `terraform validate`, plan generation, policy evaluation against a real plan, and AWS deployment have not been performed here. Review the complete plan in Moriton's approved account before any apply.
