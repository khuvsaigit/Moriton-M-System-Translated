from datetime import datetime, timezone
from uuid import UUID, uuid4

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import (
    AuditEvent,
    BranchProfile,
    ClinicalNoteRevision,
    Contact,
    InboxReceipt,
    Lead,
    LeadActivity,
    Practitioner,
    ReceptionTask,
    ReceptionTaskHistory,
    ServiceMembership,
    Visit,
    VisitAssignment,
)
from .consumer import consume_event
from .workflows import (
    DomainConflict,
    DuplicateIdentity,
    create_horse,
    ingest_call24_request,
    set_horse_party_role,
    transition_reception_task,
)


class RegistryWorkflowTests(TestCase):
    def setUp(self):
        self.organization_id = uuid4()
        self.branch_id = uuid4()
        self.actor_id = uuid4()

    def create_horse(self, **overrides):
        values = {"organization_id": self.organization_id, "branch_id": self.branch_id,
                  "actor_id": self.actor_id, "name": "Silver Star", "tamga": "S-19"}
        values.update(overrides)
        return create_horse(**values)

    def test_duplicate_candidates_require_human_review_and_phone_is_not_identity(self):
        horse = self.create_horse(identifiers=[{"type": "microchip", "value": "chip-1"}])
        with self.assertRaises(DuplicateIdentity) as caught:
            self.create_horse(identifiers=[{"type": "microchip", "value": "chip-1"}])
        self.assertEqual([item.id for item in caught.exception.candidates], [horse.id])

        contact_a = Contact.objects.create(organization_id=self.organization_id, branch_id=self.branch_id,
                                           created_by=self.actor_id, display_name="Owner A", normalized_phone="00123")
        contact_b = Contact.objects.create(organization_id=self.organization_id, branch_id=self.branch_id,
                                           created_by=self.actor_id, display_name="Owner B", normalized_phone="00123")
        self.assertNotEqual(contact_a.id, contact_b.id)

    def test_microchip_is_normalized_before_duplicate_review(self):
        horse = self.create_horse(identifiers=[{"type": "microchip", "value": "98 76-AB 12"}])
        identifier = horse.identifiers.get()
        self.assertEqual(identifier.value, "9876AB12")
        with self.assertRaises(DuplicateIdentity) as caught:
            self.create_horse(name="Another horse", identifiers=[{"type": "microchip", "value": "9876ab12"}])
        self.assertEqual(caught.exception.candidates[0].id, horse.id)

    def test_party_role_requires_same_scope_and_valid_time_window(self):
        horse = self.create_horse()
        contact = Contact.objects.create(organization_id=self.organization_id, branch_id=self.branch_id,
                                         created_by=self.actor_id, display_name="Owner")
        valid_from = datetime(2026, 10, 1, tzinfo=timezone.utc)
        role = set_horse_party_role(organization_id=self.organization_id, branch_id=self.branch_id,
                                    actor_id=self.actor_id, horse=horse, contact=contact,
                                    role="owner", valid_from=valid_from)
        self.assertIsNone(role.valid_to)
        foreign = Contact.objects.create(organization_id=self.organization_id, branch_id=uuid4(),
                                         created_by=self.actor_id, display_name="Other branch")
        with self.assertRaises(ValueError):
            set_horse_party_role(organization_id=self.organization_id, branch_id=self.branch_id,
                                 actor_id=self.actor_id, horse=horse, contact=foreign,
                                 role="owner", valid_from=valid_from)

    def test_call24_projection_is_idempotent_and_keeps_time_zone_unconfirmed(self):
        message_id = uuid4()
        envelope = {
            "schema_version": 1, "message_id": str(message_id),
            "message_type": "call24.request.received.v1", "producer": "integrations",
            "destination": "clinical", "organization_id": str(self.organization_id),
            "branch_id": str(self.branch_id), "aggregate_id": str(uuid4()),
            "aggregate_version": 1, "operation_id": str(uuid4()),
            "correlation_id": str(uuid4()), "causation_id": None,
            "occurred_at": "2026-10-30T10:00:00+00:00", "actor_reference": "call24-csv-import-adapter",
            "policy_version": "call24-csv-mapping-v1",
            "payload": {"source_request_id": "TASK-1", "source_call_ids": ["CALL-1"],
                        "status": "open", "received_at": None, "source_time_local": "2026-10-30T10:00:00",
                        "category_labels": ["Үзлэг"], "customer_name": "Synthetic owner",
                        "phone": "00123", "summary": "Synthetic request", "complaint": None,
                        "source_revision": "a" * 64, "matching_status": "unconfirmed"},
        }
        task, created = ingest_call24_request(envelope)
        self.assertTrue(created)
        self.assertEqual(task.status, ReceptionTask.Status.NEW)
        self.assertEqual(task.requested_at, None)
        self.assertEqual(task.source_time_local, "2026-10-30T10:00:00")
        self.assertEqual(task.identity_status, "unconfirmed")
        repeated, created_again = ingest_call24_request(envelope)
        self.assertFalse(created_again)
        self.assertEqual(repeated.id, task.id)
        envelope["payload"]["summary"] = "Changed body using same message ID"
        with self.assertRaises(ValueError):
            ingest_call24_request(envelope)

    def test_call24_out_of_order_source_revision_cannot_regress_reception_projection(self):
        aggregate_id = uuid4()
        correlation_id = uuid4()

        def event(version, message_id, revision, summary):
            return {
                "schema_version": 1, "message_id": str(message_id),
                "message_type": "call24.request.received.v1", "producer": "integrations",
                "destination": "clinical", "organization_id": str(self.organization_id),
                "branch_id": str(self.branch_id), "aggregate_id": str(aggregate_id),
                "aggregate_version": version, "operation_id": str(uuid4()),
                "correlation_id": str(correlation_id), "causation_id": None,
                "occurred_at": "2026-11-05T00:00:00+00:00",
                "actor_reference": "call24-local-import", "policy_version": "call24-csv-mapping-v1",
                "payload": {"source_request_id": "TASK-VERSIONED", "source_call_ids": [],
                            "status": "answered", "received_at": None,
                            "source_time_local": "2026-09-04T10:15:00", "category_labels": [],
                            "customer_name": "Synthetic", "phone": None, "summary": summary,
                            "source_revision": revision, "complaint": None,
                            "matching_status": "unconfirmed"},
            }

        latest, created = ingest_call24_request(event(2, uuid4(), "b" * 64, "new revision"))
        self.assertTrue(created)
        stale, stale_created = ingest_call24_request(event(1, uuid4(), "a" * 64, "old revision"))
        latest.refresh_from_db()
        self.assertFalse(stale_created)
        self.assertEqual(stale.id, latest.id)
        self.assertEqual(latest.source_aggregate_version, 2)
        self.assertEqual(latest.source_revision, "b" * 64)
        self.assertEqual(latest.summary, "new revision")
        self.assertEqual(InboxReceipt.objects.filter(producer="integrations").count(), 2)

    def test_reception_actions_use_optimistic_versions_and_keep_history(self):
        horse = self.create_horse()
        task = ReceptionTask.objects.create(
            organization_id=self.organization_id, branch_id=self.branch_id,
            created_by=self.actor_id, source="manual", customer_name="Synthetic",
        )
        assigned_to = uuid4()
        task = transition_reception_task(task_id=task.id, organization_id=self.organization_id,
                                         branch_id=self.branch_id, actor_id=self.actor_id,
                                         action="assign", expected_version=1, assigned_to=assigned_to)
        self.assertEqual(task.status, ReceptionTask.Status.ASSIGNED)
        with self.assertRaises(DomainConflict):
            transition_reception_task(task_id=task.id, organization_id=self.organization_id,
                                      branch_id=self.branch_id, actor_id=self.actor_id,
                                      action="link", expected_version=1, horse_id=horse.id)
        task = transition_reception_task(task_id=task.id, organization_id=self.organization_id,
                                         branch_id=self.branch_id, actor_id=self.actor_id,
                                         action="link", expected_version=2, horse_id=horse.id)
        self.assertEqual(task.linked_horse_id, horse.id)
        self.assertEqual(ReceptionTaskHistory.objects.filter(task=task).count(), 2)
        self.assertEqual(AuditEvent.objects.filter(aggregate_id=task.id).count(), 2)


class R1VerticalSliceApiTests(TestCase):
    def setUp(self):
        self.organization_id = uuid4()
        self.branch_id = uuid4()
        self.actor_id = uuid4()
        BranchProfile.objects.create(organization_id=self.organization_id, branch_id=self.branch_id,
            created_by=self.actor_id, display_name="Synthetic intake branch", code="SYN-INTAKE")
        self.permissions = [
            "branch.read", "registry.read", "registry.create", "reception.read", "reception.create",
            "reception.assign", "reception.link", "reception.resolve", "visit.read",
            "visit.create", "visit.arrive", "visit.assign", "clinical_note.draft.write",
            "contact.read", "contact.create", "party.create", "roster.read", "roster.manage", "lead.update",
            "call24.intake.create",
        ]
        ServiceMembership.objects.create(
            organization_id=self.organization_id, branch_id=self.branch_id,
            actor_id=self.actor_id, role="operator", permissions=self.permissions,
            active=True, policy_version=1,
        )
        self.client = APIClient()
        session = self.client.session
        from datetime import timedelta
        from django.utils import timezone
        session["moriton_identity"] = {
            "actor_id": str(self.actor_id), "organization_id": str(self.organization_id),
            "branch_id": str(self.branch_id), "role": "operator", "policy_version": 1,
            "expires_at": (timezone.now() + timedelta(minutes=10)).isoformat(),
        }
        session.save()

    def test_manual_reception_queue_api(self):
        response = self.client.post("/api/v1/reception/tasks", {
            "customer_name": "Synthetic manual intake", "phone": "00123", "summary": "Manual request",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["status"], ReceptionTask.Status.NEW)
        self.assertEqual(self.client.get("/api/v1/reception/tasks").status_code, 200)

    def test_intake_review_classification_is_versioned_and_audited(self):
        task = self.client.post("/api/v1/reception/tasks", {
            "customer_name": "Synthetic possible repeat", "phone": "00123", "summary": "Review request",
        }, format="json")
        self.assertEqual(task.status_code, 201, task.data)
        classified = self.client.post(f"/api/v1/reception/tasks/{task.data['id']}/actions", {
            "action": "classify", "label": "possible_repeat", "reason": "Same caller and request window",
            "expected_version": task.data["version"],
        }, format="json")
        self.assertEqual(classified.status_code, 200, classified.data)
        self.assertEqual(classified.data["review_label"], "possible_repeat")
        self.assertTrue(ReceptionTaskHistory.objects.filter(task_id=task.data["id"], action="classify",
            actor_id=self.actor_id).exists())
        self.assertTrue(AuditEvent.objects.filter(aggregate_id=task.data["id"], action="reception.classified").exists())

    def test_general_enquiry_resolution_closes_intake_with_reason_and_audit(self):
        task = self.client.post("/api/v1/reception/tasks", {
            "customer_name": "Synthetic general enquiry", "phone": "00124", "summary": "Asked about services",
        }, format="json")
        self.assertEqual(task.status_code, 201, task.data)
        resolved = self.client.post(f"/api/v1/reception/tasks/{task.data['id']}/actions", {
            "action": "resolve_enquiry", "outcome": "general_enquiry",
            "reason": "Service information provided; no horse record or booking required.",
            "expected_version": task.data["version"],
        }, format="json")
        self.assertEqual(resolved.status_code, 200, resolved.data)
        self.assertEqual(resolved.data["status"], ReceptionTask.Status.RESOLVED)
        self.assertEqual(resolved.data["review_label"], "general_enquiry")
        self.assertTrue(ReceptionTaskHistory.objects.filter(task_id=task.data["id"], action="resolve_enquiry",
            actor_id=self.actor_id).exists())

    def test_operator_intake_returns_readable_datetime_phone_reference(self):
        response = self.client.post("/api/v1/reception/tasks", {
            "source": "call24_operator", "customer_name": "Synthetic caller",
            "phone": "+976 9911 2233", "summary": "Synthetic intake",
            "intake_details": {"preferred_branch_id": str(self.branch_id)},
            "idempotency_key": str(uuid4()),
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["phone"], "+97699112233")
        self.assertRegex(response.data["intake_id"], r"^I\d{6}-[A-Z2-7]{3}12233$")
        self.assertLessEqual(len(response.data["intake_id"]), 16)
        self.assertEqual(str(UUID(response.data["id"])), response.data["id"])

    def test_synthetic_reception_to_visit_assignment_and_draft_note_flow(self):
        horse_response = self.client.post("/api/v1/horses", {
            "name": "Synthetic Horse", "tamga": "SYN-001",
            "identifiers": [{"type": "local_test", "value": "synthetic-id-1"}],
        }, format="json")
        self.assertEqual(horse_response.status_code, 201, horse_response.data)
        horse_id = horse_response.data["id"]

        duplicate = self.client.post("/api/v1/horses", {"name": "Synthetic Horse", "tamga": "SYN-001"}, format="json")
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.data["error"]["code"], "duplicate_candidate")

        event = {
            "schema_version": 1, "message_id": str(uuid4()),
            "message_type": "call24.request.received.v1", "producer": "integrations",
            "destination": "clinical", "organization_id": str(self.organization_id),
            "branch_id": str(self.branch_id), "aggregate_id": str(uuid4()),
            "aggregate_version": 1, "operation_id": str(uuid4()),
            "correlation_id": str(uuid4()), "causation_id": None,
            "occurred_at": "2026-10-30T10:00:00+00:00", "actor_reference": "call24-csv-import-adapter",
            "policy_version": "call24-csv-mapping-v1",
            "payload": {"source_request_id": "SYNTHETIC-TASK-1", "source_call_ids": ["SYNTHETIC-CALL-1"],
                        "status": "open", "received_at": None, "source_time_local": "2026-10-30T10:00:00",
                        "category_labels": ["Synthetic consultation"], "customer_name": "Synthetic owner",
                        "phone": "00123", "summary": "Synthetic test intake", "complaint": None,
                        "source_revision": "b" * 64, "matching_status": "unconfirmed"},
        }
        task_id, created = consume_event(event)
        self.assertTrue(created)
        task = ReceptionTask.objects.get(pk=task_id)
        self.assertEqual(task.phone, "00123")
        self.assertEqual(task.identity_status, "unconfirmed")

        assigned = self.client.post(f"/api/v1/reception/tasks/{task_id}/actions", {
            "action": "assign", "assigned_to": str(uuid4()), "expected_version": 1,
        }, format="json")
        self.assertEqual(assigned.status_code, 200, assigned.data)
        self.assertEqual(assigned.data["status"], ReceptionTask.Status.ASSIGNED)

        linked = self.client.post(f"/api/v1/reception/tasks/{task_id}/actions", {
            "action": "link", "horse_id": horse_id, "expected_version": 2,
        }, format="json")
        self.assertEqual(linked.status_code, 200, linked.data)
        self.assertEqual(linked.data["identity_status"], "staff_linked")

        visit_response = self.client.post("/api/v1/visits", {
            "horse_id": horse_id, "reception_task_id": task_id,
        }, format="json")
        self.assertEqual(visit_response.status_code, 201, visit_response.data)
        visit_id = visit_response.data["id"]
        self.assertNotEqual(visit_id, horse_id)
        self.assertEqual(visit_response.data["status"], Visit.Status.REGISTERED)

        arrival = self.client.post(f"/api/v1/visits/{visit_id}/arrival", {"expected_version": 1}, format="json")
        self.assertEqual(arrival.status_code, 200, arrival.data)
        self.assertEqual(arrival.data["status"], Visit.Status.ARRIVED)

        practitioner = Practitioner.objects.create(organization_id=self.organization_id,
            branch_id=self.branch_id, created_by=self.actor_id, display_name="Synthetic Vet")
        assignment = self.client.post(f"/api/v1/visits/{visit_id}/assignments", {
            "practitioner_id": str(practitioner.id), "reason": "Synthetic assignment",
        }, format="json")
        self.assertEqual(assignment.status_code, 201, assignment.data)
        self.assertEqual(VisitAssignment.objects.filter(visit_id=visit_id).count(), 1)

        note_response = self.client.post(f"/api/v1/visits/{visit_id}/draft-notes", {
            "body": "Synthetic draft note", "note_type": "general",
        }, format="json")
        self.assertEqual(note_response.status_code, 201, note_response.data)
        note_id = note_response.data["id"]
        revised = self.client.post(f"/api/v1/clinical-notes/{note_id}/revisions", {
            "expected_version": 1, "body": "Revised synthetic draft",
        }, format="json")
        self.assertEqual(revised.status_code, 200, revised.data)
        self.assertEqual(revised.data["status"], "DRAFT")
        self.assertEqual(ClinicalNoteRevision.objects.filter(note_id=note_id).count(), 2)
        self.assertGreaterEqual(AuditEvent.objects.count(), 7)

    @override_settings(DEBUG=True, MORITON_LOCAL_AUTH_ENABLED=True)
    def test_registration_intake_is_atomic_and_does_not_create_a_visit(self):
        visits_before = Visit.objects.count()
        response = self.client.post("/api/v1/registration-intakes", {
            "horse": {"name": "Synthetic Intake Horse", "breed": "Test breed", "identifiers": []},
            "parties": [{"role": "owner", "display_name": "Synthetic Owner", "phone": "0000000000"},
                        {"role": "trainer", "display_name": "Synthetic Trainer", "phone": "0000000001"}],
            "phone": "0000000000", "summary": "Synthetic intake summary",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertNotIn("visit", response.data)
        self.assertEqual(Visit.objects.count(), visits_before)
        self.assertEqual(response.data["horse"]["name"], "Synthetic Intake Horse")
        self.assertEqual(response.data["parties"][0]["contact"]["display_name"], "Synthetic Owner")
        self.assertEqual(response.data["parties"][1]["role"], "trainer")
        self.assertEqual(response.data["parties"][1]["contact"]["display_name"], "Synthetic Trainer")
        self.assertIn("Synthetic intake summary", response.data["reception_task"]["summary"])

    def test_manual_lead_status_change_requires_reason_and_records_actor(self):
        lead = Lead.objects.create(organization_id=self.organization_id, branch_id=self.branch_id,
            created_by=self.actor_id, contact_name="Synthetic lead", status=Lead.Status.NEW)
        denied = self.client.patch(f"/api/v1/leads/{lead.id}", {
            "status": Lead.Status.UNDER_REVIEW, "expected_version": lead.version,
        }, format="json")
        self.assertEqual(denied.status_code, 400, denied.data)
        changed = self.client.patch(f"/api/v1/leads/{lead.id}", {
            "status": Lead.Status.UNDER_REVIEW, "reason": "Staff reviewed the enquiry",
            "expected_version": lead.version,
        }, format="json")
        self.assertEqual(changed.status_code, 200, changed.data)
        event = LeadActivity.objects.get(lead=lead, kind="status_changed")
        self.assertEqual(event.actor_id, self.actor_id)
        self.assertEqual(event.details["reason"], "Staff reviewed the enquiry")

    @override_settings(DEBUG=True, MORITON_LOCAL_AUTH_ENABLED=True)
    def test_roster_admin_records_practitioner_qualification_and_shift_with_audit(self):
        created = self.client.post("/api/v1/roster/practitioners", {
            "display_name": "Synthetic Roster Vet",
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        practitioner_id = created.data["id"]
        qualification = self.client.post(f"/api/v1/roster/practitioners/{practitioner_id}/entries", {
            "kind": "qualification", "code": "SYNTHETIC-QA",
            "valid_from": "2026-11-20T00:00:00+00:00",
        }, format="json")
        self.assertEqual(qualification.status_code, 201, qualification.data)
        shift = self.client.post(f"/api/v1/roster/practitioners/{practitioner_id}/entries", {
            "kind": "shift", "starts_at": "2026-11-20T09:00:00+00:00",
            "ends_at": "2026-11-20T17:00:00+00:00",
        }, format="json")
        self.assertEqual(shift.status_code, 201, shift.data)
        self.assertEqual(AuditEvent.objects.filter(action__startswith="roster.").count(), 3)
