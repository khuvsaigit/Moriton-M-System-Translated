# Moriton M System — Engineering Handover

**Repository:** `Moriton-M-System-Translated`  
**Snapshot date:** 28 December 2026  
**Purpose:** operational and technical handover based on the checked-in repository and project threads available in Codex.

## 1. Scope and source of truth

The project threads establish the intended sequence and history: the legacy Firebase application came first; the team then added a backend foundation with three service boundaries; R1/R2 focused on identity and administration, horse/owner registration, intake, audit and reception; later work added appointments, roster, inpatient priority and selected pharmacy, screening, imaging and integration foundations. The client release tracker defines R1 through R11. The latest reviewed UI thread also records UAT activity, including synthetic inpatient assessment and priority review, appointment follow-up and waiting-room checks.

This document distinguishes **implemented in the current repository** from **planned, prototype, locally gated, or dependent on client/vendor setup**. A thread or design document can describe a target that is not yet operational. Current source, migrations, routes and README constraints take precedence when stating implementation status. The repository README also says the backend is a separate foundation and does not silently dual-write to the legacy Firebase application.

The client requested generic terminology for the former call-provider integration. This handover therefore says **external call-intake provider** in narrative text. Some existing identifiers, URLs, event names, filenames and Django classes still use the provider's former name; those literal names are listed accurately in the file inventory and schema section so engineers can find them. Renaming them would require coordinated migration and contract changes and is not part of this documentation task.

## 2. Product and release context

The intended product is a horse-clinic operations system for reception, clinicians, pharmacy, diagnostics, finance and administrators. The client's release plan is:

| Release | Scope | Current repository evidence |
|---|---|---|
| R1 | Platform foundation, identity, branch/admin, audit, permissions, independent services and delivery controls | Three Django service projects, local Compose/PostgreSQL, identity and scope models, RLS migrations, API contracts and Terraform modules exist. Production identity verification and AWS activation are gated. |
| R2 | External call intake, horse/owner registration, visit intake, duplicate review and audit | Clinical registry/contact/party/intake/visit models and API/UI paths exist. CSV preview and event-driven local import exist in Integrations. Identity candidate hints require staff selection. |
| R3 | Appointment booking, reschedule/cancel, roster, qualifications, clash checks and workload | Appointment, service configuration, branch hours, practitioner shifts/qualifications/resources, server availability and action routes exist. Calendly delivery, customer notifications and some business rules are gated/configuration-dependent. |
| R4 | Screening, emergency and isolation | Versioned screening forms, answers and review queue exist. Full approved emergency/isolation workflow is not evidenced as complete. |
| R5 | Examination, diagnosis and approvals | Visit assignments and draft clinical note revisions exist. The models intentionally remain draft-oriented; signed clinical notes and full approval/addendum lifecycle are not evidenced as complete. |
| R6 | Laboratory and clinical documents | No dedicated laboratory app/model set is present in the current backend tree. Legacy `lab.js` exists. |
| R7 | Diagnostic imaging | Separate Imaging service has DICOM study/series/instance, quarantine/archive metadata, reports/annotations and UID/checksum validation. Actual S3 worker/upload/resume/viewer runtime is not evidenced as complete. |
| R8 | Pharmacy and ERP inventory integration | Clinical prescription, physical issue, administration and correction-intent models/routes exist. Integrations ledger and ERP adapter/simulator exist; production ERP writes and stock reconciliation are gated. |
| R9 | Billing, deposits, approvals and departure | Charge provenance and per-visit financial workflow state exist. Complete invoice/payment/refund/departure policy and production ERP reconciliation are not evidenced as complete. |
| R10 | Inpatient and field workflows | Inpatient episodes, daily assessment, priority review/list and assignment flows exist. Offline field synchronization and full medication/handover process are not evidenced as complete. |
| R11 | Reporting, migration and operations | Audit and deployment/security controls exist; legacy backup/migration profile is documented. Full agreed reporting and migration execution are not evidenced as complete. |

## 3. Architecture and runtime boundaries

### 3.1 Services

1. **Clinical Operations** (`backend/services/clinical`) owns the clinical PostgreSQL database and the current registry/reception/visit/appointment/screening/pharmacy/inpatient/financial workflow data. It is a Django application with API routes in `registry`.
2. **Integrations** (`backend/services/integrations`) owns its ledger database. It contains the external call-intake CSV/provider boundary, inbox/outbox and operation state, plus the ERP adapter and simulator.
3. **Imaging** (`backend/services/imaging`) owns imaging metadata and its database. It models DICOM study → series → instances, report/annotation revisions, and import status.

Each service has its own Docker build, Django configuration, requirements and migrations. `backend/compose.yaml` runs local service processes and PostgreSQL databases. Terraform describes AWS building blocks including VPC, ECS/Fargate, RDS, S3, SQS/DLQ, Cognito, KMS, ALB/CloudFront, WAF, logging and deployment resources. The architecture documents target a three independently deployable service model with separate logical databases; this should not be read as proof that production resources are currently deployed or fully accepted.

### 3.2 Frontend and legacy boundary

The repository is **not currently a React/TypeScript frontend**. The original root app is a static HTML/CSS/JavaScript application with Firebase modules. The newer R1–R3 integration is embedded in `index.html` and uses `p1-ui.mjs` to call Clinical APIs through a separate local API session bridge. `backend-workbench.html` and `backend-preview.html` are developer/demo surfaces. Most legacy pages continue to use Firebase; the API-backed registration/appointment/workbench flows use the local backend session. The legacy login alone does not authorize Clinical API requests.

### 3.3 Cross-service communication

Services define versioned OpenAPI and JSON event contracts. The design uses transactional outboxes, inbox receipts, correlation/causation IDs, aggregate versions and durable operation records for retries and reconciliation. These provide an explicit boundary; they do not imply every live transport/worker is configured. Clinical records do not use cross-service database foreign keys. Cross-service references are UUIDs/remote identifiers in payloads and projections.

## 4. End-to-end workflows

### 4.1 Sign-in, scope and authorization

1. The legacy shell sign-in and the backend session are separate. The frontend establishes a short-lived API session; local mock authentication is only available with explicit development configuration and is unavailable when `DJANGO_DEBUG=0`.
2. Backend identity is mapped to an actor and active `ServiceMembership` within organization and branch. A Cognito subject link is an identity lookup, not an authorization grant.
3. The API checks permission for each action and applies organization/branch scoping. PostgreSQL RLS migrations add database-level tenant protection. Branch profile is display/configuration metadata and does not create membership or grant access.
4. Sensitive operations emit append-only audit evidence. Version checks and idempotency keys protect updates/requests from stale or duplicate submissions.

The Clinical code includes Cognito access-token signature/issuer/expiry/token-use/client validation and maps the verified subject to an active Moriton membership. Deployment still requires the approved pool/app-client settings and network reachability to the User Pool JWKS endpoint; service assertion trust and device assurance remain subject to their contracts/approval gates. The local mock session remains a separate development-only path.

### 4.2 Horse registration, contact parties and visit intake

1. Reception searches contacts and horse identifiers within authorized branch scope. Candidate matches are suggestions; staff confirm the identity. No automatic merge occurs.
2. A registration-intake request creates or selects the horse and contacts, records owner/representative/payer/trainer roles, identifier/microchip and reception history transactionally. `HorseIdentifier` is uniquely scoped by org/branch/type/issuer/value. A horse can have multiple party roles over validity windows.
3. A `ReceptionTask` represents an intake and retains source identity/revision, local source-time text, labels and payload details. A human may assign/link/resolve it. Each task and transition can be audited/history-tracked.
4. Visit registration is a separate action, not an automatic side effect of horse registration. A branch sequence yields a unique slip number. `Visit` references `Horse`; arrival is recorded later with actor/time.
5. External call-intake CSV preview validates rows without writing. The local import command can persist batch/row ledger data and publish versioned outbox messages; Clinical consumes idempotently into reception tasks. It does not automatically match a horse or create a visit. Manual call intake/lead handling is also separate from this provider CSV path.

### 4.3 Lead management and appointment lifecycle

1. A lead is a customer journey, separate from each incoming reception task. Staff can create/update/assign it, link one or more intakes and append contact/status activities. Follow-up due dates support an overdue indicator. Closing requires a reason.
2. Appointment request may reference a horse, lead, visit, practitioner and resource. Service bundle duration plus configured preparation/recovery buffers, branch hours, practitioner availability/qualifications, resource requirements and hard overlaps feed server-side availability/conflict checks.
3. Assignment may remain pending until approval. Confirm, arrive, reschedule, cancel, no-show and complete transitions carry permissions, reasons/actor/time and audit. Rescheduling clears confirmation and requires fresh confirmation. Appointment confirmation/arrival can advance the linked lead and append its timeline.
4. Follow-up queue is branch-scoped; due-time gating can disable completion until due. Calendly references/sync state and outbox intents exist, but live synchronization, notifications and retry/reconciliation need configured workers, credentials and approved policy.

### 4.4 Screening and inpatient priority

1. Screening form versions store JSON schema snapshots. A visit answer points to a form version and is revisioned; submission records actor/time. A separate review records a decision, reviewer, policy version and rationale.
2. Inpatient episode belongs to horse and optionally visit. Assessments are dated immutable snapshots with clinical-data JSON, a rule version, recommended priority and reasons. Recommendation does not replace veterinarian judgment.
3. `InpatientPriorityReview` appends a vet confirmation/override. A next-day `InpatientPriorityList` is revisioned and can be locked by incomplete assessments, pending review, approved and published. The list stores items/blockers as JSON.

The UAT thread reports that a synthetic inpatient assessment and P4 priority review saved in the deployed UAT session. This is evidence of that checked workflow only, not proof of all R4/R10 release acceptance.

### 4.5 Clinical, pharmacy and financial boundaries

Visits can have assignments and draft notes with append-only revisions. Current note status is draft; no supported signed-note deletion/rewrite workflow should be inferred. Screening, clinical signing and clearance policies remain approval-sensitive.

Prescription → prescription line → physical medication issue → medication administration is deliberately distinct. Verification is a local state. Physical issue records handed-out quantity; administration records a clinical dose and does not create another stock movement. Cancel/release/substitute/return/waste are correction intents, not automatic ERP actions. ERP operation ledger tracks uncertain external outcomes to avoid unsafe retries.

`ChargeSource` records stable charge provenance and `FinancialWorkflowState` records estimate/deposit/clearance state per visit. These are not a complete billing ledger: actual invoices, payments, refund approvals and departure rules remain policy/ERP integration work.

### 4.6 Imaging

The Imaging service’s metadata relation is `ImagingStudy` → `ImagingSeries` → `ImagingInstance`. UID and SHA-256 validation plus uniqueness/check constraints catch malformed/duplicate metadata. Instance rows retain quarantine/archive object keys and object versions, checksum, byte length, scan status and parsed metadata. Reports and annotations use immutable version numbers. The repository does not demonstrate a complete production upload/resume, scanning/processing worker, S3 access, or validated clinical viewer, so those are deployment/implementation gates.

## 5. Data models, keys and relationships

### 5.1 Key conventions

- **PK**: primary key. Nearly all domain rows use UUID PKs. A Django `ForeignKey` is physically stored as `<field>_id` and points to the referenced table PK.
- **FK**: database-enforced relation inside a service database. `PROTECT` is used frequently to preserve audit/clinical history.
- **External reference**: UUID/string field that identifies an entity owned by another service or an external identity system. It is **not** a database FK.
- `ScopedRecord` contributes `id` (UUID PK), `organization_id`, `branch_id`, `created_at`, `updated_at`, `created_by`, and `version` to its concrete models. Scope UUIDs are not foreign keys to a shared cross-service table.

### 5.2 Clinical service — model schemas

Field lists below show fields declared directly on each model; inherited `ScopedRecord` fields are as above. `?` means nullable/optional. JSON fields intentionally hold versioned/configured payloads where indicated.

| Model | Declared fields / meaning | Primary and foreign keys |
|---|---|---|
| `Contact` | `display_name`, `normalized_phone`, `email` | PK inherited; no FK |
| `BranchProfile` | `display_name`, `code`, `timezone_name` | PK inherited; unique scope `(organization_id, branch_id)` |
| `Horse` | `name`, `breed`, `tamga`, `birth_year?`, `age_precision`, `origin`, `merged_into?` | PK inherited; `merged_into` self-FK → Horse; scoped name index |
| `HorseIdentifier` | `horse`, `identifier_type`, `issuer`, `value`, `verified_at?` | PK inherited; FK `horse` → Horse; unique scope/type/issuer/value |
| `HorsePartyRole` | `horse`, `contact`, `role`, `valid_from`, `valid_to?` | PK inherited; FKs → Horse, Contact; valid time-window check |
| `ReceptionTask` | source/request/revision/version/time/call IDs/category labels/complaint/status/customer/phone/summary/intake JSON/identity status/requested time/assignee/resolved time, `linked_horse?`, `lead?`, `visit?` | PK inherited; FKs → Horse, Lead, Visit; unique scoped nonempty source request |
| `Lead` | `source`, `request_type`, `status`, `contact_name`, `phone`, `requested_service`, `summary`, `requested_at?`, `horse?`, `assigned_to?`, `closure_reason` | PK inherited; FK `horse` → Horse; assignee is actor UUID, not FK |
| `LeadActivity` | `lead`, `actor_id?`, `kind`, `channel`, `outcome`, `notes`, `next_action`, `next_contact_at?`, status before/after, `details`, `occurred_at` | UUID PK; FK → Lead; append-only timeline row |
| `ReceptionTaskHistory` | `task`, `actor_id?`, `action`, statuses before/after, `details`, `occurred_at` | UUID PK; FK → ReceptionTask |
| `BranchVisitSequence` | `organization_id`, `branch_id`, `next_number` | UUID PK; unique scope pair |
| `Visit` | `horse`, `slip_number`, `status`, `arrived_at?`, `arrival_recorded_by?` | PK inherited; FK → Horse; unique scoped slip |
| `InpatientEpisode` | `horse`, `visit?`, `status`, admitted/discharged times, `primary_practitioner_id?`, `location`, `commercial_flags`, `stable_since?` | PK inherited; FKs → Horse, Visit; practitioner ID is UUID, not FK; one active episode per horse/scope |
| `InpatientAssessment` | `episode`, `assessed_at`, `assessment_date`, `clinical_data`, recommended priority/reasons, review flag, `rule_version` | PK inherited; FK → InpatientEpisode |
| `InpatientPriorityReview` | `assessment`, `priority`, `reason`, `reviewed_at`, `reviewed_by` | PK inherited; FK → InpatientAssessment; reviewer UUID not FK |
| `InpatientPriorityList` | service/assessment dates, `revision`, `status`, JSON `items`/`blockers`, generation/approval/publish actors and times | PK inherited; no FK to individual episodes because items are JSON snapshots; unique scope/date/revision |
| `VisitAssignment` | `visit`, `practitioner_id`, `assigned_by`, `assigned_at`, `reason` | UUID PK; FK → Visit; practitioner and actor UUIDs are not FKs |
| `ClinicalNote` | `visit`, `note_type`, `status`, `version`, `created_by`, timestamps | UUID PK; FK → Visit |
| `ClinicalNoteRevision` | `note`, `revision`, `body`, `author_id`, `created_at` | UUID PK; FK → ClinicalNote; unique note/revision |
| `AuditEvent` | actor/action/aggregate type+id+version/correlation+causation IDs/details/time and scope | UUID PK; generic `aggregate_id` is not FK |
| `OutboxEvent` | message/schema version, aggregate/version, correlation/causation, payload, event/publish times, lease, attempts and scope | UUID PK; generic aggregate ID is not FK |
| `InboxReceipt` | organization/branch, producer, `message_id`, `payload_hash`, `received_at` | UUID PK; unique producer/message; message points to external event, no FK |
| `ServiceMembership` | scope, `actor_id`, role/display name, permission JSON, active/policy version/expiry/update | UUID PK; unique scope/actor/role; no FK to identity provider |
| `CognitoIdentityLink` | `issuer`, `subject`, actor/scope/role, active and timestamps | Composite uniqueness issuer+subject; no explicit model PK is declared (Django implicit PK); actor/scope are external scalar references |
| `RegisteredDevice` | scope/actor, credential/public key, relying party/origin, sign count/transports, status, enrollment/approval/revocation data | UUID PK; credential unique; approved actor UUID not FK |
| `FieldAccessGrant` | scope/actor, `device`, `permission`, validity/expiry/revocation, policy version, creator | UUID PK; FK → RegisteredDevice; validity check |
| `Practitioner` | `display_name`, `active` | PK inherited; no FK |
| `PractitionerQualification` | `practitioner`, `code`, valid window, optional creator | PK inherited; FK → Practitioner |
| `PractitionerShift` | `practitioner`, `kind`, start/end, status, optional creator | PK inherited; FK → Practitioner; positive window check |
| `ScheduleResource` | `name`, `resource_type`, `active` | PK inherited; no FK |
| `AppointmentService` | code/name, duration/preparation/recovery minutes, instructions, qualification-code JSON, required resource type, approval flag, active | PK inherited; unique scoped code; qualifications/resource types are configured values, no FK |
| `BranchWorkingHours` | weekday, opens/closes, closed flag, effective dates | PK inherited; weekday range check |
| `Appointment` | horse/request key+fingerprint/conflict JSON, `lead?`, `visit?`, `practitioner?`, `resource?`, start/end/status, confirmation/arrival, care/arrival/service fields, parties/referral/instructions/supporting staff/reason/urgency/contact/notes, cancellation/no-show/completion/follow-up fields, assignment approval fields, Calendly reference/sync state | PK inherited; FKs → Horse, Lead, Visit, Practitioner, ScheduleResource; actor/staff IDs otherwise scalars; positive window and scoped idempotency key |
| `ScreeningForm` | `name`, `active` | PK inherited; no FK |
| `ScreeningFormVersion` | `form`, `version`, `schema`, publish metadata, optional creator | PK inherited; FK → ScreeningForm; unique form/version |
| `ScreeningAnswer` | `form_version`, `visit`, `revision`, `answers`, status and submission metadata, optional creator | PK inherited; FKs → ScreeningFormVersion, Visit; unique visit/form-version/revision |
| `ScreeningReview` | `answer`, decision, reviewer, policy version, rationale, reviewed time, optional creator | PK inherited; FK → ScreeningAnswer |
| `Prescription` | `visit`, status, verifier and verification time | PK inherited; FK → Visit |
| `PrescriptionLine` | `prescription`, medication name, prescribed quantity, unit, instructions | PK inherited; FK → Prescription; positive quantity check |
| `PhysicalMedicationIssue` | `prescription_line`, quantity, unit, issued time | PK inherited; FK → PrescriptionLine |
| `MedicationAdministration` | `physical_issue`, dose quantity/unit/time, performer, outcome, note | PK inherited; FK → PhysicalMedicationIssue |
| `MedicationCorrectionIntent` | kind, `prescription`, `original_issue?`, quantity/unit, reason, state | PK inherited; FKs → Prescription, PhysicalMedicationIssue |
| `ChargeSource` | source event/version, charge type, quantity, unit price, currency, invoice-line reference, billing state | PK inherited; unique scope/source event/version/type; source event is not FK |
| `FinancialWorkflowState` | `visit`, estimate/deposit amounts, currency, deposit/clearance states, policy version | PK inherited; OneToOne FK → Visit |

### 5.3 Integrations service — model schemas

| Model | Fields / purpose | PK and FK relationships |
|---|---|---|
| `OperationStream` | org/branch, aggregate kind/id, next sequence | UUID PK; unique scoped aggregate identity |
| `ExternalOperation` | stream, scope, sequence/predecessor, operation/business keys, action/payload hash, state/revisions/attempts, lease/retry, remote model/id/evidence, error/version/timestamps | UUID PK; FK `stream` → OperationStream; self-FK `predecessor`; unique stream/sequence, stream/business key, globally unique `operation_id` |
| `Call24ImportBatch` | optional scope, source SHA-256, file name, row counts, status/time | UUID PK; unique scope/source hash |
| `Call24ImportRow` | batch, optional scope, row number/kind/source identity/hash/status/error/payload | UUID PK; FK → Call24ImportBatch; unique batch/row number |
| `Call24RequestProjection` | scope, source request/revision, aggregate ID/version, update time | UUID PK; unique scope/source request; aggregate ID is projection reference, not FK |
| `IntegrationAuditEvent` | scope, actor/action/aggregate/version, correlation/causation, details/time | UUID PK; generic aggregate reference, no FK |
| `IntegrationOutboxEvent` | scope, message/schema version, aggregate/version, correlation/causation, payload, event/publish/lease/attempt fields | UUID PK; generic aggregate reference, no FK |
| `IntegrationInboxReceipt` | scope, consumer, message ID/hash/time | UUID PK; unique consumer/message ID; no FK to producer database |

The schema/source identifiers above retain the historical provider string; user-facing docs call this the external call-intake provider.

### 5.4 Imaging service — model schemas

| Model | Fields / purpose | PK and FK relationships |
|---|---|---|
| `ImagingStudy` | scope, `horse_id`, optional `visit_id`, Study Instance UID, modality/date/time/status/version | UUID PK; horse/visit are UUID **external references**, not database FKs; unique scoped study UID |
| `ImagingSeries` | scope, `study`, Series Instance UID/number/description | UUID PK; FK → ImagingStudy; unique study/series UID |
| `ImagingInstance` | scope, `series`, SOP/class/transfer-syntax UIDs, quarantine/archive keys and object versions, SHA-256, byte length, scan status, parsed metadata, receive time | UUID PK; FK → ImagingSeries; unique series/SOP UID; positive bytes and SHA-256 constraints |
| `ImagingImportJob` | scope, source, receive time, status, error JSON, imported count, version | UUID PK; no FK (job is processing envelope) |
| `ImagingReport` | scope, study, report version, author/body/status/reviewer/sign time/create time | UUID PK; FK → ImagingStudy; unique study/version and positive revision |
| `ImagingAnnotation` | scope, instance, annotation version/type/geometry JSON/author/status/time | UUID PK; FK → ImagingInstance; unique instance/version and positive revision |
| `ImagingAuditEvent` | scope, actor/action/aggregate/version, correlation/causation, details/time | UUID PK; generic aggregate reference, no FK |
| `ImagingOutboxEvent` | scope, message/schema version, aggregate/version, correlation/causation, payload, event/publish/lease/attempt fields | UUID PK; generic aggregate reference, no FK |
| `ImagingInboxReceipt` | scope, consumer, message ID/hash/time | UUID PK; unique consumer/message; no cross-service FK |

### 5.5 Contract schemas

Machine-readable API/event contracts live under `backend/contracts`: Clinical, integrations and imaging OpenAPI files; shared error schema; service assertion schema/test vectors; external call request event; and ERP operation request/result events. They define wire-format compatibility, not relational database keys. Django model/migration definitions above define database PKs/FKs. Migrations are the authoritative evolution history for created tables/constraints/RLS.

## 6. Security, reliability and operational controls

- All service-owned business rows carry organization/branch scope (except deliberate global identity/sequence constructs). APIs derive scope from the authenticated session; callers must not choose arbitrary tenant scope.
- Clinical, integrations and imaging each have scope/RLS migrations. Runtime DB-role policies and policy smoke tooling are present. Review actual target database role and RLS behavior before production activation.
- Append-only audit, inbox deduplication, outbox leasing, aggregate versioning and idempotency keys make actions traceable and retries controlled.
- ERP operation state includes `UNKNOWN`, `RECONCILING` and `MANUAL_REVIEW`. An uncertain remote result must be reconciled before repeating a potentially non-idempotent write.
- Imaging originals are represented with quarantine/archive object keys and checksums. S3 modules exist, but a model reference is not evidence that production object storage lifecycle is wired.
- Terraform policy/secret scanning/deployment gates, Terraform plan policy tests, contract checks, Postgres smoke checks and concurrency smoke tools are present. The project has documented production gates and does not claim that all infrastructure has been deployed.

## 7. Configuration and local development

See `backend/README.md` and `backend/compose.yaml`. Local Compose starts PostgreSQL and the service runtimes; no AWS resources or live vendor calls are required. Each service has its own requirements file. Environment examples are templates only; local secrets belong in an untracked environment file. The mock API session requires explicit local configuration and is not a production auth path. Local CSV preview is read-only; a separately gated local import can persist batch/events. The README describes commands for Clinical Django tests, Node workbench tests and PostgreSQL isolation smoke checks. This document itself has not executed them.

## 8. Known gates and gaps to carry forward

1. Confirm/implement production Cognito session verification and service-assertion signing/rotation policy; keep local mock auth disabled.
2. Confirm live service/database deployment, IAM/KMS permission chain, secrets access and health checks. Prior AWS threads document setup troubleshooting; those threads are not proof of final deployment state.
3. Configure and verify actual external call-provider transport and ERP supported API methods, credentials, idempotency and reconciliation. Existing CSV/manual/local paths do not establish live integration.
4. Get client approval for emergency/isolation, clinical sign-off, medication/stock, billing/deposit/refund/departure, notifications, no-show and appointment eligibility rules.
5. Complete laboratory module; full clinical records/sign-off and R4/R5 workflow; imaging upload/worker/viewer; full ERP stock/invoice workflows; full inpatient/field offline sync; agreed reporting and legacy migration.
6. Reconcile client tracker claims with deployed acceptance evidence by release. UAT synthetic records should be labeled as synthetic and should not be treated as clinical data.

### 5.6 Exact Django field manifest

This manifest expands compact field groups above. `ScopedRecord` fields are inherited by the Clinical models identified earlier. Django also supplies an implicit `id` primary key where a model does not declare one. A model field named `*_id` that is a `UUIDField` is a scalar reference, not an FK.

#### `backend/services/clinical/registry/models.py`

**Contact** — `display_name`: CharField; `normalized_phone`: CharField; `email`: EmailField.

**BranchProfile** — `display_name`: CharField; `code`: CharField; `timezone_name`: CharField.

**Horse** — `name`: CharField; `breed`: CharField; `tamga`: CharField; `birth_year`: PositiveSmallIntegerField; `age_precision`: CharField; `origin`: CharField; `merged_into`: ForeignKey → `'self'`.

**HorseIdentifier** — `horse`: ForeignKey → `Horse`; `identifier_type`: CharField; `issuer`: CharField; `value`: CharField; `verified_at`: DateTimeField.

**HorsePartyRole** — `horse`: ForeignKey → `Horse`; `contact`: ForeignKey → `Contact`; `role`: CharField; `valid_from`: DateTimeField; `valid_to`: DateTimeField.

**ReceptionTask** — `source`: CharField; `source_request_id`: CharField; `source_revision`: CharField; `source_aggregate_version`: PositiveIntegerField; `source_time_local`: CharField; `source_call_ids`: JSONField; `category_labels`: JSONField; `complaint`: BooleanField; `status`: CharField; `customer_name`: CharField; `phone`: CharField; `summary`: TextField; `intake_details`: JSONField; `identity_status`: CharField; `requested_at`: DateTimeField; `assigned_to`: UUIDField (scalar UUID; no FK); `linked_horse`: ForeignKey → `Horse`; `lead`: ForeignKey → `'Lead'`; `visit`: ForeignKey → `'Visit'`; `resolved_at`: DateTimeField.

**Lead** — `source`: CharField; `request_type`: CharField; `status`: CharField; `contact_name`: CharField; `phone`: CharField; `requested_service`: CharField; `summary`: TextField; `requested_at`: DateTimeField; `horse`: ForeignKey → `Horse`; `assigned_to`: UUIDField (scalar UUID; no FK); `closure_reason`: CharField.

**LeadActivity** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `lead`: ForeignKey → `Lead`; `actor_id`: UUIDField (scalar UUID; no FK); `kind`: CharField; `channel`: CharField; `outcome`: CharField; `notes`: TextField; `next_action`: CharField; `next_contact_at`: DateTimeField; `from_status`: CharField; `to_status`: CharField; `details`: JSONField; `occurred_at`: DateTimeField.

**ReceptionTaskHistory** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `task`: ForeignKey → `ReceptionTask`; `actor_id`: UUIDField (scalar UUID; no FK); `action`: CharField; `from_status`: CharField; `to_status`: CharField; `details`: JSONField; `occurred_at`: DateTimeField.

**BranchVisitSequence** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `next_number`: PositiveBigIntegerField.

**Visit** — `horse`: ForeignKey → `Horse`; `slip_number`: CharField; `status`: CharField; `arrived_at`: DateTimeField; `arrival_recorded_by`: UUIDField (scalar UUID; no FK).

**InpatientEpisode** — `horse`: ForeignKey → `Horse`; `visit`: ForeignKey → `Visit`; `status`: CharField; `admitted_at`: DateTimeField; `discharged_at`: DateTimeField; `primary_practitioner_id`: UUIDField (scalar UUID; no FK); `location`: CharField; `commercial_flags`: JSONField; `stable_since`: DateTimeField.

**InpatientAssessment** — `episode`: ForeignKey → `InpatientEpisode`; `assessed_at`: DateTimeField; `assessment_date`: DateField; `clinical_data`: JSONField; `recommended_priority`: CharField; `recommendation_reasons`: JSONField; `review_required`: BooleanField; `rule_version`: CharField.

**InpatientPriorityReview** — `assessment`: ForeignKey → `InpatientAssessment`; `priority`: CharField; `reason`: TextField; `reviewed_at`: DateTimeField; `reviewed_by`: UUIDField (scalar UUID; no FK).

**InpatientPriorityList** — `service_date`: DateField; `assessment_date`: DateField; `revision`: PositiveIntegerField; `status`: CharField; `items`: JSONField; `blockers`: JSONField; `generated_at`: DateTimeField; `generated_by`: UUIDField (scalar UUID; no FK); `approved_at`: DateTimeField; `approved_by`: UUIDField (scalar UUID; no FK); `published_at`: DateTimeField.

**VisitAssignment** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `visit`: ForeignKey → `Visit`; `practitioner_id`: UUIDField; `assigned_by`: UUIDField (scalar UUID; no FK); `assigned_at`: DateTimeField; `reason`: CharField.

**ClinicalNote** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `visit`: ForeignKey → `Visit`; `note_type`: CharField; `status`: CharField; `version`: PositiveIntegerField; `created_by`: UUIDField (scalar UUID; no FK); `created_at`: DateTimeField; `updated_at`: DateTimeField.

**ClinicalNoteRevision** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `note`: ForeignKey → `ClinicalNote`; `revision`: PositiveIntegerField; `body`: TextField; `author_id`: UUIDField (scalar UUID; no FK); `created_at`: DateTimeField.

**AuditEvent** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `actor_id`: UUIDField (scalar UUID; no FK); `action`: CharField; `aggregate_type`: CharField; `aggregate_id`: UUIDField (scalar UUID; no FK); `aggregate_version`: PositiveIntegerField; `correlation_id`: UUIDField; `causation_id`: UUIDField; `details`: JSONField; `occurred_at`: DateTimeField.

**OutboxEvent** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `message_type`: CharField; `schema_version`: PositiveSmallIntegerField; `aggregate_id`: UUIDField (scalar UUID; no FK); `aggregate_version`: PositiveIntegerField; `correlation_id`: UUIDField; `causation_id`: UUIDField; `payload`: JSONField; `occurred_at`: DateTimeField; `published_at`: DateTimeField; `lease_token`: UUIDField; `lease_until`: DateTimeField; `attempt_count`: PositiveIntegerField.

**InboxReceipt** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `producer`: CharField; `message_id`: UUIDField; `payload_hash`: CharField; `received_at`: DateTimeField.

**ServiceMembership** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `actor_id`: UUIDField (scalar UUID; no FK); `role`: CharField; `display_name`: CharField; `permissions`: JSONField; `active`: BooleanField; `policy_version`: PositiveIntegerField; `valid_until`: DateTimeField; `updated_at`: DateTimeField.

**CognitoIdentityLink** — `issuer`: CharField; `subject`: CharField; `actor_id`: UUIDField (scalar UUID; no FK); `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `role`: CharField; `active`: BooleanField; `created_at`: DateTimeField; `updated_at`: DateTimeField.

**RegisteredDevice** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `actor_id`: UUIDField (scalar UUID; no FK); `credential_id`: CharField; `public_key`: TextField; `relying_party_id`: CharField; `origin`: CharField; `sign_count`: PositiveBigIntegerField; `transports`: JSONField; `status`: CharField; `enrolled_at`: DateTimeField; `approved_by`: UUIDField (scalar UUID; no FK); `approved_at`: DateTimeField; `revoked_at`: DateTimeField; `created_at`: DateTimeField.

**FieldAccessGrant** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `actor_id`: UUIDField (scalar UUID; no FK); `device`: ForeignKey → `RegisteredDevice`; `permission`: CharField; `valid_from`: DateTimeField; `expires_at`: DateTimeField; `revoked_at`: DateTimeField; `policy_version`: PositiveIntegerField; `created_by`: UUIDField (scalar UUID; no FK).

**Practitioner** — `display_name`: CharField; `active`: BooleanField.

**PractitionerQualification** — `created_by`: UUIDField (scalar UUID; no FK); `practitioner`: ForeignKey → `Practitioner`; `code`: CharField; `valid_from`: DateTimeField; `valid_until`: DateTimeField.

**PractitionerShift** — `created_by`: UUIDField (scalar UUID; no FK); `practitioner`: ForeignKey → `Practitioner`; `kind`: CharField; `starts_at`: DateTimeField; `ends_at`: DateTimeField; `status`: CharField.

**ScheduleResource** — `name`: CharField; `resource_type`: CharField; `active`: BooleanField.

**AppointmentService** — `code`: CharField; `display_name`: CharField; `duration_minutes`: PositiveSmallIntegerField; `preparation_minutes`: PositiveSmallIntegerField; `recovery_minutes`: PositiveSmallIntegerField; `preparation_instructions`: TextField; `qualification_codes`: JSONField; `required_resource_type`: CharField; `assignment_approval_required`: BooleanField; `active`: BooleanField.

**BranchWorkingHours** — `weekday`: PositiveSmallIntegerField; `opens_at`: TimeField; `closes_at`: TimeField; `closed`: BooleanField; `effective_from`: DateField; `effective_until`: DateField.

**Appointment** — `horse`: ForeignKey → `Horse`; `request_key`: CharField; `request_fingerprint`: CharField; `conflict_warnings`: JSONField; `lead`: ForeignKey → `Lead`; `visit`: ForeignKey → `Visit`; `practitioner`: ForeignKey → `Practitioner`; `resource`: ForeignKey → `ScheduleResource`; `starts_at`: DateTimeField; `ends_at`: DateTimeField; `status`: CharField; `confirmed_at`: DateTimeField; `confirmed_by`: UUIDField (scalar UUID; no FK); `arrived_at`: DateTimeField; `arrival_recorded_by`: UUIDField (scalar UUID; no FK); `care_setting`: CharField; `arrival_type`: CharField; `service_code`: CharField; `service_codes`: JSONField; `owner_name`: CharField; `presenter_name`: CharField; `referring_vet`: CharField; `preparation_instructions`: TextField; `supporting_staff_ids`: JSONField; `reason`: TextField; `urgency`: CharField; `appointment_contact`: CharField; `notes`: TextField; `cancellation_reason`: CharField; `cancellation_requester`: CharField; `cancellation_outcome`: CharField; `cancelled_at`: DateTimeField; `cancelled_by`: UUIDField (scalar UUID; no FK); `no_show_at`: DateTimeField; `no_show_by`: UUIDField (scalar UUID; no FK); `completion_disposition`: CharField; `completion_notes`: TextField; `follow_up_due_at`: DateTimeField; `follow_up_owner`: UUIDField (scalar UUID; no FK); `assignment_pending`: BooleanField; `assignment_reason`: CharField; `assignment_approved_by`: UUIDField (scalar UUID; no FK); `assignment_approved_at`: DateTimeField; `calendly_reference`: CharField; `sync_state`: CharField.

**ScreeningForm** — `name`: CharField; `active`: BooleanField.

**ScreeningFormVersion** — `created_by`: UUIDField (scalar UUID; no FK); `form`: ForeignKey → `ScreeningForm`; `version`: PositiveIntegerField; `schema`: JSONField; `published_at`: DateTimeField; `published_by`: UUIDField (scalar UUID; no FK).

**ScreeningAnswer** — `created_by`: UUIDField (scalar UUID; no FK); `form_version`: ForeignKey → `ScreeningFormVersion`; `visit`: ForeignKey → `Visit`; `revision`: PositiveIntegerField; `answers`: JSONField; `status`: CharField; `submitted_by`: UUIDField (scalar UUID; no FK); `submitted_at`: DateTimeField.

**ScreeningReview** — `created_by`: UUIDField (scalar UUID; no FK); `answer`: ForeignKey → `ScreeningAnswer`; `decision`: CharField; `reviewer_id`: UUIDField (scalar UUID; no FK); `policy_version`: CharField; `rationale`: TextField; `reviewed_at`: DateTimeField.

**Prescription** — `visit`: ForeignKey → `Visit`; `status`: CharField; `verified_by`: UUIDField; `verified_at`: DateTimeField.

**PrescriptionLine** — `prescription`: ForeignKey → `Prescription`; `medication_name`: CharField; `prescribed_quantity`: DecimalField; `unit`: CharField; `instructions`: TextField.

**PhysicalMedicationIssue** — `prescription_line`: ForeignKey → `PrescriptionLine`; `quantity`: DecimalField; `unit`: CharField; `issued_at`: DateTimeField.

**MedicationAdministration** — `physical_issue`: ForeignKey → `PhysicalMedicationIssue`; `dose_quantity`: DecimalField; `unit`: CharField; `administered_at`: DateTimeField; `performer_id`: UUIDField (scalar UUID; no FK); `outcome`: CharField; `note`: TextField.

**MedicationCorrectionIntent** — `kind`: CharField; `prescription`: ForeignKey → `Prescription`; `original_issue`: ForeignKey → `PhysicalMedicationIssue`; `quantity`: DecimalField; `unit`: CharField; `reason`: TextField; `state`: CharField.

**ChargeSource** — `source_event_id`: UUIDField; `source_version`: PositiveIntegerField; `charge_type`: CharField; `quantity`: DecimalField; `unit_price`: DecimalField; `currency`: CharField; `invoice_line_ref`: CharField; `billing_state`: CharField.

**FinancialWorkflowState** — `visit`: OneToOneField → `Visit`; `estimate_amount`: DecimalField; `deposit_amount`: DecimalField; `currency`: CharField; `deposit_state`: CharField; `clearance_state`: CharField; `policy_version`: CharField.

#### `backend/services/integrations/ledger/models.py`

**OperationStream** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `aggregate_kind`: CharField; `aggregate_id`: UUIDField (scalar UUID; no FK); `next_sequence`: PositiveBigIntegerField.

**ExternalOperation** — `id`: UUIDField **PK**; `stream`: ForeignKey → `OperationStream`; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `sequence`: PositiveBigIntegerField; `predecessor`: ForeignKey → `'self'`; `operation_id`: UUIDField; `business_key`: CharField; `action`: CharField; `payload_hash`: CharField; `state`: CharField; `expected_revision`: PositiveIntegerField; `attempt_count`: PositiveIntegerField; `max_attempts`: PositiveIntegerField; `lease_owner`: CharField; `lease_token`: UUIDField; `lease_until`: DateTimeField; `next_attempt_at`: DateTimeField; `remote_model`: CharField; `remote_id`: CharField; `remote_evidence`: JSONField; `unknown_since`: DateTimeField; `last_error_code`: CharField; `version`: PositiveIntegerField; `created_at`: DateTimeField; `updated_at`: DateTimeField.

**Call24ImportBatch** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `source_sha256`: CharField; `file_name`: CharField; `rows_total`: PositiveIntegerField; `rows_valid`: PositiveIntegerField; `rows_invalid`: PositiveIntegerField; `status`: CharField; `created_at`: DateTimeField.

**Call24ImportRow** — `id`: UUIDField **PK**; `batch`: ForeignKey → `Call24ImportBatch`; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `row_number`: PositiveIntegerField; `row_kind`: CharField; `source_identity`: CharField; `payload_hash`: CharField; `status`: CharField; `error_code`: CharField; `error_detail`: TextField; `payload`: JSONField.

**Call24RequestProjection** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `source_request_id`: CharField; `source_revision`: CharField; `aggregate_id`: UUIDField (scalar UUID; no FK); `aggregate_version`: PositiveIntegerField; `updated_at`: DateTimeField.

**IntegrationAuditEvent** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `actor_id`: UUIDField (scalar UUID; no FK); `action`: CharField; `aggregate_type`: CharField; `aggregate_id`: UUIDField (scalar UUID; no FK); `aggregate_version`: PositiveIntegerField; `correlation_id`: UUIDField; `causation_id`: UUIDField; `details`: JSONField; `occurred_at`: DateTimeField.

**IntegrationOutboxEvent** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `message_type`: CharField; `schema_version`: PositiveSmallIntegerField; `aggregate_id`: UUIDField (scalar UUID; no FK); `aggregate_version`: PositiveIntegerField; `correlation_id`: UUIDField; `causation_id`: UUIDField; `payload`: JSONField; `occurred_at`: DateTimeField; `published_at`: DateTimeField; `lease_token`: UUIDField; `lease_until`: DateTimeField; `attempt_count`: PositiveIntegerField.

**IntegrationInboxReceipt** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `consumer`: CharField; `message_id`: UUIDField; `payload_hash`: CharField; `received_at`: DateTimeField.

#### `backend/services/imaging/imaging/models.py`

**ImagingStudy** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `horse_id`: UUIDField (scalar UUID; no FK); `visit_id`: UUIDField (scalar UUID; no FK); `study_instance_uid`: CharField; `modality`: CharField; `study_date`: DateField; `study_time`: DateTimeField; `status`: CharField; `created_at`: DateTimeField; `version`: PositiveIntegerField.

**ImagingSeries** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `study`: ForeignKey → `ImagingStudy`; `series_instance_uid`: CharField; `series_number`: PositiveIntegerField; `description`: CharField.

**ImagingInstance** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `series`: ForeignKey → `ImagingSeries`; `sop_instance_uid`: CharField; `sop_class_uid`: CharField; `transfer_syntax_uid`: CharField; `quarantine_key`: TextField; `source_object_version`: CharField; `archive_key`: TextField; `archive_object_version`: CharField; `sha256`: CharField; `byte_length`: PositiveBigIntegerField; `scan_status`: CharField; `parsed_metadata`: JSONField; `received_at`: DateTimeField.

**ImagingImportJob** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `source`: CharField; `received_at`: DateTimeField; `status`: CharField; `error_details`: JSONField; `imported_count`: PositiveIntegerField; `version`: PositiveIntegerField.

**ImagingReport** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `study`: ForeignKey → `ImagingStudy`; `report_version`: PositiveIntegerField; `author_id`: UUIDField (scalar UUID; no FK); `report_body`: TextField; `status`: CharField; `reviewer_id`: UUIDField (scalar UUID; no FK); `signed_at`: DateTimeField; `created_at`: DateTimeField.

**ImagingAnnotation** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `instance`: ForeignKey → `ImagingInstance`; `annotation_version`: PositiveIntegerField; `annotation_type`: CharField; `geometry`: JSONField; `author_id`: UUIDField (scalar UUID; no FK); `status`: CharField; `created_at`: DateTimeField.

**ImagingAuditEvent** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `actor_id`: UUIDField (scalar UUID; no FK); `action`: CharField; `aggregate_type`: CharField; `aggregate_id`: UUIDField (scalar UUID; no FK); `aggregate_version`: PositiveIntegerField; `correlation_id`: UUIDField; `causation_id`: UUIDField; `details`: JSONField; `occurred_at`: DateTimeField.

**ImagingOutboxEvent** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `message_type`: CharField; `schema_version`: PositiveSmallIntegerField; `aggregate_id`: UUIDField (scalar UUID; no FK); `aggregate_version`: PositiveIntegerField; `correlation_id`: UUIDField; `causation_id`: UUIDField; `payload`: JSONField; `occurred_at`: DateTimeField; `published_at`: DateTimeField; `lease_token`: UUIDField; `lease_until`: DateTimeField; `attempt_count`: PositiveIntegerField.

**ImagingInboxReceipt** — `id`: UUIDField **PK**; `organization_id`: UUIDField (scalar UUID; no FK); `branch_id`: UUIDField (scalar UUID; no FK); `consumer`: CharField; `message_id`: UUIDField; `payload_hash`: CharField; `received_at`: DateTimeField.

## 9. Repository file inventory

The inventory below lists all **261 project files visible in this checkout**, including source, docs, configs, migrations, tests, generated evidence, the ZIP archive, the local UAT config and this handover document. It excludes hidden paths and Python bytecode caches. For repetitive migration files, the migration number is the deployment order and the filename records the schema change; the migration Python contains exact operations. Build outputs and images are artifacts, not runtime modules.


| File | Role and connections |
|---|---|
| `CHANGES-2026-10-23.md` | Dated summary of changes; historical context for the legacy app. |
| `FIX-2026-07-31-service-prices.md` | Historical service-price fix notes for the legacy UI. |
| `LAB-README.md` | Legacy laboratory module notes and usage context. |
| `Moriton-M-System-Translated.zip` | Repository snapshot archive; not loaded by application runtime. |
| `PROJECT_HANDOVER.md` | Project asset; see its filename and owning directory for its consumer. |
| `PWA-README.md` | Progressive web app setup and behavior notes. |
| `README.md` | Project overview and major subsystem entry points. |
| `REPORT-README.md` | Legacy reporting module documentation. |
| `app.js` | Legacy dashboard/application-shell behavior; loads and coordinates page modules. |
| `backend/README.md` | Backend architecture, local run steps, gates and frontend integration guidance. |
| `backend/buildspec-clinical.yml` | AWS build job definition for the Clinical service image. |
| `backend/compose.yaml` | Local multi-service and PostgreSQL composition; builds the three independent Django images. |
| `backend/contracts/events/call24.request.received.v1.schema.json` | Versioned event schema for external call-intake request receipt. |
| `backend/contracts/events/odoo.operation.requested.v1.schema.json` | Versioned request event for ERP operation processing. |
| `backend/contracts/events/odoo.operation.result.v1.schema.json` | Versioned ERP operation outcome event. |
| `backend/contracts/openapi/clinical-v1.yaml` | Versioned HTTP contract for Clinical API; consumed by frontend and contract checker. |
| `backend/contracts/openapi/imaging-v1.yaml` | Versioned HTTP contract for Imaging API. |
| `backend/contracts/openapi/integrations-v1.yaml` | Versioned HTTP contract for Integrations API. |
| `backend/contracts/schemas/error.v1.schema.json` | Shared versioned error envelope schema. |
| `backend/contracts/security/service-assertion.test-vectors.json` | Positive/negative vectors for service assertion verification. |
| `backend/contracts/security/service-assertion.v1.schema.json` | Schema for internal service identity assertions. |
| `backend/docker/Dockerfile.django` | Shared base Docker recipe for Django service images. |
| `backend/docker/init-databases.sql` | Initializes isolated logical PostgreSQL databases and local roles for Compose. |
| `backend/docs/appointment-lead-flow-review-and-moriton-questions.md` | Workflow or operational guide used by implementers/UAT; complements the corresponding API/model implementation. |
| `backend/docs/architecture/Moriton_P1_LLD_v1_3_AWS_Pool_Proposal.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/architecture/Moriton_P1_v1_3_Scope_Impact_and_AWS_Readiness.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/architecture/dependency-and-security-audit.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/architecture/identity-and-device-contract.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/architecture/legacy-application-inventory.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/architecture/private-operational-routes.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/architecture/python-license-inventory.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/architecture/r0-progress.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/architecture/service-assertion-contract.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/architecture/service-ownership.md` | Architecture/operational design reference for service boundaries, security, readiness or legacy reuse. |
| `backend/docs/call24-import.md` | Workflow or operational guide used by implementers/UAT; complements the corresponding API/model implementation. |
| `backend/docs/cognito-uat-auth.md` | Workflow or operational guide used by implementers/UAT; complements the corresponding API/model implementation. |
| `backend/docs/decisions/ADR-001-three-service-boundaries.md` | Architecture decision record; documents a boundary/policy decision that constrains implementation. |
| `backend/docs/decisions/client-owned-decisions.md` | Architecture decision record; documents a boundary/policy decision that constrains implementation. |
| `backend/docs/implementation-backlog.csv` | Task backlog and implementation/release tracking data. |
| `backend/docs/inpatient-priority-workflow.md` | Workflow or operational guide used by implementers/UAT; complements the corresponding API/model implementation. |
| `backend/docs/integrations/odoo-operation-matrix.md` | Integration operations reference: supported ERP operation states and reconciliation boundaries. |
| `backend/docs/migration/legacy-backup-profile.md` | Legacy data backup/migration approach and handling constraints. |
| `backend/infra/database-connection-budget.md` | Connection capacity assumptions for service DBs/pooling. |
| `backend/infra/terraform/README.md` | Terraform deployment workflow, controls and required inputs. |
| `backend/infra/terraform/approved-manifest.example.json` | Example approved deployment manifest used by deployment policy gate. |
| `backend/infra/terraform/backend.hcl.example` | Terraform remote-state backend configuration template. |
| `backend/infra/terraform/environments/nonproduction/main.tf` | Nonproduction Terraform root: composes modules and declares environment-specific inputs. |
| `backend/infra/terraform/environments/nonproduction/variables.tf` | Nonproduction Terraform root: composes modules and declares environment-specific inputs. |
| `backend/infra/terraform/modules/acm_cloudfront/main.tf` | Terraform resources and wiring for Certificate and CloudFront integration; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/alb_acm_route53/main.tf` | Terraform resources and wiring for ALB, certificate and DNS front door; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/cloudfront/main.tf` | Terraform resources and wiring for CloudFront distribution; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/cloudtrail/main.tf` | Terraform resources and wiring for CloudTrail audit logging; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/codebuild/main.tf` | Terraform resources and wiring for CodeBuild project/roles; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/cognito/main.tf` | Terraform resources and wiring for Cognito identity resources; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/ecr/main.tf` | Terraform resources and wiring for Container image repositories; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/ecs_fargate/main.tf` | Terraform resources and wiring for ECS/Fargate service/task resources; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/iam/main.tf` | Terraform resources and wiring for Runtime IAM roles and policies; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/iam_deployment/main.tf` | Terraform resources and wiring for Deployment IAM controls; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/kms/main.tf` | Terraform resources and wiring for KMS keys and encryption policy; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/observability/main.tf` | Terraform resources and wiring for Logs, metrics and alarms; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/rds/main.tf` | Terraform resources and wiring for RDS PostgreSQL cluster and databases; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/rds_ecs_schedule/main.tf` | Terraform resources and wiring for Scheduled RDS/ECS start-stop orchestration; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/rds_ecs_schedule/start.asl.json.tftpl` | Step Functions ASL template for start scheduled RDS/ECS action; referenced by the rds_ecs_schedule Terraform module. |
| `backend/infra/terraform/modules/rds_ecs_schedule/stop.asl.json.tftpl` | Step Functions ASL template for stop scheduled RDS/ECS action; referenced by the rds_ecs_schedule Terraform module. |
| `backend/infra/terraform/modules/s3/main.tf` | Terraform resources and wiring for S3 storage resources; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/sqs_dlq/main.tf` | Terraform resources and wiring for SQS queues and dead-letter handling; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/vpc/main.tf` | Terraform resources and wiring for VPC/subnet/security-group networking; composed by the nonproduction environment. |
| `backend/infra/terraform/modules/waf/main.tf` | Terraform resources and wiring for Web ACL and request filtering; composed by the nonproduction environment. |
| `backend/infra/terraform/versions.tf` | Project asset; see its filename and owning directory for its consumer. |
| `backend/requirements/base.txt` | Shared Python runtime dependencies. |
| `backend/requirements/dev.txt` | Development-only test, lint, type and audit dependencies. |
| `backend/services/clinical/Dockerfile` | Service-specific container build recipe; installs that service dependencies and starts its Django runtime. |
| `backend/services/clinical/config/__init__.py` | Python package marker for the Django service configuration. |
| `backend/services/clinical/config/settings.py` | Django settings for this service: environment, installed apps, database, middleware and security configuration. |
| `backend/services/clinical/config/urls.py` | Django URL router; maps service API paths to view classes in its domain modules. |
| `backend/services/clinical/config/wsgi.py` | WSGI application entry point used by the service web runtime. |
| `backend/services/clinical/manage.py` | Django command-line entry point for migrations, development server and management commands. |
| `backend/services/clinical/registry/__init__.py` | Python package marker. |
| `backend/services/clinical/registry/alb_healthcheck.py` | Load balancer health check helpers. |
| `backend/services/clinical/registry/api.py` | Core Clinical REST views for horse, reception, visit, appointment, clinical note and pharmacy operations. |
| `backend/services/clinical/registry/apps.py` | Django app registration/configuration. |
| `backend/services/clinical/registry/clinical_priority.py` | Inpatient priority recommendation rules and reasons. |
| `backend/services/clinical/registry/consumer.py` | Clinical inbox consumer; validates, deduplicates and applies integration events. |
| `backend/services/clinical/registry/dev_auth.py` | Explicitly local-only mock session and demo resources. |
| `backend/services/clinical/registry/dev_cors.py` | Development-only CORS behavior. |
| `backend/services/clinical/registry/errors.py` | Clinical API error mapping and response helpers. |
| `backend/services/clinical/registry/events.py` | Clinical event envelope and event creation helpers. |
| `backend/services/clinical/registry/identity.py` | Actor, membership and verified identity resolution helpers. |
| `backend/services/clinical/registry/internal_events.py` | Internal service event receiver endpoints (local-gated provider intake event path). |
| `backend/services/clinical/registry/management/__init__.py` | Python package marker. |
| `backend/services/clinical/registry/management/commands/__init__.py` | Django management command entry point (  init  ); invoked by operators/scripts and delegates to the owning registry workflow. |
| `backend/services/clinical/registry/management/commands/generate_inpatient_priority_list.py` | Django management command entry point (generate inpatient priority list); invoked by operators/scripts and delegates to the owning registry workflow. |
| `backend/services/clinical/registry/management/commands/provision_cognito_membership.py` | Django management command entry point (provision cognito membership); invoked by operators/scripts and delegates to the owning registry workflow. |
| `backend/services/clinical/registry/management/commands/revoke_cognito_identity.py` | Django management command entry point (revoke cognito identity); invoked by operators/scripts and delegates to the owning registry workflow. |
| `backend/services/clinical/registry/management/commands/seed_clinical_workflow_demo.py` | Django management command entry point (seed clinical workflow demo); invoked by operators/scripts and delegates to the owning registry workflow. |
| `backend/services/clinical/registry/management/commands/update_cognito_membership_permissions.py` | Django management command entry point (update cognito membership permissions); invoked by operators/scripts and delegates to the owning registry workflow. |
| `backend/services/clinical/registry/migrations/0001_initial.py` | Django schema migration (0001 initial); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0002_auditevent_inboxreceipt_outboxevent.py` | Django schema migration (0002 auditevent inboxreceipt outboxevent); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0003_registereddevice_fieldaccessgrant_servicemembership.py` | Django schema migration (0003 registereddevice fieldaccessgrant servicemembership); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0004_scope_rls.py` | Django schema migration (0004 scope rls); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0005_inboxreceipt_branch_id_inboxreceipt_organization_id_and_more.py` | Django schema migration (0005 inboxreceipt branch id inboxreceipt organization id and more); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0006_inbox_scope_rls.py` | Django schema migration (0006 inbox scope rls); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0007_branchvisitsequence_clinicalnote_and_more.py` | Django schema migration (0007 branchvisitsequence clinicalnote and more); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0008_r1_workflow_rls.py` | Django schema migration (0008 r1 workflow rls); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0009_receptiontask_category_labels_and_more.py` | Django schema migration (0009 receptiontask category labels and more); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0010_practitioner_scheduleresource_screeningform_and_more.py` | Django schema migration (0010 practitioner scheduleresource screeningform and more); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0011_r2_scheduling_screening_rls.py` | Django schema migration (0011 r2 scheduling screening rls); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0012_practitionerqualification_created_at_and_more.py` | Django schema migration (0012 practitionerqualification created at and more); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0013_physicalmedicationissue_chargesource_and_more.py` | Django schema migration (0013 physicalmedicationissue chargesource and more); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0014_pharmacy_scope_immutable_facts.py` | Django schema migration (0014 pharmacy scope immutable facts); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0015_charge_source_immutable.py` | Django schema migration (0015 charge source immutable); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0016_receptiontask_source_aggregate_version.py` | Django schema migration (0016 receptiontask source aggregate version); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0017_appointment_arrival_recorded_by_and_more.py` | Django schema migration (0017 appointment arrival recorded by and more); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0018_branch_profile.py` | Django schema migration (0018 branch profile); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0019_branch_profile_rls.py` | Django schema migration (0019 branch profile rls); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0019_lead_management.py` | Django schema migration (0019 lead management); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0020_lead_request_type.py` | Django schema migration (0020 lead request type); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0021_cognitoidentitylink.py` | Django schema migration (0021 cognitoidentitylink); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0022_appointment_operations.py` | Django schema migration (0022 appointment operations); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0023_appointment_outcomes.py` | Django schema migration (0023 appointment outcomes); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0024_appointment_configuration.py` | Django schema migration (0024 appointment configuration); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0025_appointment_assignment_approval.py` | Django schema migration (0025 appointment assignment approval); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0026_appointment_request_idempotency.py` | Django schema migration (0026 appointment request idempotency); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0027_branch_timezone.py` | Django schema migration (0027 branch timezone); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0028_inpatient_priority_workflow.py` | Django schema migration (0028 inpatient priority workflow); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0029_inpatient_priority_list.py` | Django schema migration (0029 inpatient priority list); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0030_normalize_microchip_identifiers.py` | Django schema migration (0030 normalize microchip identifiers); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0031_membership_display_name.py` | Django schema migration (0031 membership display name); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0032_practitioner_roster_entry_kind.py` | Django schema migration (0032 practitioner roster entry kind); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0033_appointment_service_bundle_and_details.py` | Django schema migration (0033 appointment service bundle and details); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/0034_cancellation_request_details.py` | Django schema migration (0034 cancellation request details); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/migrations/__init__.py` | Django schema migration (  init  ); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/clinical/registry/models.py` | Clinical relational schema; central source for registry, intake, scheduling, screening, pharmacy, inpatient, audit and financial model definitions. |
| `backend/services/clinical/registry/outbox.py` | Clinical transactional outbox publishing/lease operations. |
| `backend/services/clinical/registry/pharmacy.py` | Pharmacy command rules and safe separation of verification, physical issue, administration and corrections. |
| `backend/services/clinical/registry/priority_api.py` | Inpatient episode, assessment, vet review, priority-list and assignment HTTP workflows. |
| `backend/services/clinical/registry/release_api.py` | R1–R3 release APIs: session/branch, registration, contact/party, audit, lead, appointment configuration, availability and roster. |
| `backend/services/clinical/registry/scheduling.py` | Scheduling domain rules for service duration, working hours, roster, qualification/resource and conflict checks. |
| `backend/services/clinical/registry/screening.py` | Screening form/answer/review validation and workflow logic. |
| `backend/services/clinical/registry/screening_api.py` | HTTP endpoints for screening forms, answers and review queue. |
| `backend/services/clinical/registry/security.py` | Clinical tenant/branch scope and authorization enforcement helpers. |
| `backend/services/clinical/registry/service_assertions.py` | Internal service assertion validation against contract/configured trust. |
| `backend/services/clinical/registry/test_identity.py` | Automated verification for identity; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/clinical/registry/test_local_call24_receiver.py` | Automated verification for local call24 receiver; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/clinical/registry/test_local_session.py` | Automated verification for local session; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/clinical/registry/test_r1_workflows.py` | Automated verification for r1 workflows; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/clinical/registry/test_r2_foundations.py` | Automated verification for r2 foundations; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/clinical/registry/test_r3_pharmacy.py` | Automated verification for r3 pharmacy; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/clinical/registry/test_r4_r5_api.py` | Automated verification for r4 r5 api; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/clinical/registry/test_release_workbench.py` | Automated verification for release workbench; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/clinical/registry/test_security.py` | Automated verification for security; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/clinical/registry/workflows.py` | Clinical workflow transition/application services used by API views. |
| `backend/services/clinical/requirements.txt` | Pinned/runtime dependencies for the Clinical service image. |
| `backend/services/imaging/Dockerfile` | Service-specific container build recipe; installs that service dependencies and starts its Django runtime. |
| `backend/services/imaging/config/__init__.py` | Python package marker for the Django service configuration. |
| `backend/services/imaging/config/errors.py` | Python package marker for the Django service configuration. |
| `backend/services/imaging/config/settings.py` | Django settings for this service: environment, installed apps, database, middleware and security configuration. |
| `backend/services/imaging/config/urls.py` | Django URL router; maps service API paths to view classes in its domain modules. |
| `backend/services/imaging/imaging/__init__.py` | Python package marker. |
| `backend/services/imaging/imaging/api.py` | Imaging API endpoint views including health and study detail. |
| `backend/services/imaging/imaging/apps.py` | Django app registration. |
| `backend/services/imaging/imaging/migrations/0001_initial.py` | Django schema migration (0001 initial); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/imaging/imaging/migrations/0002_imagingauditevent_imaginginstance_branch_id_and_more.py` | Django schema migration (0002 imagingauditevent imaginginstance branch id and more); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/imaging/imaging/migrations/0003_scope_rls.py` | Django schema migration (0003 scope rls); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/imaging/imaging/migrations/0004_dicom_report_annotation_import_schema.py` | Django schema migration (0004 dicom report annotation import schema); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/imaging/imaging/migrations/0005_dicom_uid_and_checksum_constraints.py` | Django schema migration (0005 dicom uid and checksum constraints); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/imaging/imaging/migrations/__init__.py` | Django schema migration (  init  ); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/imaging/imaging/models.py` | Imaging schema for studies, series, instances, import jobs, report/annotation versions and event/audit records. |
| `backend/services/imaging/imaging/test_metadata.py` | Automated verification for metadata; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/imaging/imaging/validators.py` | DICOM UID and SHA-256 validation routines used by models/API. |
| `backend/services/imaging/manage.py` | Django command-line entry point for migrations, development server and management commands. |
| `backend/services/imaging/requirements.txt` | Pinned/runtime dependencies for the Imaging service image. |
| `backend/services/integrations/Dockerfile` | Service-specific container build recipe; installs that service dependencies and starts its Django runtime. |
| `backend/services/integrations/call24/__init__.py` | Python package marker. |
| `backend/services/integrations/call24/adapter.py` | Provider-neutral normalization/mapping adapter for incoming call intake. |
| `backend/services/integrations/call24/api.py` | Integrations HTTP endpoints for preview and health. |
| `backend/services/integrations/call24/apps.py` | Django app registration. |
| `backend/services/integrations/call24/cli.py` | Read-only command-line CSV preview/validation entry point. |
| `backend/services/integrations/call24/events.py` | Builds/validates versioned request-received integration events. |
| `backend/services/integrations/call24/import_service.py` | CSV batch parsing, validation, persistence and publish orchestration. |
| `backend/services/integrations/call24/management/__init__.py` | Python package marker. |
| `backend/services/integrations/call24/management/commands/__init__.py` | Django management command entry point (  init  ); invoked by operators/scripts and delegates to the owning registry workflow. |
| `backend/services/integrations/call24/management/commands/call24_import.py` | Django management command entry point (call24 import); invoked by operators/scripts and delegates to the owning registry workflow. |
| `backend/services/integrations/call24/test_adapter.py` | Automated verification for adapter; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/integrations/call24/test_events.py` | Automated verification for events; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/integrations/call24/test_import_service.py` | Automated verification for import service; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/integrations/call24/test_transport.py` | Automated verification for transport; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/integrations/call24/transport.py` | Transport boundary for delivery of normalized provider events. |
| `backend/services/integrations/config/__init__.py` | Python package marker for the Django service configuration. |
| `backend/services/integrations/config/errors.py` | Python package marker for the Django service configuration. |
| `backend/services/integrations/config/settings.py` | Django settings for this service: environment, installed apps, database, middleware and security configuration. |
| `backend/services/integrations/config/urls.py` | Django URL router; maps service API paths to view classes in its domain modules. |
| `backend/services/integrations/config/wsgi.py` | WSGI application entry point used by the service web runtime. |
| `backend/services/integrations/ledger/__init__.py` | Python package marker. |
| `backend/services/integrations/ledger/apps.py` | Django app registration. |
| `backend/services/integrations/ledger/consumer.py` | Consumes integration events and applies idempotency/order rules. |
| `backend/services/integrations/ledger/migrations/0001_initial.py` | Django schema migration (0001 initial); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/integrations/ledger/migrations/0002_integrationauditevent_integrationinboxreceipt_and_more.py` | Django schema migration (0002 integrationauditevent integrationinboxreceipt and more); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/integrations/ledger/migrations/0003_scope_rls.py` | Django schema migration (0003 scope rls); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/integrations/ledger/migrations/0004_call24requestprojection.py` | Django schema migration (0004 call24requestprojection); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/integrations/ledger/migrations/0005_call24_projection_rls.py` | Django schema migration (0005 call24 projection rls); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/integrations/ledger/migrations/__init__.py` | Django schema migration (  init  ); changes the owning service database in migration order and depends on its predecessor. See this file for exact table, column, constraint and RLS operations. |
| `backend/services/integrations/ledger/models.py` | Integration database schema: operation stream, external-operation ledger, intake import records, inbox/outbox and audit. |
| `backend/services/integrations/ledger/outbox.py` | Claims and publishes durable integration outbox records. |
| `backend/services/integrations/ledger/reconciliation.py` | Reconciles uncertain external operation states against remote evidence. |
| `backend/services/integrations/ledger/security.py` | Integration service scope and event authorization helpers. |
| `backend/services/integrations/ledger/sequence.py` | Allocates ordered aggregate operation sequence numbers. |
| `backend/services/integrations/ledger/test_consumer.py` | Automated verification for consumer; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/integrations/ledger/test_operations.py` | Automated verification for operations; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/integrations/ledger/test_outbox.py` | Automated verification for outbox; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/integrations/ledger/worker.py` | Worker entry point for queued external operations. |
| `backend/services/integrations/manage.py` | Django command-line entry point for migrations, development server and management commands. |
| `backend/services/integrations/odoo/__init__.py` | Python package marker. |
| `backend/services/integrations/odoo/adapter.py` | ERP adapter interface/client boundary; outbound writes remain gated. |
| `backend/services/integrations/odoo/events.py` | ERP request/result event mapping and validation. |
| `backend/services/integrations/odoo/simulator.py` | Local ERP simulator for deterministic integration development. |
| `backend/services/integrations/odoo/test_events.py` | Automated verification for events; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/services/integrations/requirements.txt` | Pinned/runtime dependencies for the Integrations service image. |
| `backend/tests/test_dashboard_backend_demo.mjs` | Automated verification for dashboard backend demo; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/tests/test_p1_ui_client.mjs` | Automated verification for p1 ui client; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/tests/test_secret_scan.py` | Automated verification for secret scan; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/tests/test_terraform_plan_policy.py` | Automated verification for terraform plan policy; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/tests/test_workbench.mjs` | Automated verification for workbench; exercises the adjacent service/module and protects its API or data behavior. |
| `backend/tools/__init__.py` | Marks backend tools as a Python package. |
| `backend/tools/check_contracts.py` | Validates OpenAPI and JSON schema contract files. |
| `backend/tools/integration_concurrency_smoke.py` | Exercises integration ledger concurrent operation behavior. |
| `backend/tools/postgres_smoke.py` | Exercises database connection and tenant/RLS isolation behavior. |
| `backend/tools/scheduling_concurrency_smoke.py` | Exercises scheduling conflict/concurrency behavior. |
| `backend/tools/secret_scan.py` | Scans repository inputs for accidental secrets. |
| `backend/tools/terraform_deployment_gate.py` | Coordinates manifest/plan checks before Terraform deployment. |
| `backend/tools/terraform_plan_policy.py` | Evaluates Terraform plan against deployment safety policy. |
| `backend-preview.html` | Standalone local backend demo page for registry, visit and pharmacy flows. |
| `backend-preview.js` | Client logic for the standalone backend demo page. |
| `backend-workbench.css` | Styles for backend workbench. |
| `backend-workbench.html` | Developer workbench UI for inspecting backend branch, roster, audit and APIs. |
| `backend-workbench.mjs` | Module logic for the backend workbench; calls protected local Clinical API. |
| `dailyreport.js` | Legacy daily report UI/data handling. |
| `dashboard-backend-demo.js` | Browser demo adapter for backend-facing dashboard interactions. |
| `docs/call-patient-intake-manual-uat-flow.md` | Frontend/UAT operator guidance for the named authentication or manual workflow. |
| `docs/uat-frontend-auth.md` | Frontend/UAT operator guidance for the named authentication or manual workflow. |
| `firebase.js` | Firebase initialization and shared legacy cloud service configuration. |
| `firebase.json` | Firebase Hosting/Emulator project configuration. |
| `index.html` | Main legacy application shell and page markup; loads root JS/CSS including P1 UI integration. |
| `lab.js` | Legacy laboratory screen behavior. |
| `manifest.json` | PWA manifest: app name, icons, display and install metadata. |
| `outputs/Local_Workbench_Audit_Proof.png` | Project asset; see its filename and owning directory for its consumer. |
| `outputs/tracker-summary-preview.png` | Project asset; see its filename and owning directory for its consumer. |
| `p1-ui.mjs` | API-backed R1–R3 frontend bridge for registration, leads, appointments, roster and related workflow panels. |
| `pharmacy.js` | Legacy pharmacy UI and Firebase data operations. |
| `pwa.js` | Registers/coordinates PWA behavior for the legacy shell. |
| `pyproject.toml` | Python lint/type configuration shared by backend tooling. |
| `storage.rules` | Firebase Storage access rules for legacy uploaded files. |
| `style.css` | Shared styles for the legacy shell and pages. |
| `sw.js` | Service worker for caching/offline shell behavior. |
| `timesheet.js` | Legacy timesheet UI/data behavior. |
| `uat-auth.mjs` | UAT browser authentication/session helper for local API demo. |
| `uat-config.example.js` | Example UAT endpoint/auth configuration; template only. |
| `uat-config.js` | Project asset; see its filename and owning directory for its consumer. |
| `xlsx.full.min.js` | Vendored XLSX browser library used by spreadsheet/report workflows. |
| `Moriton_Developer_Onboarding_AWS_Reference.docx` | Beginner-oriented Word reference generated from this handover; includes the AWS deployment path, identity onboarding, component status and official AWS links. |
| `outputs/moriton-aws-reference-layout.png` | Illustrative AWS architecture diagram embedded in the Word guide; it is not a live AWS console screenshot. |

