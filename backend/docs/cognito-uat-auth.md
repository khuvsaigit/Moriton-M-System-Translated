# Cognito bearer authentication for Clinical UAT

The browser obtains a Cognito access token with Authorization Code + PKCE and sends it as `Authorization: Bearer <token>` to the same-origin `/api/v1/*` routes. The Clinical API validates the signature against the User Pool JWKS, checks issuer, expiry, `token_use=access`, and the configured app client ID, then resolves `sub` through `CognitoIdentityLink`. Authorization is loaded from the linked active `ServiceMembership`; token claims and browser fields never grant Moriton permissions.

## ECS configuration

Set these non-secret task environment values for the Clinical service:

- `MORITON_COGNITO_ISSUER`: `https://cognito-idp.<region>.amazonaws.com/<user-pool-id>` (no trailing slash)
- `MORITON_COGNITO_APP_CLIENT_ID`: the public Cognito app client ID

The UAT issuer must use the same Region and User Pool as the frontend Cognito app client. The task needs approved outbound HTTPS access to the issuer's `/.well-known/jwks.json` endpoint for initial key retrieval and key rotation. The current no-NAT endpoint set does not include Cognito; approve an appropriate VPC endpoint or other controlled egress before relying on online JWKS retrieval.

## Database migration and one-user enrollment

Deploy the updated image, then run `python manage.py migrate --noinput` once using the approved migration task. Obtain the user's Cognito `sub` from the authorized User Pool user record. Do not place an access token, password, or client secret in a command or log.

Run `python manage.py provision_cognito_membership` as a controlled one-off ECS task with the configured task environment and explicit approved values:

```text
--issuer https://cognito-idp.<region>.amazonaws.com/<user-pool-id>
--subject <cognito-sub>
--organization-id <approved-organization-uuid>
--branch-id <approved-branch-uuid>
--role <approved-role>
--permission <approved-permission>
```

Repeat `--permission` only for each client-approved permission. The command creates a UUID actor if `--actor-id` is omitted, creates the membership, and links the Cognito subject. It refuses to silently overwrite different permissions or an existing subject link. Use `python manage.py revoke_cognito_identity --issuer <issuer> --subject <cognito-sub>` to disable a link. Branch switching is not supported by this initial one-subject/one-scope mapping.

## Runtime and permissions

The API role used by the Clinical task must be able to read the identity link and the tenant-scoped `ServiceMembership` table. The token's verified subject maps to one active organization/branch/role; permissions are fetched from the current database membership on each request. This makes membership deactivation effective without waiting for the access token to expire.

The frontend reveals Lead/Call Intake UI according to the returned server permissions. Examples include `lead.read`, `lead.create`, `reception.read`, and `call24.intake.create`; assign only the permissions Moriton approved. Empty queues remain empty until approved synthetic UAT records are created.
