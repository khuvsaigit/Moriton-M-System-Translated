# Appointment and lead flow review

This review treats **Moriton First Release Appointment and Lead Management Flow.docx** as the product requirements source.The implementation below uses conservative defaults where the code can enforce them safely; client-specific configuration and third-party access remain explicit.

## Requirement coverage

| Flow area | Current implementation | Remaining dependency or limit |
|---|---|---|
| Operator intake | Separate restricted intake form; each call gets a distinct branch-scoped record, actor/time metadata, caller/location/service/horse/reason fields, and branch-time preference stored as entered. Operator source terminology is generic in the UI. | Permission grants already issued under the legacy provider-specific permission remain accepted during migration. Reassigning grants and session/device policy need confirmation. |
| Weak connection and retries | Operator intake and appointment submissions carry persistent idempotency keys. Replaying the same payload returns the original record; using the key with changed details returns a conflict. | Offline queueing and synchronization after the browser goes offline are not implemented. The browser keeps an in-flight retry key in session storage. |
| Intake matching and handling | Exact phone/name/identifier matches plus possible name matches for contacts, leads and horses; matching appointment suggestions are included when the user may read appointments. Suggestions never link, merge, modify or cancel records. Intake filters support caller/reason/service search, status, submit-time range, assignee and overdue follow-up. | A staff action that takes a selected matching appointment directly into its change flow can be improved; current users can review the appointment suggestion and use the appointment page. |
| Lead lifecycle | Separate leads, multiple linked intakes, assignment/reassignment, contact attempts, status history, closure reasons, timeline, follow-up dates and overdue queue. Appointment confirmation, check-in, cancellation, rescheduling, no-show and completion update linked lead status. | Approved closure reasons, contact SLAs, notifications and retention periods are not supplied. |
| Service and branch configuration | Branch timezone is editable as an IANA name (default `Asia/Ulaanbaatar`). Authorized managers can configure service duration, preparation/recovery buffers, qualification codes, one required resource type, assignment approval and effective weekly branch hours. Config changes are audited and versioned. | Service catalog and branch hours must be loaded with approved Moriton values before valid slots are available. The current service model supports one service code and one required resource type per appointment. |
| Valid slots and eligibility | Availability returns only slots within configured hours with an active service, covering practitioner shift, valid service qualification, available required resource and no practitioner/resource/horse overlap. Default slot step is 15 minutes. Confirmation and rescheduling re-run the checks server-side. | Field travel, owner/presenter overlap, supervisor availability, on-call priorities, clinical continuity and capacity thresholds require rules/data not present in the source system. Recommendations rank eligible vets by recorded daily booking count and name. |
| Assignment | Authorized staff can assign/reassign a veterinarian and resource with a required reason. Service configuration can require Head Doctor approval; approval/rejection is audited and pending assignments cannot be confirmed. | Permission names must be mapped to actual Moriton roles. Notifications to affected staff are not connected. |
| Appointment operations | Appointment records support care setting, arrival type, urgency, service, contact, reason and notes. Create, confirm, reassign, reschedule, cancel, check-in, start, no-show and completion paths are versioned and audited. Check-in can create and arrive a linked visit when the user has the required permissions. | Emergency/walk-in intake with incomplete horse identity, emergency alerts, inpatient conversion and full inpatient workflows need the clinic’s approved handoff. |
| Attendance and follow-up | Default no-show grace period is configurable through `APPOINTMENT_NO_SHOW_GRACE_MINUTES` and defaults to 15 minutes. Completion requires an outcome; follow-up outcomes require a due time, and linked leads enter the follow-up queue. | Moriton must approve the grace period and whether staff can close a no-show without follow-up. |
| Calendar and workload | Date-window schedule view supports windows up to 31 days. API filters include status/service/setting/arrival type/vet/resource. Workload includes appointment count, scheduled minutes, shift minutes remaining when roster data exists and a shift-over-capacity flag. | Day/week/month controls, field travel, on-call and inpatient responsibility views are not complete. |
| Calendly and notifications | Appointment records expose provider reference/sync state fields. | No Calendly API/webhook connection, retry/exception queue, customer messaging channel, message templates or recipient mapping is configured. It would be unsafe to claim sync is active; API credentials and the approved source-of-truth policy are required. |
| Audit and security | Branch-scoped RLS, server permission checks, version checks, append-only lead timeline, appointment/roster/config audit events and non-deleting operational records are used. | Trusted-device 30-day operator sessions cannot be completed until the identity provider’s device and revocation contracts are selected. Current server session age is one hour by default. |

## Defaults used

- Branch timezone defaults to `Asia/Ulaanbaatar`; each branch profile can set another IANA timezone. Appointment and roster `datetime-local` values are interpreted in the branch timezone, not the workstation timezone. Unconfirmed caller preferences remain raw local text.
- Availability searches use a 15-minute increment and look ahead seven days (the endpoint accepts one to fourteen days).
- No-show eligibility uses a 15-minute grace period, configurable by environment.
- A cancelled appointment sets a linked lead to **Follow-up Required**, assuming the caller may rebook. Staff may close the lead separately with a reason.
- Appointment completion outcome **No follow-up** closes a linked lead with a recorded closure reason. Contact/appointment follow-up requires a due timestamp; inpatient and referral outcomes move the lead to their corresponding statuses.
- No automatic identity merge, appointment cancellation, emergency triage, overbooking or customer notification occurs from a suggested match or label.
- A service’s reserved slot duration is `duration + preparation + recovery` minutes. If assignment approval is not set for a service, the staff assignment is treated as approved; the service can require approval explicitly.

## Questions and confirmations for Moriton

### Identity, operator access and records

1. Which identity provider and approved-device mechanism should operator accounts use? Is the proposed maximum session age 30 days approved, and what inactivity timeout should apply?
2. Which roles should receive `intake.operator.create`, `reception.read`, `lead.*`, `appointment.*`, `visit.*` and `roster.manage`? Should operators be able to submit to every branch where they have membership?
3. What is the authoritative source for people, horse records and appointment history? Who may merge or correct duplicate contacts/horses, and what confirmation is required?
4. Confirm the mandatory and optional horse/owner/representative/trainer/payer fields from the separate registration requirements, including microchip and registration-number formats.
5. What are the retention periods for raw call details, lead notes, contact attempts, appointment history and audit evidence?

### Intake and lead handling

6. Which intake fields are mandatory when caller phone, name, location or horse identity is unavailable? Is the Mongolian +976 eight-digit phone validation correct for every permitted caller number?
7. Which branch should own each intake: the operator’s active branch or the caller’s preferred clinic branch? Confirm the branch mapping and whether operators may select other branches.
8. Confirm lead statuses, allowed transitions and who may reopen/close leads. What approved closure reasons should replace or supplement free text?
9. Which contact channels, consent checks, contact-attempt limits, due-time SLAs and escalation rules apply? What should happen after cancellation, no-show, no response, referral or a completed visit?
10. Which request categories are valid, and what exact escalation should an emergency, potential inpatient, walk-in or surgery/specialist enquiry trigger?

### Scheduling configuration and assignment

11. Provide the approved service codes/names, durations, preparation/recovery buffers, required qualifications, supporting staff and required rooms/equipment. Can one appointment contain multiple services or reserve multiple resources?
12. Confirm each branch’s IANA timezone, regular hours, holiday exceptions and effective dates. Is `Asia/Ulaanbaatar` the correct default for each branch?
13. Provide the roster, leave/unavailability, on-call, field-duty and branch assignment data. Who may maintain these records and how are changes approved?
14. Provide the qualification codes, expiry rules, supervision requirements and approved supervisor list. Which services require Head Doctor assignment approval?
15. Which conflicts are hard blocks versus warnings? Define travel buffers, owner/presenter overlap checks, daily workload/capacity limits, emergency overrides and which role approves each override.
16. Should an appointment reserve the vet for preparation/recovery buffers, or only reserve the room/equipment for those buffers? Current duration uses the combined service and buffer minutes.
17. Confirm the proposed 15-minute no-show grace period, required contact attempts and permitted no-show closure reasons.

### Calendly, messages and outage handling

18. Provide the Calendly organization/event-type setup, API credentials, webhook signing secret, permitted callback URLs and the technical owner for access. Which system is authoritative if a booking changes in both systems?
19. Which bookings require receptionist approval before confirmation? What should happen when Calendly proposes a time that becomes unavailable before Clinical confirms it?
20. Should generic and lead-specific booking links be enabled? What customer fields may be prefilled, how long should links remain valid, and must they be single-use?
21. Provide approved message templates, languages, channels, timing, reminder rules and the appointment-contact selection rule. Who may view/retry failed notifications?
22. Confirm retry limits/backoff, exception-queue ownership and manual recovery steps for Calendly or messaging outages. Should appointment creation continue when external synchronization is unavailable?

### Walk-ins, emergencies and visit completion

23. What minimum identity is needed to create an emergency/walk-in record without delaying care? Who can create a temporary horse/contact record and reconcile it later?
24. How should the on-call veterinarian be mapped from roster entries to user accounts, and what alert channels are approved?
25. Confirm check-in permissions and whether every checked-in appointment should atomically create a visit and waiting-room entry.
26. Which visit completion outcomes are required, which roles can record them, and what due-date defaults/owners apply to follow-up?
27. What inpatient conversion/departure flow should an appointment completion launch? Which screening, isolation, billing and notifications are mandatory at that point?

