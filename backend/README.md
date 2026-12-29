# Moriton P1 backend

Three bounded services: `clinical`, `integrations`, and `imaging`. Each service owns an independent runtime, migrations, logical PostgreSQL database and API release. This repository currently contains the legacy browser/Firebase application; the backend below is a new foundation and does not silently dual-write to it.

## Local development

Install Python 3.12+ and Docker Compose, then run `docker compose -f backend/compose.yaml up --build`. This starts local-only PostgreSQL and service processes. No AWS resources or live vendor calls are configured. The Odoo adapter remains disabled by default.

Compose builds three independent service images with `MORITON_IMAGE_TAG` (default `local`). The legacy static frontend remains at the repository root; do not host it against production Firebase data as part of this local backend stack.

The Clinical service has a provider-neutral server-side session bridge. Mock login is disabled by default; to opt into a local-only demo, set `MORITON_LOCAL_AUTH_ENABLED=1` and configure `LOCAL_AUTH_*` in an untracked local `.env` file. The route is unavailable when `DJANGO_DEBUG=0`; never enable it in staging or production. Identity-provider signature verification and client session policy still need implementation/approval.

### Local frontend-to-backend demo

The primary R1–R3 UI is now embedded in the original shell at `index.html`.
Connect the separate, short-lived Clinical API session from the dashboard, then
open the existing **Horse registration** page. Its existing form submits horse,
owner/representative/payer/trainer roles and reception history atomically to
`POST /api/v1/registration-intakes`; registration does not create a visit.
Create a visit separately when the customer arrives. The existing
**Waiting room** page shows created visits. The existing **Scheduled visits** page hosts API-backed
appointments and roster views, while **History** hosts the scoped audit search.
Branch profile is part of the original dashboard. Contact candidates are
searched through the API and must be selected by staff. The original TEST/Firebase
login only opens the legacy shell; it does not grant Clinical API permissions.

`backend-workbench.html` remains available as a developer diagnostics page for
branch metadata, schedule/roster, audit and endpoint exploration. It is not the
primary registration interface and uses the same local Clinical API session
bridge and permission checks.

For a synthetic workbench identity, set `LOCAL_AUTH_PERMISSIONS` in the untracked
local environment to the actions that identity should exercise, for example:

```dotenv
LOCAL_AUTH_PERMISSIONS=branch.read,branch.manage,registry.read,registry.create,contact.read,contact.create,party.create,reception.read,reception.create,reception.assign,reception.link,visit.read,visit.create,visit.arrive,visit.assign,call24.intake.create,lead.read,lead.create,lead.update,lead.assign,lead.activity.create,appointment.read,appointment.request,appointment.confirm,appointment.arrive,appointment.cancel,appointment.reschedule,roster.read,roster.manage,audit.read,demo.resource.create
```

Run migrations before opening the workbench. Branch profiles are labels for the
session's already-authorized branch; creating or updating one requires the
server-side `branch.manage` permission. They do not grant membership, switch
scope or create a new operational branch. Contact, party and appointment
scope or create a new operational branch. Appointment service eligibility,
branch hours, shifts, qualification codes, configured resources and hard
overlaps are checked on the server. Multi-service bookings reserve the sum of
each service duration and its preparation/recovery buffers. Roster entries
support clinic, break, leave, on-call and field-duty types. The default
no-show grace period is 15 minutes and the default follow-up due time is 24
hours; both are configurable through environment settings.

Migration `0030` normalizes existing microchip identifiers where the normalized
value is not already in use; `0031` adds staff display names; `0032` adds roster
entry types; `0033` adds service bundles and appointment details; `0034` adds
cancellation requester and outcome fields; and `0035` records the trainer party
role and finalized branch-hours index name. Run the normal Django migration
command after deploying this release.

The application queues audited, provider-neutral notification, emergency
on-call and optional Calendly synchronization intents in the outbox. This does
not deliver messages or synchronize Calendly: production transport credentials,
customer contact resolution, Calendly account/event mapping, webhook trust,
retry and reconciliation policy still need Moriton configuration. Set
`CALENDLY_SYNC_ENABLED=1` only after a worker and adapter are configured; the
default is disabled. Emergency after-hours bookings and capacity overrides,
supervision, field travel, continuity ranking and workload thresholds remain
disabled pending approved rules. Registration microchip duplicate candidates
are shown for staff review and are never auto-merged.

Appointment cancellation and rescheduling require reasons; cancellation also
records the requester and outcome. Rescheduling clears confirmation and
requires a fresh confirmation. Follow-up work is available through the
branch-scoped appointment follow-up queue. Named staff appears only when a
display name has been supplied to the membership provisioning/update command;
otherwise the API can return only the actor ID.
Lead management uses separate permissions: `lead.read` views leads and their
timelines; `lead.create` creates a customer journey; `lead.update` changes lead
fields/status or links another intake; and `lead.activity.create` records a
contact attempt. Intake linking also requires `reception.read`; recording a
contact attempt also requires `lead.read`. These permissions remain subject to
the API's server-side organization and branch scope.
Lead request categories are captured as descriptive intake labels only; they do
not trigger clinical triage or scheduling rules. Closing a lead requires a
recorded reason. `lead.assign` allows assignment only to an active branch member
with `lead.read`. Appointment confirmation and arrival update linked lead status
and append lead history. Reception match suggestions are exact candidate hints;
staff must confirm identity and no record is linked or merged by the suggestion
endpoint. Intake review labels distinguish possible repeats, corrections,
cancellations, general enquiries and unrelated enquiries; these labels are
audited and do not merge or mutate related records.
Raw audit API access requires `audit.read` in the current organization/branch.
Cryptographic service assertion verification remains gated by the approved
algorithm/key/rotation ADR; no production trust scheme was enabled.

Lightweight verification:

```sh
DATABASE_URL=sqlite:////tmp/moriton-local-tests.sqlite3 backend/.venv/bin/python backend/services/clinical/manage.py test registry --noinput
node backend/tests/test_workbench.mjs
```

The legacy screens outside the R1–R3 integration continue to use Firebase. The original registration page now requires the local Clinical API session and only uses synthetic local backend data for that workflow. The standalone `backend-preview.html` remains available for registry, visit and pharmacy demonstrations.

Set these values in the untracked `backend/.env` file for a throwaway local identity:

```dotenv
MORITON_LOCAL_AUTH_ENABLED=1
MORITON_FRONTEND_ORIGIN=http://localhost:5500
LOCAL_AUTH_ACTOR_ID=11111111-1111-4111-8111-111111111111
LOCAL_AUTH_ORGANIZATION_ID=22222222-2222-4222-8222-222222222222
LOCAL_AUTH_BRANCH_ID=33333333-3333-4333-8333-333333333333
LOCAL_AUTH_ROLE=Local Demo
LOCAL_AUTH_PERMISSIONS=registry.read,registry.create,visit.create,appointment.request,appointment.confirm,appointment.arrive,demo.resource.create,pharmacy.read,pharmacy.prescribe,pharmacy.verify,pharmacy.dispense,pharmacy.administer
```

For a memory-light demonstration, start only PostgreSQL and Clinical (not Integrations or Imaging) with `docker compose --env-file backend/.env -f backend/compose.yaml up -d --build postgres clinical`, then serve the repository root with `python3 -m http.server 5500 --bind 127.0.0.1`. Open `http://localhost:5500/?localDemo=1&backendDemo=1` in the main dashboard. `localDemo=1` selects the local frontend mode and avoids the UAT Cognito redirect check; `backendDemo=1` shows the separate local backend demo panel. Connect the P1 Clinical API session, create synthetic records, and use the API-backed pages. The panel only accepts `http://localhost`, `http://127.0.0.1` or `http://[::1]` API addresses. The local mock session and scheduling-resource fixture endpoint are available only when both `DJANGO_DEBUG=1` and `MORITON_LOCAL_AUTH_ENABLED=1`.

The standalone workflow is `http://localhost:5500/backend-preview.html`; it demonstrates the Clinical horse API, local visits and pharmacy records. Stop the backend with `docker compose --env-file backend/.env -f backend/compose.yaml down` (do not add `-v` if you want to keep the local database volume).

The preview only reads and writes the local Clinical database. The mock session expires after ten minutes. Verification does not reserve Odoo stock, physical issue records do not post remotely, and medication administration does not create another stock movement. This is a development integration slice, not the production login or the full clinical registration flow; owner/reception linking, approved correction handling, billing policy and legacy Firebase migration are not wired to this page.

Install service dependencies from their individual `requirements.txt` files. Before serving real data, implement Cognito/session verification, branch-scoped authorization and PostgreSQL RLS as required by the LLD.

Call 24 CSV preview/validation: `python -m services.integrations.call24.cli FILE.csv`. It does not write to a database or create bookings. Parent task rows and child call rows are represented separately and linked using source IDs. See `docs/call24-import.md`.

For a local R1 end-to-end Call 24 proof, copy a reviewed CSV into the integrations container and run `python manage.py call24_import FILE --organization-id UUID --branch-id UUID --publish`. This is a local-only development path gated by `DEBUG`, explicit import/receiver flags, and a local bridge token; it persists the import batch, publishes versioned outbox events, and creates idempotent Clinical reception tasks. It does not automatically match a horse or create a visit. See `docs/call24-import.md` for boundaries and retry behavior.

Quality checks are defined in `.github/workflows/backend-quality.yml`. The development requirements include lint, typecheck, pytest, dependency audit and API/event contract validation. After Compose is running, `python backend/tools/postgres_smoke.py` checks database-role isolation and tenant RLS policies.

## Safety gates

Odoo outbound writes, AWS deployment, clinical signing/clearance decisions and imaging viewer claims are disabled pending acceptance evidence. This scaffold is not production ready.
