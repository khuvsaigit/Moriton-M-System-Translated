"""Clinical service HTTP API; domain behavior lives in registry.workflows."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import timezone as datetime_timezone
from uuid import UUID

from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils.dateparse import parse_datetime
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .errors import api_error
from .models import (
    Appointment, AuditEvent, BranchProfile, ClinicalNote, Contact, Horse, HorseIdentifier, Lead, LeadActivity, PhysicalMedicationIssue,
    Practitioner, Prescription, PrescriptionLine, ReceptionTask, ReceptionTaskHistory, ScheduleResource, ServiceMembership, Visit,
)
from .pharmacy import (
    create_charge_source, create_draft_prescription, record_administration,
    record_correction_intent, record_physical_issue, verify_prescription,
)
from .security import authorize, scoped_atomic
from .scheduling import (
    approve_appointment_assignment, assign_appointment, cancel_appointment, check_in_appointment, complete_appointment,
    confirm_appointment, mark_appointment_arrived, mark_appointment_no_show,
    request_appointment, reschedule_appointment, start_appointment,
)
from .workflows import (
    DomainConflict,
    DuplicateIdentity,
    assign_visit,
    create_horse,
    create_manual_reception_task,
    create_visit,
    find_horse_candidates,
    record_arrival,
    revise_draft_note,
    search_horses,
    transition_reception_task,
    write_draft_note,
)


def normalize_mongolian_phone(value):
    """Return E.164-like +976 + eight national digits, or None if invalid."""
    compact = re.sub(r"[\s().-]", "", str(value or ""))
    return compact if re.fullmatch(r"\+976\d{8}", compact) else None


def _scope(request, action: str):
    scope = getattr(request, "moriton_scope", None)
    if scope is None or not authorize(
        scope, action=action, organization_id=scope.organization_id if scope else UUID(int=0),
        branch_id=scope.branch_id if scope else UUID(int=0),
        expected_policy_version=scope.policy_version if scope else -1,
    ):
        raise PermissionDenied("The active user is not authorized for this action.")
    return scope


def _uuid(value, field: str) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValidationError({field: ["A valid UUID is required."]}) from exc


def _version(data) -> int:
    value = data.get("expected_version")
    if type(value) is not int or value < 1:
        raise ValidationError({"expected_version": ["A positive integer is required."]})
    return value


def _horse_json(horse: Horse, reasons: list[str] | None = None) -> dict:
    value = {"id": str(horse.id), "name": horse.name, "tamga": horse.tamga,
             "breed": horse.breed, "version": horse.version}
    if reasons is not None:
        value["candidate_reasons"] = reasons
    return value


def _task_json(task: ReceptionTask) -> dict:
    submitted_at = task.created_at.astimezone(datetime_timezone.utc)
    submitted_at_full = submitted_at.strftime("%Y%m%dT%H%M%SZ")
    submitted_date = submitted_at.strftime("%y%m%d")
    phone_digits = re.sub(r"\D", "", task.phone)
    reference_seed = f"{submitted_at_full}|{phone_digits}|{task.id}"
    digest = base64.b32encode(hashlib.sha256(reference_seed.encode("utf-8")).digest()).decode("ascii")
    unique_suffix = digest[:3]
    phone_suffix = phone_digits[-5:].zfill(5)
    readable_intake_id = f"I{submitted_date}-{unique_suffix}{phone_suffix}"
    assigned_name = ServiceMembership.objects.filter(organization_id=task.organization_id,
        branch_id=task.branch_id, actor_id=task.assigned_to, active=True).exclude(display_name="").values_list("display_name", flat=True).first() if task.assigned_to else None
    return {"id": str(task.id), "intake_id": readable_intake_id,
            "branch_id": str(task.branch_id),
            "source": task.source, "source_request_id": task.source_request_id,
            "status": task.status, "customer_name": task.customer_name, "phone": task.phone,
            "summary": task.summary, "intake_details": task.intake_details,
            "identity_status": task.identity_status,
            "review_label": str((task.intake_details or {}).get("review_label", "unreviewed")),
            "source_aggregate_version": task.source_aggregate_version,
            "created_at": task.created_at.isoformat(), "created_by": str(task.created_by),
            "assigned_to": str(task.assigned_to) if task.assigned_to else None,
            "assigned_to_name": assigned_name,
            "horse_id": str(task.linked_horse_id) if task.linked_horse_id else None,
            "lead_id": str(task.lead_id) if task.lead_id else None,
            "visit_id": str(task.visit_id) if task.visit_id else None,
            "requested_at": task.requested_at.isoformat() if task.requested_at else None,
            "version": task.version}


def _visit_json(visit: Visit) -> dict:
    assignments = visit.assignments.order_by("-assigned_at")
    latest = assignments.first()
    current_note = visit.notes.order_by("-created_at").first()
    latest_revision = (current_note.revisions.order_by("-revision").first() if current_note else None)
    return {"id": str(visit.id), "horse_id": str(visit.horse_id), "slip_number": visit.slip_number,
            "status": visit.status, "arrived_at": visit.arrived_at.isoformat() if visit.arrived_at else None,
            "arrival_recorded_by": str(visit.arrival_recorded_by) if visit.arrival_recorded_by else None,
            "assigned_practitioner_id": str(latest.practitioner_id) if latest else None,
            "draft_note": ({"id": str(current_note.id), "status": current_note.status,
                            "version": current_note.version, "body": latest_revision.body if latest_revision else ""}
                           if current_note else None),
            "version": visit.version}


def _prescription_json(prescription: Prescription) -> dict:
    lines = []
    for line in prescription.lines.order_by("created_at", "id"):
        issues = [{"id": str(issue.id), "quantity": str(issue.quantity), "unit": issue.unit,
                   "issued_at": issue.issued_at.isoformat(),
                   "external_posting_state": "NOT_SUBMITTED",
                   "administrations": [{"id": str(row.id), "quantity": str(row.dose_quantity),
                                        "unit": row.unit, "administered_at": row.administered_at.isoformat(),
                                        "outcome": row.outcome}
                                       for row in issue.administrations.order_by("administered_at", "id")]}
                  for issue in line.physical_issues.order_by("issued_at", "id")]
        lines.append({"id": str(line.id), "medication_name": line.medication_name,
                      "prescribed_quantity": str(line.prescribed_quantity), "unit": line.unit,
                      "instructions": line.instructions, "physical_issues": issues})
    return {"id": str(prescription.id), "visit_id": str(prescription.visit_id),
            "status": prescription.status, "version": prescription.version,
            "verified_by": str(prescription.verified_by) if prescription.verified_by else None,
            "verified_at": prescription.verified_at.isoformat() if prescription.verified_at else None,
            "lines": lines}


class PharmacyPrescriptionListView(APIView):
    def get(self, request):
        scope = _scope(request, "pharmacy.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            prescriptions = Prescription.objects.filter(
                organization_id=scope.organization_id, branch_id=scope.branch_id,
            ).select_related("visit").order_by("-created_at")[:100]
            items = [_prescription_json(item) for item in prescriptions]
        return Response({"items": items, "next": None})


class VisitPrescriptionCreateView(APIView):
    def post(self, request, visit_id):
        scope = _scope(request, "pharmacy.prescribe")
        try:
            prescription = create_draft_prescription(
                visit_id=visit_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                medication_name=str(request.data.get("medication_name", "")),
                quantity=request.data.get("quantity", ""), unit=str(request.data.get("unit", "")),
                instructions=str(request.data.get("instructions", "")),
            )
        except Visit.DoesNotExist as exc:
            raise NotFound("Visit not found.") from exc
        except ValueError as exc:
            raise ValidationError({"detail": [str(exc)]}) from exc
        with scoped_atomic(scope.organization_id, scope.branch_id):
            prescription = Prescription.objects.prefetch_related("lines__physical_issues__administrations").get(
                pk=prescription.pk, organization_id=scope.organization_id, branch_id=scope.branch_id,
            )
        return Response(_prescription_json(prescription), status=status.HTTP_201_CREATED)


class PrescriptionVerifyView(APIView):
    def post(self, request, prescription_id):
        scope = _scope(request, "pharmacy.verify")
        try:
            prescription = verify_prescription(
                prescription_id=prescription_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                expected_version=_version(request.data),
            )
        except Prescription.DoesNotExist as exc:
            raise NotFound("Prescription not found.") from exc
        except ValueError as exc:
            return api_error(request, code="prescription_conflict", message=str(exc), status_code=409)
        with scoped_atomic(scope.organization_id, scope.branch_id):
            prescription = Prescription.objects.prefetch_related("lines__physical_issues__administrations").get(
                pk=prescription.pk, organization_id=scope.organization_id, branch_id=scope.branch_id,
            )
        return Response(_prescription_json(prescription))


class PhysicalIssueCreateView(APIView):
    def post(self, request, line_id):
        scope = _scope(request, "pharmacy.dispense")
        try:
            issue = record_physical_issue(
                line_id=line_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                physical_issue_id=_uuid(request.data.get("physical_issue_id"), "physical_issue_id"),
                quantity=request.data.get("quantity", ""), unit=str(request.data.get("unit", "")),
            )
        except PrescriptionLine.DoesNotExist as exc:
            raise NotFound("Prescription line not found.") from exc
        except ValueError as exc:
            return api_error(request, code="physical_issue_conflict", message=str(exc), status_code=409)
        return Response({"physical_issue_id": str(issue.id), "prescription_line_id": str(issue.prescription_line_id),
                         "quantity": str(issue.quantity), "unit": issue.unit,
                         "external_posting_state": "NOT_SUBMITTED",
                         "stock_posted_to_odoo": False}, status=status.HTTP_201_CREATED)


class MedicationAdministrationCreateView(APIView):
    def post(self, request, issue_id):
        scope = _scope(request, "pharmacy.administer")
        try:
            administration = record_administration(
                issue_id=issue_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                quantity=request.data.get("quantity", ""),
                outcome=str(request.data.get("outcome", "GIVEN")),
                note=str(request.data.get("note", "")),
            )
        except PhysicalMedicationIssue.DoesNotExist as exc:
            raise NotFound("Physical issue not found.") from exc
        except ValueError as exc:
            return api_error(request, code="administration_conflict", message=str(exc), status_code=409)
        return Response({"id": str(administration.id), "physical_issue_id": str(administration.physical_issue_id),
                         "dose_quantity": str(administration.dose_quantity), "unit": administration.unit,
                         "administered_at": administration.administered_at.isoformat(),
                         "stock_movement_created": False}, status=status.HTTP_201_CREATED)


class MedicationCorrectionIntentCreateView(APIView):
    def post(self, request, prescription_id):
        scope = _scope(request, "pharmacy.correction.request")
        original_issue_id = request.data.get("original_issue_id")
        try:
            intent = record_correction_intent(
                prescription_id=prescription_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                kind=str(request.data.get("kind", "")), reason=str(request.data.get("reason", "")),
                original_issue_id=_uuid(original_issue_id, "original_issue_id") if original_issue_id else None,
                quantity=request.data.get("quantity"), unit=str(request.data.get("unit", "")),
            )
        except Prescription.DoesNotExist as exc:
            raise NotFound("Prescription not found.") from exc
        except (PhysicalMedicationIssue.DoesNotExist, ValueError) as exc:
            raise ValidationError({"detail": [str(exc)]}) from exc
        return Response({"id": str(intent.id), "kind": intent.kind, "state": intent.state,
                         "effect_applied": False, "original_issue_id": str(intent.original_issue_id) if intent.original_issue_id else None},
                        status=status.HTTP_202_ACCEPTED)


class ChargeSourceCreateView(APIView):
    def post(self, request):
        scope = _scope(request, "billing.source.record")
        try:
            source_version = int(request.data.get("source_version"))
        except (TypeError, ValueError) as exc:
            raise ValidationError({"source_version": ["A positive integer is required."]}) from exc
        if source_version < 1:
            raise ValidationError({"source_version": ["A positive integer is required."]})
        source = create_charge_source(
            organization_id=scope.organization_id, branch_id=scope.branch_id,
            actor_id=scope.actor_id,
            source_event_id=_uuid(request.data.get("source_event_id"), "source_event_id"),
            source_version=source_version, charge_type=str(request.data.get("charge_type", "")),
            quantity=request.data.get("quantity", ""), unit_price=request.data.get("unit_price", ""),
            currency=str(request.data.get("currency", "")),
        )
        return Response({"id": str(source.id), "source_event_id": str(source.source_event_id),
                         "source_version": source.source_version, "charge_type": source.charge_type,
                         "billing_state": source.billing_state, "invoice_created": False},
                        status=status.HTTP_201_CREATED)


def _appointment_json(appointment: Appointment) -> dict:
    practitioner_name = Practitioner.objects.filter(pk=appointment.practitioner_id,
        organization_id=appointment.organization_id, branch_id=appointment.branch_id).values_list("display_name", flat=True).first() if appointment.practitioner_id else None
    support_names = {str(row.id): row.display_name for row in Practitioner.objects.filter(
        organization_id=appointment.organization_id, branch_id=appointment.branch_id,
        id__in=[_uuid(value, "supporting_staff_ids") for value in (appointment.supporting_staff_ids or [])])}
    follow_up_owner_name = ServiceMembership.objects.filter(organization_id=appointment.organization_id,
        branch_id=appointment.branch_id, actor_id=appointment.follow_up_owner, active=True).exclude(
            display_name="").values_list("display_name", flat=True).first() if appointment.follow_up_owner else None
    return {"id": str(appointment.id),
            "reference_number": f"APT-{appointment.id.hex[:12].upper()}",
            "horse_id": str(appointment.horse_id),
            "lead_id": str(appointment.lead_id) if appointment.lead_id else None,
            "visit_id": str(appointment.visit_id) if appointment.visit_id else None,
            "status": appointment.status, "starts_at": appointment.starts_at.isoformat(),
            "practitioner_id": str(appointment.practitioner_id) if appointment.practitioner_id else None,
            "practitioner_name": practitioner_name,
            "resource_id": str(appointment.resource_id) if appointment.resource_id else None,
            "ends_at": appointment.ends_at.isoformat(),
            "confirmed_at": appointment.confirmed_at.isoformat() if appointment.confirmed_at else None,
            "confirmed_by": str(appointment.confirmed_by) if appointment.confirmed_by else None,
            "arrived_at": appointment.arrived_at.isoformat() if appointment.arrived_at else None,
            "arrival_recorded_by": str(appointment.arrival_recorded_by) if appointment.arrival_recorded_by else None,
            "care_setting": appointment.care_setting, "arrival_type": appointment.arrival_type,
            "service_code": appointment.service_code, "reason": appointment.reason,
            "service_codes": appointment.service_codes or [appointment.service_code],
            "urgency": appointment.urgency, "appointment_contact": appointment.appointment_contact,
            "owner_name": appointment.owner_name, "presenter_name": appointment.presenter_name,
            "referring_vet": appointment.referring_vet,
            "preparation_instructions": appointment.preparation_instructions,
            "supporting_staff_ids": appointment.supporting_staff_ids or [],
            "supporting_staff_names": [support_names[key] for key in appointment.supporting_staff_ids or [] if key in support_names],
            "notes": appointment.notes, "cancellation_reason": appointment.cancellation_reason,
            "cancellation_requester": appointment.cancellation_requester,
            "cancellation_outcome": appointment.cancellation_outcome,
            "no_show_at": appointment.no_show_at.isoformat() if appointment.no_show_at else None,
            "completion_disposition": appointment.completion_disposition,
            "completion_notes": appointment.completion_notes,
            "follow_up_due_at": appointment.follow_up_due_at.isoformat() if appointment.follow_up_due_at else None,
            "follow_up_owner": str(appointment.follow_up_owner) if appointment.follow_up_owner else None,
            "follow_up_owner_name": follow_up_owner_name,
            "assignment_pending": appointment.assignment_pending,
            "assignment_reason": appointment.assignment_reason,
            "assignment_approved_by": str(appointment.assignment_approved_by) if appointment.assignment_approved_by else None,
            "assignment_approved_at": appointment.assignment_approved_at.isoformat() if appointment.assignment_approved_at else None,
            "conflict_warnings": appointment.conflict_warnings or [],
            "sync_state": "PHASE_1_MANUAL",
            "version": appointment.version,
            "visit_created": False, "clinical_clearance_granted": False}


class AppointmentActionView(APIView):
    actions = {"confirm": ("appointment.confirm", confirm_appointment),
               "arrive": ("appointment.arrive", mark_appointment_arrived),
               "start": ("appointment.start", start_appointment)}

    def post(self, request, appointment_id):
        action = str(request.data.get("action", ""))
        if action in {"assign", "approve_assignment"}:
            permission = "appointment.assign" if action == "assign" else "appointment.assignment_approve"
            scope = _scope(request, permission)
            reason = str(request.data.get("reason", "")).strip()
            try:
                if action == "assign":
                    appointment = assign_appointment(
                        appointment_id=appointment_id, organization_id=scope.organization_id,
                        branch_id=scope.branch_id, actor_id=scope.actor_id,
                        expected_version=_version(request.data),
                        practitioner_id=_uuid(request.data["practitioner_id"], "practitioner_id") if request.data.get("practitioner_id") else None,
                        resource_id=_uuid(request.data["resource_id"], "resource_id") if request.data.get("resource_id") else None,
                        reason=reason)
                else:
                    appointment = approve_appointment_assignment(
                        appointment_id=appointment_id, organization_id=scope.organization_id,
                        branch_id=scope.branch_id, actor_id=scope.actor_id,
                        expected_version=_version(request.data), decision=str(request.data.get("decision", "")),
                        reason=reason)
            except Appointment.DoesNotExist as exc:
                raise NotFound("Appointment not found.") from exc
            except (Practitioner.DoesNotExist, ScheduleResource.DoesNotExist) as exc:
                raise NotFound("Selected practitioner or resource was not found in this branch.") from exc
            except ValueError as exc:
                return api_error(request, code="appointment_conflict", message=str(exc), status_code=409)
            return Response(_appointment_json(appointment))
        if action in {"cancel", "reschedule"}:
            from rest_framework import serializers
            from .release_api import read_window
            scope = _scope(request, "appointment." + action)
            reason = serializers.CharField(max_length=1000).run_validation(request.data.get("reason"))
            try:
                args = {"appointment_id": appointment_id, "organization_id": scope.organization_id,
                        "branch_id": scope.branch_id, "actor_id": scope.actor_id,
                        "expected_version": _version(request.data), "reason": reason}
                if action == "reschedule":
                    appointment = reschedule_appointment(**args, **read_window(request.data))
                else:
                    args["requester"] = str(request.data.get("requester", "")).strip()[:200]
                    args["outcome"] = str(request.data.get("outcome", "CANCELLED"))
                    appointment = cancel_appointment(**args)
            except (Appointment.DoesNotExist, Practitioner.DoesNotExist, ScheduleResource.DoesNotExist) as exc:
                raise NotFound("Appointment or active resource not found in this branch.") from exc
            except ValueError as exc:
                return api_error(request, code="appointment_conflict", message=str(exc), status_code=409)
            return Response(_appointment_json(appointment))
        if action == "no_show":
            scope = _scope(request, "appointment.no_show")
            try:
                appointment = mark_appointment_no_show(
                    appointment_id=appointment_id, organization_id=scope.organization_id,
                    branch_id=scope.branch_id, actor_id=scope.actor_id,
                    expected_version=_version(request.data), notes=str(request.data.get("notes", ""))[:4000],
                )
            except Appointment.DoesNotExist as exc:
                raise NotFound("Appointment not found.") from exc
            except ValueError as exc:
                return api_error(request, code="appointment_conflict", message=str(exc), status_code=409)
            return Response(_appointment_json(appointment))
        if action == "check_in":
            scope = _scope(request, "appointment.arrive")
            _scope(request, "visit.create")
            _scope(request, "visit.arrive")
            try:
                appointment = check_in_appointment(appointment_id=appointment_id,
                    organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, expected_version=_version(request.data))
            except Appointment.DoesNotExist as exc:
                raise NotFound("Appointment not found.") from exc
            except ValueError as exc:
                return api_error(request, code="appointment_conflict", message=str(exc), status_code=409)
            return Response(_appointment_json(appointment))
        if action == "complete":
            scope = _scope(request, "appointment.complete")
            disposition = str(request.data.get("disposition", ""))
            if disposition == "INPATIENT":
                _scope(request, "inpatient.manage")
                _scope(request, "inpatient.read")
            due_at = parse_datetime(str(request.data.get("follow_up_due_at", ""))) if request.data.get("follow_up_due_at") else None
            if request.data.get("follow_up_due_at") and (due_at is None or due_at.utcoffset() is None):
                raise ValidationError({"follow_up_due_at": "Use an ISO timestamp with an explicit timezone offset."})
            try:
                appointment = complete_appointment(
                    appointment_id=appointment_id, organization_id=scope.organization_id,
                    branch_id=scope.branch_id, actor_id=scope.actor_id,
                    expected_version=_version(request.data), disposition=disposition,
                    notes=str(request.data.get("notes", ""))[:4000], follow_up_due_at=due_at,
                    follow_up_owner=_uuid(request.data["follow_up_owner"], "follow_up_owner") if request.data.get("follow_up_owner") else None,
                )
            except Appointment.DoesNotExist as exc:
                raise NotFound("Appointment not found.") from exc
            except ValueError as exc:
                return api_error(request, code="appointment_conflict", message=str(exc), status_code=409)
            return Response(_appointment_json(appointment))
        if action == "follow_up_complete":
            scope = _scope(request, "appointment.complete")
            reason = str(request.data.get("reason", "")).strip()
            if not reason or len(reason) > 1000:
                raise ValidationError({"reason": "Enter a completion reason up to 1000 characters."})
            with scoped_atomic(scope.organization_id, scope.branch_id):
                appointment = Appointment.objects.select_for_update().filter(pk=appointment_id,
                    organization_id=scope.organization_id, branch_id=scope.branch_id).first()
                if appointment is None:
                    raise NotFound("Appointment not found.")
                if appointment.version != _version(request.data):
                    return api_error(request, code="version_conflict", message="Appointment changed; refresh and retry.", status_code=409)
                if appointment.status not in {Appointment.Status.COMPLETED, Appointment.Status.NO_SHOW} or not appointment.follow_up_due_at:
                    raise ValidationError({"appointment": "This appointment has no open follow-up."})
                before = appointment.follow_up_due_at.isoformat()
                appointment.follow_up_due_at = None
                appointment.follow_up_owner = None
                appointment.version += 1
                appointment.save(update_fields=["follow_up_due_at", "follow_up_owner", "version", "updated_at"])
                if appointment.lead_id:
                    LeadActivity.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                        lead_id=appointment.lead_id, actor_id=scope.actor_id, kind="follow_up_completed",
                        details={"appointment_id": str(appointment.id), "due_at": before, "reason": reason})
                AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, action="appointment.follow_up_completed", aggregate_type="appointment",
                    aggregate_id=appointment.id, aggregate_version=appointment.version, correlation_id=appointment.id,
                    details={"due_at": before, "reason": reason})
            return Response(_appointment_json(appointment))
        configured = self.actions.get(action)
        if configured is None:
            raise ValidationError({"action": ["Choose a supported appointment lifecycle action."]})
        permission, transition = configured
        scope = _scope(request, permission)
        try:
            appointment = transition(
                appointment_id=appointment_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                expected_version=_version(request.data),
            )
        except Appointment.DoesNotExist as exc:
            raise NotFound("Appointment not found.") from exc
        except ValueError as exc:
            return api_error(request, code="appointment_conflict", message=str(exc), status_code=409)
        return Response(_appointment_json(appointment))


class AppointmentRequestView(APIView):
    def get(self, request):
        from .release_api import AppointmentListView
        return AppointmentListView().get(request)

    def post(self, request):
        scope = _scope(request, "appointment.request")
        request_key = str(request.data.get("idempotency_key", "")).strip()
        if not request_key or len(request_key) > 120:
            raise ValidationError({"idempotency_key": "A retry key of up to 120 characters is required."})
        if request.data.get("lead_id"):
            linked_scope = _scope(request, "lead.read")
            if (linked_scope.organization_id, linked_scope.branch_id) != (scope.organization_id, scope.branch_id):
                raise PermissionDenied("Lead and appointment must use the same authorized branch.")
        starts_at = parse_datetime(str(request.data.get("starts_at", "")))
        ends_at = parse_datetime(str(request.data.get("ends_at", "")))
        if starts_at is None or ends_at is None:
            raise ValidationError({"starts_at": ["Timezone-aware ISO 8601 timestamps are required."],
                                   "ends_at": ["Timezone-aware ISO 8601 timestamps are required."]})
        if starts_at.utcoffset() is None or ends_at.utcoffset() is None:
            raise ValidationError({"starts_at": ["Timestamp must include a timezone offset."],
                                   "ends_at": ["Timestamp must include a timezone offset."]})
        service_codes = request.data.get("service_codes")
        if service_codes is None:
            service_codes = [str(request.data.get("service_code", "")).strip()]
        if not isinstance(service_codes, list) or not 1 <= len(service_codes) <= 8 or any(not isinstance(item, str) or not item.strip() for item in service_codes):
            raise ValidationError({"service_codes": "Choose between one and eight service codes."})
        service_codes = list(dict.fromkeys(item.strip()[:80] for item in service_codes))
        supporting_staff = request.data.get("supporting_staff_ids", [])
        if not isinstance(supporting_staff, list) or len(supporting_staff) > 10:
            raise ValidationError({"supporting_staff_ids": "Choose at most ten supporting staff members."})
        supporting_staff_ids = [_uuid(item, "supporting_staff_ids") for item in supporting_staff]
        payload = {key: request.data.get(key) for key in (
            "horse_id", "lead_id", "practitioner_id", "resource_id", "starts_at", "ends_at",
            "care_setting", "arrival_type", "service_code", "service_codes", "reason", "urgency", "appointment_contact", "notes",
            "owner_name", "presenter_name", "referring_vet", "preparation_instructions", "supporting_staff_ids")}
        payload["service_codes"] = service_codes
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
        with scoped_atomic(scope.organization_id, scope.branch_id):
            existing = Appointment.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, request_key=request_key).first()
            if existing:
                if existing.request_fingerprint != fingerprint:
                    return api_error(request, code="idempotency_conflict",
                        message="This retry key was already used with different appointment details.", status_code=409)
                return Response(_appointment_json(existing), status=status.HTTP_200_OK)
        try:
            night_surgery_override = False
            if str(request.data.get("arrival_type", "")).upper() == "EMERGENCY" and str(request.data.get("urgency", "")).upper() in {"URGENT", "EMERGENCY"}:
                membership = ServiceMembership.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, actor_id=scope.actor_id, active=True).first()
                role = (membership.role if membership else "").strip().casefold()
                if role in {"on-duty veterinarian", "on-call veterinarian"} and "appointment.emergency_night_surgery" in scope.permissions:
                    night_surgery_override = True
            appointment = request_appointment(
                organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, horse_id=_uuid(request.data.get("horse_id"), "horse_id"),
                starts_at=starts_at, ends_at=ends_at,
                practitioner_id=_uuid(request.data["practitioner_id"], "practitioner_id") if request.data.get("practitioner_id") else None,
                resource_id=_uuid(request.data["resource_id"], "resource_id") if request.data.get("resource_id") else None,
                lead_id=_uuid(request.data["lead_id"], "lead_id") if request.data.get("lead_id") else None,
                care_setting=str(request.data.get("care_setting", "CLINIC_OUTPATIENT"))[:32],
                arrival_type=str(request.data.get("arrival_type", "SCHEDULED"))[:24],
                service_code=service_codes[0], service_codes=service_codes,
                reason=str(request.data.get("reason", ""))[:4000],
                urgency=str(request.data.get("urgency", "ROUTINE"))[:24],
                appointment_contact=str(request.data.get("appointment_contact", ""))[:200],
                notes=str(request.data.get("notes", ""))[:4000],
                owner_name=str(request.data.get("owner_name", ""))[:200],
                presenter_name=str(request.data.get("presenter_name", ""))[:200],
                referring_vet=str(request.data.get("referring_vet", ""))[:200],
                preparation_instructions=str(request.data.get("preparation_instructions", ""))[:4000],
                supporting_staff_ids=supporting_staff_ids,
                allow_on_call_night_surgery=night_surgery_override,
                request_key=request_key, request_fingerprint=fingerprint,
            )
        except IntegrityError:
            with scoped_atomic(scope.organization_id, scope.branch_id):
                existing = Appointment.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, request_key=request_key).first()
                if existing and existing.request_fingerprint == fingerprint:
                    return Response(_appointment_json(existing), status=status.HTTP_200_OK)
            return api_error(request, code="idempotency_conflict",
                message="The appointment retry key collided with another request.", status_code=409)
        except (Horse.DoesNotExist, Lead.DoesNotExist, Practitioner.DoesNotExist, ScheduleResource.DoesNotExist) as exc:
            raise NotFound("Horse, lead, practitioner or resource not found in this organization and branch.") from exc
        except ValueError as exc:
            return api_error(request, code="appointment_conflict", message=str(exc), status_code=409)
        return Response(_appointment_json(appointment), status=status.HTTP_201_CREATED)


class HealthView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"status": "ok", "service": "clinical"})


class ReadyView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        try:
            connection.ensure_connection()
        except Exception:
            return api_error(request, code="database_unavailable", message="Clinical database is unavailable", status_code=503, retryable=True)
        return Response({"status": "ready", "service": "clinical"})


class HorseListCreateView(APIView):
    def get(self, request):
        scope = _scope(request, "registry.read")
        try:
            limit = min(max(int(request.query_params.get("limit", 25)), 1), 100)
        except ValueError as exc:
            raise ValidationError({"limit": ["Must be an integer between 1 and 100."]}) from exc
        query = request.query_params.get("q", "").strip()[:120]
        with scoped_atomic(scope.organization_id, scope.branch_id):
            horses = search_horses(organization_id=scope.organization_id,
                                   branch_id=scope.branch_id, query=query, limit=limit)
            items = [_horse_json(horse) for horse in horses]
        return Response({"items": items, "next": None})

    def post(self, request):
        scope = _scope(request, "registry.create")
        data = request.data
        name = str(data.get("name", "")).strip()
        if not name:
            raise ValidationError({"name": ["This field is required."]})
        identifiers = data.get("identifiers", [])
        if not isinstance(identifiers, list) or any(not isinstance(row, dict) for row in identifiers):
            raise ValidationError({"identifiers": ["Must be a list of identifier objects."]})
        for row in identifiers:
            if not str(row.get("type", "")).strip() or not str(row.get("value", "")).strip():
                raise ValidationError({"identifiers": ["Each identifier requires type and value."]})
        birth_year = data.get("birth_year")
        if birth_year is not None:
            try:
                birth_year = int(birth_year)
            except (TypeError, ValueError) as exc:
                raise ValidationError({"birth_year": ["Must be a year."]}) from exc
        with scoped_atomic(scope.organization_id, scope.branch_id):
            try:
                horse = create_horse(
                    organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, name=name,
                    breed=str(data.get("breed", "")), tamga=str(data.get("tamga", "")),
                    identifiers=identifiers, birth_year=birth_year,
                )
            except DuplicateIdentity:
                candidates = find_horse_candidates(organization_id=scope.organization_id,
                                                   branch_id=scope.branch_id, name=name,
                                                   tamga=str(data.get("tamga", "")), identifiers=identifiers)
                return Response({"error": {"code": "duplicate_candidate",
                                            "message": "Possible duplicates require staff review.",
                                            "candidates": [_horse_json(horse, reasons) for horse, reasons in candidates]}},
                                status=status.HTTP_409_CONFLICT)
        return Response(_horse_json(horse), status=status.HTTP_201_CREATED)


class ReceptionTaskListCreateView(APIView):
    def get(self, request):
        scope = _scope(request, "reception.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            tasks = ReceptionTask.objects.filter(
                organization_id=scope.organization_id, branch_id=scope.branch_id,
            )
            query = request.query_params.get("q", "").strip()[:120]
            status_filter = request.query_params.get("status", "").strip()
            source_filter = request.query_params.get("source", "").strip()
            phone_filter = request.query_params.get("phone", "").strip()[:32]
            assignee = request.query_params.get("assigned_to", "").strip()
            if query:
                from django.db.models import Q
                tasks = tasks.filter(Q(customer_name__icontains=query) | Q(phone__icontains=query) | Q(summary__icontains=query)
                    | Q(intake_details__requested_service__icontains=query))
            if status_filter:
                if status_filter not in ReceptionTask.Status.values:
                    raise ValidationError({"status": "Unknown intake status."})
                tasks = tasks.filter(status=status_filter)
            if source_filter:
                tasks = tasks.filter(source=source_filter[:32])
            if phone_filter:
                tasks = tasks.filter(phone__icontains=phone_filter)
            if assignee:
                tasks = tasks.filter(assigned_to=_uuid(assignee, "assigned_to"))
            for key, lookup in (("submitted_after", "created_at__gte"), ("submitted_before", "created_at__lte")):
                raw = request.query_params.get(key, "").strip()
                if raw:
                    parsed = parse_datetime(raw)
                    if parsed is None or parsed.utcoffset() is None:
                        raise ValidationError({key: "Use an ISO timestamp with an explicit timezone offset."})
                    tasks = tasks.filter(**{lookup: parsed})
            if request.query_params.get("overdue", "").lower() in {"1", "true", "yes"}:
                from django.db.models import OuterRef, Subquery
                from .models import LeadActivity
                latest = LeadActivity.objects.filter(lead_id=OuterRef("lead_id"), kind__in=["contact_attempt",
                    "appointment_completed", "appointment_no_show", "appointment_cancelled", "appointment_rescheduled"]).order_by("-occurred_at", "-id")
                tasks = tasks.annotate(next_follow_up=Subquery(latest.values("next_contact_at")[:1])).filter(next_follow_up__lt=timezone.now())
            tasks = tasks.order_by("-created_at")[:100]
            items = [_task_json(task) for task in tasks]
        return Response({"items": items, "next": None})

    def post(self, request):
        data = request.data
        source = str(data.get("source", "manual")).strip() or "manual"
        if source not in {"manual", "manual_operator", "call24_operator"}:
            raise ValidationError({"source": "Use manual or manual_operator for manually entered reception records."})
        operator_intake = source in {"manual_operator", "call24_operator"}
        if operator_intake:
            try:
                scope = _scope(request, "intake.operator.create")
            except PermissionDenied:
                # Existing memberships retain the legacy grant during migration.
                scope = _scope(request, "call24.intake.create")
        else:
            scope = _scope(request, "reception.create")
        intake_details = data.get("intake_details", {})
        intake_branch_id = scope.branch_id
        if not isinstance(intake_details, dict):
            raise ValidationError({"intake_details": "Provide an object of supported optional call details."})
        allowed_details = {"branch_hint", "caller_address", "province", "district", "preferred_branch_id", "preferred_at_local", "requested_service",
                           "horse_reference", "microchip", "call_occurred_at_local"}
        if set(intake_details) - allowed_details:
            raise ValidationError({"intake_details": "Unsupported call detail fields were supplied."})
        cleaned_details = {}
        limits = {"branch_hint": 120, "caller_address": 240, "province": 120, "district": 120,
                  "requested_service": 160, "horse_reference": 240, "microchip": 80,
                  "preferred_at_local": 40, "call_occurred_at_local": 40}
        for key, limit in limits.items():
            value = str(intake_details.get(key, "")).strip()
            if key == "microchip":
                value = re.sub(r"[^A-Z0-9]", "", value.upper())
            if len(value) > limit:
                raise ValidationError({f"intake_details.{key}": f"Maximum length is {limit}."})
            if value:
                cleaned_details[key] = value
        preferred_branch_id = intake_details.get("preferred_branch_id")
        if operator_intake:
            preferred_branch = _uuid(preferred_branch_id, "intake_details.preferred_branch_id")
            now = timezone.now()
            membership = ServiceMembership.objects.filter(
                organization_id=scope.organization_id, branch_id=preferred_branch,
                actor_id=scope.actor_id, active=True,
            ).filter(Q(valid_until__isnull=True) | Q(valid_until__gt=now)).first()
            permissions = set(membership.permissions or []) if membership else set()
            if membership is None or "branch.read" not in permissions or not ({"intake.operator.create", "call24.intake.create"} & permissions):
                raise PermissionDenied("Choose a branch where your account has call intake permission.")
            with scoped_atomic(scope.organization_id, preferred_branch):
                registered_branch = BranchProfile.objects.filter(
                    organization_id=scope.organization_id, branch_id=preferred_branch,
                ).first()
            if registered_branch is None:
                raise ValidationError({"intake_details.preferred_branch_id": "Choose a registered branch."})
            cleaned_details["preferred_branch_id"] = str(preferred_branch)
            intake_branch_id = preferred_branch
        for key in ("preferred_at_local", "call_occurred_at_local"):
            value = str(intake_details.get(key, "")).strip()
            if value:
                cleaned_details[key] = value
        if operator_intake and not str(data.get("phone", "")).strip():
            raise ValidationError({"phone": "A caller phone number is required for this intake."})
        normalized_phone = normalize_mongolian_phone(data.get("phone"))
        if operator_intake and not normalized_phone:
            raise ValidationError({"phone": "Enter a Mongolian number as +976 followed by exactly 8 digits."})
        idempotency_key = str(data.get("idempotency_key", "")).strip()
        if idempotency_key and len(idempotency_key) > 120:
            raise ValidationError({"idempotency_key": "Maximum length is 120 characters."})
        if operator_intake and not idempotency_key:
            raise ValidationError({"idempotency_key": "A retry key is required for safe submission."})
        fingerprint = hashlib.sha256(json.dumps([
            str(data.get("customer_name", "")).strip(), normalized_phone,
            str(data.get("summary", "")).strip(), cleaned_details,
        ], sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        with scoped_atomic(scope.organization_id, intake_branch_id):
            existing = (ReceptionTask.objects.filter(organization_id=scope.organization_id,
                branch_id=intake_branch_id, source=source, source_request_id=idempotency_key).first()
                if idempotency_key else None)
            if existing:
                if existing.source_revision != fingerprint:
                    return api_error(request, code="idempotency_conflict",
                        message="This retry key was already used with different intake details.", status_code=409)
                return Response(_task_json(existing), status=status.HTTP_200_OK)
            try:
                with transaction.atomic():
                    task = create_manual_reception_task(
                        organization_id=scope.organization_id, branch_id=intake_branch_id,
                        actor_id=scope.actor_id, customer_name=str(data.get("customer_name", "")),
                        phone=normalized_phone if operator_intake else str(data.get("phone", "")),
                        summary=str(data.get("summary", "")), source=source, intake_details=cleaned_details,
                        source_request_id=idempotency_key, source_revision=fingerprint,
                    )
            except IntegrityError:
                if not idempotency_key:
                    raise
                with scoped_atomic(scope.organization_id, intake_branch_id):
                    existing = ReceptionTask.objects.filter(organization_id=scope.organization_id,
                        branch_id=intake_branch_id, source=source, source_request_id=idempotency_key).first()
                if existing and existing.source_revision == fingerprint:
                    return Response(_task_json(existing), status=status.HTTP_200_OK)
                return api_error(request, code="idempotency_conflict",
                    message="The intake retry key collided with another submission.", status_code=409)
        return Response(_task_json(task), status=status.HTTP_201_CREATED)


class ReceptionTaskMatchesView(APIView):
    """Return possible matches for staff review; this endpoint never links or merges records."""
    def get(self, request, task_id):
        scope = _scope(request, "reception.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            task = ReceptionTask.objects.filter(pk=task_id, organization_id=scope.organization_id,
                                                branch_id=scope.branch_id).first()
            if task is None:
                raise NotFound("Reception intake not found in the active branch.")
            details = task.intake_details or {}
            matches = {"contacts": [], "horses": [], "leads": [], "appointments": [], "other_intakes": []}
            query = Contact.objects.filter(organization_id=scope.organization_id, branch_id=scope.branch_id)
            if "contact.read" in scope.permissions:
                contact_filter = Q()
                if task.phone.strip():
                    contact_filter |= Q(normalized_phone=task.phone.strip())
                if task.customer_name.strip():
                    contact_filter |= Q(display_name__iexact=task.customer_name.strip())
                if contact_filter:
                    contact_rows = list(query.filter(contact_filter).order_by("display_name", "id")[:10])
                    exact_ids = {row.id for row in contact_rows}
                    matches["contacts"] = [{"id": str(row.id), "name": row.display_name,
                        "phone": row.normalized_phone, "match_reason": "exact_name_or_phone"}
                        for row in contact_rows]
                    if len(task.customer_name.strip()) >= 3 and len(matches["contacts"]) < 10:
                        matches["contacts"].extend({"id": str(row.id), "name": row.display_name,
                            "phone": row.normalized_phone, "match_reason": "possible_name_match"}
                            for row in query.filter(display_name__icontains=task.customer_name.strip())
                                .exclude(id__in=exact_ids).order_by("display_name", "id")[:10-len(matches["contacts"])])
            horse_ref = str(details.get("horse_reference", "")).strip()
            if horse_ref and "registry.read" in scope.permissions:
                horses = Horse.objects.filter(organization_id=scope.organization_id, branch_id=scope.branch_id,
                                              merged_into__isnull=True)
                horse_matches = horses.filter(name__iexact=horse_ref)[:10]
                result = [{"id": str(row.id), "name": row.name, "tamga": row.tamga,
                           "match_reason": "exact_horse_name"} for row in horse_matches]
                if not result:
                    ids = HorseIdentifier.objects.filter(organization_id=scope.organization_id,
                        branch_id=scope.branch_id, value__iexact=horse_ref).values_list("horse_id", flat=True)[:10]
                    result = [{"id": str(row.id), "name": row.name, "tamga": row.tamga,
                               "match_reason": "exact_identifier"} for row in horses.filter(id__in=ids)]
                if not result and len(horse_ref) >= 3:
                    result = [{"id": str(row.id), "name": row.name, "tamga": row.tamga,
                        "match_reason": "possible_name_match"} for row in horses.filter(name__icontains=horse_ref).order_by("name", "id")[:10]]
                matches["horses"] = result
            microchip = re.sub(r"[^A-Z0-9]", "", str(details.get("microchip", "")).upper())
            if microchip and "registry.read" in scope.permissions:
                horses = Horse.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, merged_into__isnull=True)
                identifier_ids = []
                identifiers = HorseIdentifier.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, identifier_type__iexact="microchip")
                for horse_identifier_id, value in identifiers.values_list("horse_id", "value").iterator(chunk_size=500):
                    if re.sub(r"[^A-Z0-9]", "", str(value or "").upper()) == microchip:
                        identifier_ids.append(horse_identifier_id)
                        if len(identifier_ids) == 10:
                            break
                by_chip = [{"id": str(row.id), "name": row.name, "tamga": row.tamga,
                    "match_reason": "exact_microchip"} for row in horses.filter(id__in=identifier_ids)]
                known = {row["id"] for row in matches["horses"]}
                matches["horses"].extend(row for row in by_chip if row["id"] not in known)
            if "lead.read" in scope.permissions:
                lead_filter = Q()
                if task.phone.strip(): lead_filter |= Q(phone=task.phone.strip())
                if task.customer_name.strip(): lead_filter |= Q(contact_name__iexact=task.customer_name.strip())
                if lead_filter:
                    lead_rows = list(Lead.objects.filter(organization_id=scope.organization_id,
                        branch_id=scope.branch_id).filter(lead_filter).order_by("-updated_at")[:10])
                    exact_ids = {row.id for row in lead_rows}
                    matches["leads"] = [{"id": str(row.id), "name": row.contact_name,
                        "phone": row.phone, "status": row.status, "match_reason": "exact_name_or_phone"}
                        for row in lead_rows]
                    if len(task.customer_name.strip()) >= 3 and len(matches["leads"]) < 10:
                        matches["leads"].extend({"id": str(row.id), "name": row.contact_name,
                            "phone": row.phone, "status": row.status, "match_reason": "possible_name_match"}
                            for row in Lead.objects.filter(organization_id=scope.organization_id,
                                branch_id=scope.branch_id, contact_name__icontains=task.customer_name.strip())
                                .exclude(id__in=exact_ids).order_by("-updated_at")[:10-len(matches["leads"])])
            if "appointment.read" in scope.permissions:
                appointment_filter = Q()
                if task.phone.strip(): appointment_filter |= Q(lead__phone=task.phone.strip())
                if task.customer_name.strip(): appointment_filter |= Q(lead__contact_name__iexact=task.customer_name.strip())
                if horse_ref: appointment_filter |= Q(horse__name__iexact=horse_ref)
                if appointment_filter:
                    matches["appointments"] = [{"id": str(row.id), "name": row.horse.name,
                        "horse_id": str(row.horse_id), "status": row.status,
                        "starts_at": row.starts_at.isoformat(), "lead_id": str(row.lead_id) if row.lead_id else None,
                        "match_reason": "same_phone_contact_or_horse"}
                        for row in Appointment.objects.filter(organization_id=scope.organization_id,
                            branch_id=scope.branch_id).filter(appointment_filter).select_related("horse").order_by("-starts_at")[:10]]
            same_phone = ReceptionTask.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, phone=task.phone).exclude(pk=task.id) if task.phone.strip() else ReceptionTask.objects.none()
            matches["other_intakes"] = [{"id": str(row.id), "name": row.customer_name,
                "phone": row.phone, "created_at": row.created_at.isoformat(),
                "lead_id": str(row.lead_id) if row.lead_id else None, "match_reason": "exact_phone"}
                for row in same_phone.order_by("-created_at")[:10]]
        return Response({"id": str(task.id), "intake_id": _task_json(task)["intake_id"], "matches": matches,
                         "automatic_link_or_merge": False, "staff_confirmation_required": True})


class ReceptionTaskActionView(APIView):
    ACTION_PERMISSIONS = {"assign": "reception.assign", "link": "reception.link", "resolve": "reception.resolve", "classify": "reception.resolve", "resolve_enquiry": "reception.resolve"}

    def post(self, request, task_id):
        data = request.data
        action = str(data.get("action", ""))
        permission = self.ACTION_PERMISSIONS.get(action)
        if permission is None:
            raise ValidationError({"action": ["Action must be assign, link, resolve, or classify."]})
        scope = _scope(request, permission)
        if action == "classify":
            label = str(data.get("label", "")).strip().lower()
            allowed_labels = {"possible_repeat", "correction", "cancellation", "general_enquiry", "unrelated"}
            reason = str(data.get("reason", "")).strip()
            if label not in allowed_labels:
                raise ValidationError({"label": "Choose a supported intake review label."})
            if not reason or len(reason) > 1000:
                raise ValidationError({"reason": "Enter a review reason up to 1000 characters."})
            with scoped_atomic(scope.organization_id, scope.branch_id):
                task = ReceptionTask.objects.select_for_update().filter(pk=task_id,
                    organization_id=scope.organization_id, branch_id=scope.branch_id).first()
                if task is None:
                    raise NotFound("Reception task not found.")
                expected_version = _version(data)
                if task.version != expected_version:
                    return api_error(request, code="version_conflict", message="Intake changed; refresh and retry.", status_code=409)
                details = dict(task.intake_details or {})
                old_label = details.get("review_label", "unreviewed")
                details["review_label"] = label
                task.intake_details = details
                task.version += 1
                task.save(update_fields=["intake_details", "version", "updated_at"])
                ReceptionTaskHistory.objects.create(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, task=task, actor_id=scope.actor_id, action="classify",
                    details={"from_label": old_label, "to_label": label, "reason": reason})
                AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, action="reception.classified", aggregate_type="reception_task",
                    aggregate_id=task.id, aggregate_version=task.version, correlation_id=task.id,
                    details={"from_label": old_label, "to_label": label, "reason": reason})
            return Response(_task_json(task))
        if action == "resolve_enquiry":
            outcome = str(data.get("outcome", "")).strip().lower()
            reason = str(data.get("reason", "")).strip()
            if outcome not in {"general_enquiry", "unrelated"}:
                raise ValidationError({"outcome": "Choose general_enquiry or unrelated."})
            if not reason or len(reason) > 1000:
                raise ValidationError({"reason": "Enter a resolution reason up to 1000 characters."})
            with scoped_atomic(scope.organization_id, scope.branch_id):
                task = ReceptionTask.objects.select_for_update().filter(pk=task_id,
                    organization_id=scope.organization_id, branch_id=scope.branch_id).first()
                if task is None:
                    raise NotFound("Reception task not found.")
                if task.version != _version(data):
                    return api_error(request, code="version_conflict", message="Intake changed; refresh and retry.", status_code=409)
                if task.status == ReceptionTask.Status.RESOLVED:
                    raise ValidationError({"task": "This intake is already resolved."})
                old_status = task.status
                details = dict(task.intake_details or {})
                details.update({"review_label": outcome, "resolution_reason": reason})
                task.intake_details = details
                task.status = ReceptionTask.Status.RESOLVED
                task.resolved_at = timezone.now()
                task.version += 1
                task.save(update_fields=["intake_details", "status", "resolved_at", "version", "updated_at"])
                ReceptionTaskHistory.objects.create(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, task=task, actor_id=scope.actor_id,
                    action="resolve_enquiry", from_status=old_status, to_status=task.status,
                    details={"outcome": outcome, "reason": reason})
                AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, action="reception.enquiry_resolved", aggregate_type="reception_task",
                    aggregate_id=task.id, aggregate_version=task.version, correlation_id=task.id,
                    details={"outcome": outcome, "reason": reason, "from_status": old_status, "to_status": task.status})
            return Response(_task_json(task))
        assigned_to = _uuid(data.get("assigned_to"), "assigned_to") if action == "assign" else None
        horse_id = _uuid(data.get("horse_id"), "horse_id") if action == "link" else None
        try:
            with scoped_atomic(scope.organization_id, scope.branch_id):
                task = transition_reception_task(
                    task_id=task_id, organization_id=scope.organization_id,
                    branch_id=scope.branch_id, actor_id=scope.actor_id,
                    action=action, expected_version=_version(data), assigned_to=assigned_to,
                    horse_id=horse_id, reason=str(data.get("reason", "")),
                )
        except ReceptionTask.DoesNotExist as exc:
            raise NotFound("Reception task not found.") from exc
        except DomainConflict as exc:
            return api_error(request, code="state_conflict", message=str(exc), status_code=409)
        except ValueError as exc:
            raise ValidationError({"detail": [str(exc)]}) from exc
        return Response(_task_json(task))


class VisitListCreateView(APIView):
    def get(self, request):
        scope = _scope(request, "visit.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            visits = Visit.objects.filter(organization_id=scope.organization_id,
                                          branch_id=scope.branch_id).select_related("horse").prefetch_related(
                                              "reception_tasks", "horse__party_roles__contact",
                                          ).order_by("-created_at")[:100]
            items = []
            for visit in visits:
                item = _visit_json(visit)
                item["horse"] = _horse_json(visit.horse)
                tasks = list(visit.reception_tasks.order_by("-created_at")[:1])
                task = tasks[0] if tasks else None
                owner = visit.horse.party_roles.filter(role="owner", valid_to__isnull=True).select_related("contact").order_by("-valid_from").first()
                item["owner"] = {"display_name": owner.contact.display_name,
                                 "phone": owner.contact.normalized_phone} if owner else None
                item["reception"] = _task_json(task) if task else None
                items.append(item)
        return Response({"items": items, "next": None})

    def post(self, request):
        scope = _scope(request, "visit.create")
        horse_id = _uuid(request.data.get("horse_id"), "horse_id")
        task_id = _uuid(request.data.get("reception_task_id"), "reception_task_id") if request.data.get("reception_task_id") else None
        try:
            visit = create_visit(organization_id=scope.organization_id, branch_id=scope.branch_id,
                                 actor_id=scope.actor_id, horse_id=horse_id,
                                 reception_task_id=task_id)
        except ValueError as exc:
            raise ValidationError({"detail": [str(exc)]}) from exc
        return Response(_visit_json(visit), status=status.HTTP_201_CREATED)


class VisitArrivalView(APIView):
    def post(self, request, visit_id):
        scope = _scope(request, "visit.arrive")
        try:
            visit = record_arrival(
                visit_id=visit_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                expected_version=_version(request.data),
            )
        except Visit.DoesNotExist as exc:
            raise NotFound("Visit not found.") from exc
        except DomainConflict as exc:
            return api_error(request, code="state_conflict", message=str(exc), status_code=409)
        return Response(_visit_json(visit))


class VisitAssignmentView(APIView):
    def post(self, request, visit_id):
        scope = _scope(request, "visit.assign")
        practitioner_id = _uuid(request.data.get("practitioner_id"), "practitioner_id")
        try:
            assignment = assign_visit(
                visit_id=visit_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                practitioner_id=practitioner_id, reason=str(request.data.get("reason", "")),
            )
        except Visit.DoesNotExist as exc:
            raise NotFound("Visit not found.") from exc
        return Response({"id": str(assignment.id), "visit_id": str(assignment.visit_id),
                         "practitioner_id": str(assignment.practitioner_id),
                         "assigned_at": assignment.assigned_at.isoformat()}, status=status.HTTP_201_CREATED)


class VisitDraftNoteView(APIView):
    def post(self, request, visit_id):
        scope = _scope(request, "clinical_note.draft.write")
        value = DraftNoteCreateInput(data=request.data)
        value.is_valid(raise_exception=True)
        try:
            note = write_draft_note(
                visit_id=visit_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                body=value.validated_data["body"],
                note_type=value.validated_data["note_type"],
            )
        except Visit.DoesNotExist as exc:
            raise NotFound("Visit not found.") from exc
        except ValueError as exc:
            raise ValidationError({"body": [str(exc)]}) from exc
        revision = note.revisions.get(revision=note.version)
        return Response({"id": str(note.id), "visit_id": str(note.visit_id), "status": note.status,
                         "version": note.version, "body": revision.body}, status=status.HTTP_201_CREATED)


class ClinicalNoteRevisionView(APIView):
    def post(self, request, note_id):
        scope = _scope(request, "clinical_note.draft.write")
        value = DraftNoteRevisionInput(data=request.data)
        value.is_valid(raise_exception=True)
        try:
            note = revise_draft_note(
                note_id=note_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, actor_id=scope.actor_id,
                expected_version=value.validated_data["expected_version"],
                body=value.validated_data["body"],
            )
        except ClinicalNote.DoesNotExist as exc:
            raise NotFound("Clinical note not found.") from exc
        except DomainConflict as exc:
            return api_error(request, code="state_conflict", message=str(exc), status_code=409)
        except ValueError as exc:
            raise ValidationError({"body": [str(exc)]}) from exc
        revision = note.revisions.get(revision=note.version)
        return Response({"id": str(note.id), "status": note.status,
                         "version": note.version, "body": revision.body})


class DraftNoteCreateInput(serializers.Serializer):
    body = serializers.CharField(max_length=20000, allow_blank=False, trim_whitespace=True)
    note_type = serializers.CharField(max_length=32, required=False, default="general", allow_blank=False)


class DraftNoteRevisionInput(serializers.Serializer):
    body = serializers.CharField(max_length=20000, allow_blank=False, trim_whitespace=True)
    expected_version = serializers.IntegerField(min_value=1)
