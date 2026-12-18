# Inpatient assessment and priority workflow

This implementation introduces a branch-scoped inpatient episode, mandatory daily assessment snapshot, advisory P1–P4 recommendation, and append-only veterinarian review history. The recommendation is not a final clinical decision and never initiates treatment. No priority is assigned to a newly admitted horse before its first complete assessment.

## Permission grants

Grant the following through the approved identity/branch permission process:

- `inpatient.read`: list active episodes and assessment history.
- `inpatient.manage`: admit/discharge episodes.
- `inpatient.assessment.create`: submit a complete daily assessment.
- `inpatient.priority.review`: confirm or change the latest recommendation.
- `inpatient.priority.downgrade`: additional permission for a downgrade; map only to Moriton's approved senior clinical approvers.
- `inpatient.flags.chief_veterinarian`: edit commercial/VIP flags; map only to the Chief Veterinarian role.
- `inpatient.priority_list.generate`: generate a next-day priority-list snapshot.
- `inpatient.priority_list.approve`: approve a complete list; map to the client-approved approver role.
- `inpatient.priority_list.publish`: publish an approved list and queue a notification intent.
- `inpatient.assignment.manage`: assign/reassign a primary inpatient veterinarian.
- `registry.read`: populate the horse selector for new admissions.

Map `inpatient.assessment.create` to treating veterinarians responsible for the horse. Map `inpatient.priority.review` only to the Senior Veterinarian and Chief Veterinarian. Map `inpatient.priority.downgrade` only to the approved senior-clinician approver(s); map `inpatient.flags.chief_veterinarian` only to the Chief Veterinarian. The code cannot establish which IdP groups correspond to those Moriton roles. Do not grant these permissions until that mapping is approved.

## Explicit questionnaire interpretation defaults

- The specific condition rows answered P1 are treated as P1 recommendation triggers. The separately listed numeric vital-sign thresholds require at least two simultaneous abnormal findings before they contribute a P1 recommendation, because the questionnaire says one criterion alone should not produce P1.
- At least two selected deterioration symptoms contribute a P2 recommendation.
- “Several” means at least two distinct selected condition/rule flags for the P2-to-P1 and P3-to-P2 rules.
- The 7-day lower end of Moriton's 7–10 day stability range is the minimum stability period before a P1/P2 downgrade may be reviewed. A downgrade still requires an authorized vet decision and reason.
- The listed thresholds (respiratory rate 40+, heart rate 60+, temperature 39°C+) are inclusive.

These are disclosed implementation defaults, not hidden clinical policy. Every result remains marked for veterinary review. Moriton should confirm or revise them before relying on recommendations operationally. The pain-scoring method is intentionally not implemented because the questionnaire says one has not been selected.

## Defaults and current workflow

- API routes: `/api/v1/inpatient/episodes`, `/api/v1/inpatient/episodes/{id}/assessments`, `/api/v1/inpatient/assessments/{id}/review`, and episode actions.
- Assessment dates use the configured branch IANA timezone (default `Asia/Ulaanbaatar`). Assessment snapshots include the questionnaire's mandatory daily fields and the structured rule inputs.
- New P1 recommendations create an audit notification intent. Actual messages are not sent because named people, on-call substitutions, and channels are not configured.
- The dashboard supports episode creation, assessments, recommendation review, discharge, and commercial/VIP flag updates.
- The active queue includes deterministic workload-based assignment suggestions: current on-shift practitioners first, then continuity, active inpatient count, upcoming appointment count, and name. Optional `INPATIENT_REQUIRED_QUALIFICATION_CODES` is a comma-separated list; empty means no global qualification filter because the questionnaire does not define job-specific qualification mappings. Every assignment is still server checked for active practitioner and current shift and audited.
- Next-day priority lists are versioned snapshots. They sort by priority, deterioration, surgery required tomorrow, then longest waiting time. They display transport duration and pain severity for clinician tie-breaks; no direction or pain scale was specified. Any active episode lacking that day's assessment or vet decision locks approval. Generate again after blockers are resolved to create a fresh revision.
- Defaults for schedule display are 18:00 assessment deadline and 18:30 generation, interpreted in the branch timezone. The management command supports idempotent scheduled generation. Configure one EventBridge ECS task per branch at 18:30 in that branch's IANA timezone, passing the organization, branch and approved automation actor UUIDs. There is no automatic discovery of branches or Moriton AWS schedule/actor configuration in this repository.
- Approval and publishing are separate permissions. Publishing creates an outbox notification intent with role-based recipients; P1 assessments and commercial-flag changes also queue intents. Delivery remains pending until Moriton supplies recipient resolution, channels, escalation/on-call rules, and a notification consumer/transport. No external message is sent by these changes.
- The dashboard supports assignment suggestions, list generation, blocker visibility, approval, and publish actions. New observations affect the live queue immediately; a saved list remains an immutable snapshot and a new revision must be generated to recalculate it.
- Service durations from the questionnaire are not automatically inserted as appointment configuration. Ranges and values such as “60+ minutes” need Moriton-confirmed default booking durations and resource/qualification mapping first.
- Appointment overlaps now produce warnings and are allowed through request, assignment, confirmation, and rescheduling. The server returns and audits the conflicts. This follows Moriton's latest answer and replaces the former hard-block behavior; no additional conflict override permission is required.

## Moriton confirmations still needed

- Which identity-provider groups/users correspond to treating veterinarian, senior veterinarian, Chief Veterinarian, Head of Clinical Services, priority-list approver, and automation actor? Which role may approve and publish the list?
- Confirm notification recipients, on-call replacement/escalation order, channels, contact source, and AWS queue/consumer for P1 alerts, commercial-flag alerts, and published lists.
- Confirm whether 18:00/18:30 are branch local, whether generation targets the next day, and whether one schedule is needed for each branch.
- Provide real appointment service names, approved durations, prep/recovery buffers, required qualifications/resources, and assignment approval rules. QA service values are only fixtures.
- Confirm transport-duration ordering and define the pain scale/ordering. Until then both values are shown for clinician tie-break without automation.
- Confirm provisional vital thresholds, the two-abnormality P1 rule, “several” meaning two, seven-day downgrade default, and questionnaire condition-to-priority mapping before operational use.

## Synthetic QA data

The guarded `seed_clinical_workflow_demo` command creates two branch-owned services (20-minute general exam with 5-minute prep/recovery; 30-minute X-ray with 5-minute prep and 10-minute recovery), 14 days of synthetic 08:00–18:00 hours, two synthetic veterinarians and qualifications, an X-ray resource, an overlapping appointment pair, three assessed/reviewed P1/P3/P4 inpatient cases, and one unassessed case to verify list locking. All records are labeled QA. It does not create users or grant permissions. The branch should be non-production; configure its timezone or use the fallback `Asia/Ulaanbaatar`.

Set `MORITON_ENVIRONMENT` to `qa`, `uat`, `test`, `staging`, `development`, `dev`, or `nonproduction`. ECS command override must be an argument array (not a JSON string inside an array):

```json
["python", "manage.py", "seed_clinical_workflow_demo", "--organization-id", "<ORG_UUID>", "--branch-id", "<BRANCH_UUID>", "--actor-id", "<EXISTING_USER_UUID>", "--confirm-nonproduction"]
```

Use the same backend image and database/network/security groups as the Clinical service. A separate existing user must have permissions granted through the approved identity process. For the scheduled list-generation ECS task, use:

```json
["python", "manage.py", "generate_inpatient_priority_list", "--organization-id", "<ORG_UUID>", "--branch-id", "<BRANCH_UUID>", "--actor-id", "<APPROVED_AUTOMATION_ACTOR_UUID>"]
```

## Manual verification

1. Deploy the matching backend and frontend. Run the Clinical ECS one-off migration task using command override `python`, `manage.py`, `migrate`, `--noinput` as four separate arguments; confirm migration `0029_inpatient_priority_list` succeeds.
2. Run the seeder only against QA/UAT/non-production and the intended branch. Sign in as an existing user with `inpatient.read`, `registry.read`, `inpatient.manage`, `inpatient.assessment.create`, `inpatient.priority.review`, `inpatient.assignment.manage`, `inpatient.priority_list.generate`, `inpatient.priority_list.approve`, and `inpatient.priority_list.publish` as needed. Role grants are not added by the seeder.
3. In appointment configuration, verify QA General Examination and QA X-ray appear with their durations/buffers. In roster, verify the two QA vets, their qualification codes, the X-ray resource, and the 08:00–18:00 test hours for the next 14 days. Request availability for the next day around 10:00. The seeded overlapping appointment pair should produce a conflict warning while keeping the slot visible.
4. Open Inpatient care. Verify QA P1, P3, and P4 examples and the unassessed QA case. Generate the next-day list. It must be `LOCKED` with the incomplete horse as a blocker. The reviewed cases should be ordered by priority; commercial flags must not alter clinical order.
5. Record a complete daily assessment for the incomplete case and review its recommendation. Generate another revision. It should move to `PENDING_REVIEW` with no missing-assessment/review blockers. Approve it with the approver permission, then publish it with the publish permission. Confirm the dashboard reports that a notification intent was queued; do not expect delivery until transport and recipients are configured.
6. Select Assign veterinarian on a case. Verify suggestions identify on-shift vets and display continuity/workload; with no qualification setting, the page says no qualification filter is configured. Assignment should increment the episode version and create an audit event. A stale version must be rejected.
7. Run `generate_inpatient_priority_list` twice for the same local day. The first invocation creates a revision; the second reports the existing revision without duplicating it. Schedule this command in EventBridge at 18:30 using the branch timezone after the client approves the automation identity and schedule target.
8. Inspect P1/commercial flag/list notification intents in the outbox. These are pending delivery contracts, not sent email/SMS/push notifications. Confirm the Moriton questions at the end of the document before enabling external messaging or applying real-clinic service values.

## Migration

Apply migrations `0028_inpatient_priority_workflow` and `0029_inpatient_priority_list` using the Clinical one-off ECS migration task after deploying the matching backend image. Migration 0029 creates the branch-RLS-protected list snapshot table.
