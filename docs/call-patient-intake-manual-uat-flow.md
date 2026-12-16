# Calling Patient Intake Management: Manual UAT Flow

Use synthetic names and phone numbers only. Do not enter real client or patient data in UAT.

## Before you start

- Deploy the backend image containing the current-branch profile and Mongolian phone validation changes.
- Upload the frontend and invalidate the CloudFront cache for `index.html`, `p1-ui.mjs`, `uat-auth.mjs` and `style.css`.
- Sign in through the approved Cognito UAT account.
- The user should have the relevant server-side permissions:
  - Intake capture: `call24.intake.create` and `branch.read`.
  - Current-branch profile setup: `branch.manage`.
  - Intake queue and matching: `reception.read`; assignment additionally needs `reception.assign`.
  - Lead create and queue: `lead.create` and `lead.read`.
  - Contact attempts and timeline: `lead.activity.create` and `lead.read`.
  - Intake linking: `lead.update` and `reception.read`.
  - Lead status updates: `lead.update`; assignment additionally needs `lead.assign`.
- Open browser Developer Tools → **Network** → **Fetch/XHR**. Enable **Preserve log** so requests remain visible while moving between workflow screens.

## 1. Set up the current branch profile

This screen edits metadata for the branch already authorized by the signed-in session. It does not create an operational branch or change the session’s branch scope.

1. Open **Dashboard** and enter the current branch name and branch code.
2. Click **Save profile**.
3. Confirm `POST /api/v1/branches/current` returns **201** on first save. If updating an existing profile, confirm `PATCH /api/v1/branches/current` returns **200**.
4. Confirm the page reports that the profile is saved.

The current selector lists only branch profiles visible within the user's server-authorized branch scope. If the organization needs users to choose from branches outside their active scope, that requires an approved cross-branch directory permission and API contract; this flow does not bypass branch-level row security.

## 2. Save a caller intake and create a lead now

1. Open **Calling patient intake** → **Calling patient details**.
2. Enter a synthetic caller name and address, then select a **Preferred Branch**.
   - If no branch appears, check the branch profile and `branch.read` permission before continuing.
3. Enter a valid Mongolian phone number, such as `+976 9911 2233` or `+976 1 145 2222`.
4. Enter a requested service, horse reference if known, preferred appointment time if known, and call reason/notes.
5. Set **Create Lead** to **Now** and click **Save details**.
6. Confirm **one** `POST /api/v1/reception/tasks` request returns **201**. Confirm the response includes the internal UUID `id`, an `intake_id` no longer than 16 characters in `IYYMMDD-XXXNNNNN` format, and the normalized `+976########` phone. The final five characters are the phone's last five digits; the three-character prefix is derived from the exact UTC submission time, normalized phone, and UUID.
   - Example for `+97699112233`: `I261216-K5N12233`.
   - The queue and intake selectors show `intake_id`; API actions and lead linking continue to use the UUID `id`.
7. Confirm the app opens **Create Lead** with caller, phone, service, summary and intake link prefilled.
8. If the intake was saved without a request summary, confirm the app alerts you and focuses the missing summary. Add a summary.
9. Click **Create lead**. Confirm `POST /api/v1/leads` returns **201** and the intake now shows as linked.

## 3. Check Mongolian phone validation

1. Return to **Calling patient details**.
2. Try `99112233` and `+976 9911 223`, then attempt to save.
3. Confirm each is rejected with a clear validation message and no `POST /api/v1/reception/tasks` request.
4. Enter `+976 9911 2233`; confirm it passes browser validation and is sent to the API as `+97699112233`.

## 4. Save an intake and create a lead later

1. Save another synthetic caller intake with **Create Lead** set to **Later**.
2. Confirm `POST /api/v1/reception/tasks` returns **201** and the screen stays on **Calling patient details**.
3. Confirm the new item appears in **Call intake queue** without a lead link.
4. From the queue, choose **Create lead** for that intake.
5. Confirm **Create Lead** opens with the intake fields filled, then save it and confirm `POST /api/v1/leads` returns **201**.

## 5. Record a contact attempt

1. Open **Record Contact Attempt**.
2. Select a lead, choose a contact channel, enter an outcome, and optionally add a next action, notes and next-contact time with a timezone offset.
3. Click **Save contact attempt**.
4. Confirm `POST /api/v1/leads/{lead_id}/activities` returns **201**.
5. Confirm the workflow opens **Lead Timeline** and shows the recorded attempt.

## 6. Check the lead queue and lead actions

1. Open **Lead Queue** and confirm `GET /api/v1/leads` returns the branch-scoped leads.
2. Search by caller name or phone; confirm a filtered `GET /api/v1/leads?q=...` request.
3. Change status or follow-up filters and confirm the queue refreshes.
4. If the session has `lead.update`, change an eligible status and confirm `PATCH /api/v1/leads/{lead_id}` succeeds. Closing a lead requires a reason.
5. If the session has both `lead.assign` and `lead.update`, assign a lead and confirm the assignment is reflected in the queue and history.
6. Use **View timeline** and confirm `GET /api/v1/leads/{lead_id}/activities` succeeds.

## 7. Link another intake to an existing lead

1. Save a third intake using **Later**.
2. Open **Link Intake**.
3. Select an existing lead and the unlinked intake, then click **Link intake**.
4. Confirm `POST /api/v1/leads/{lead_id}/intakes` returns **200** and the queue shows the intake as linked.
5. Open the lead timeline and confirm a link activity was added. No records should be merged or deleted.

## Expected error handling

- **No request and browser validation appears:** a required field is empty or invalid. Check phone format and Preferred Branch.
- **400:** inspect the response body for the exact field validation message.
- **401:** sign in again; the UAT token expired.
- **403:** the signed-in membership lacks the endpoint’s permission. Do not grant permissions in the browser; update the server-side membership through the approved process.
- **404 on branch choices:** confirm the deployed backend contains `/api/v1/branches/choices`.
- **No branch choice:** save the current-branch profile with `branch.manage`, then refresh the intake workflow.
- For each save, confirm one expected write request only and verify the returned record ID appears in the UI.
