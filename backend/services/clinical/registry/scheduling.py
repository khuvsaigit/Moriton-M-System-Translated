"""Rule-neutral roster and appointment foundations for the R2 scheduling work."""
from __future__ import annotations

from datetime import datetime, timedelta
from django.conf import settings
from zoneinfo import ZoneInfo
from uuid import UUID

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import (
    Appointment,
    AppointmentService,
    AuditEvent,
    BranchProfile,
    BranchWorkingHours,
    Horse,
    Lead,
    LeadActivity,
    Practitioner,
    PractitionerQualification,
    PractitionerShift,
    ScheduleResource,
    Visit,
)
from .security import scoped_atomic


def _check_window(starts_at: datetime, ends_at: datetime) -> None:
    if starts_at.tzinfo is None or ends_at.tzinfo is None:
        raise ValueError("appointment and roster times must include a timezone")
    if ends_at <= starts_at:
        raise ValueError("end time must be after start time")


def eligible_practitioners(*, organization_id: UUID, branch_id: UUID,
                            starts_at: datetime, ends_at: datetime,
                            required_qualifications: set[str] | None = None) -> list[Practitioner]:
    """Return active practitioners with a covering shift and required current qualifications.

    Qualification codes are data supplied by the organization. This function does not
    infer clinical eligibility or define which qualifications a particular service needs.
    """
    _check_window(starts_at, ends_at)
    required = {code.strip() for code in (required_qualifications or set()) if code.strip()}
    practitioner_ids = PractitionerShift.objects.filter(
        organization_id=organization_id, branch_id=branch_id,
        status="SCHEDULED", starts_at__lte=starts_at, ends_at__gte=ends_at,
    ).values_list("practitioner_id", flat=True)
    candidates = Practitioner.objects.filter(
        id__in=practitioner_ids, organization_id=organization_id,
        branch_id=branch_id, active=True,
    ).order_by("display_name", "id")
    eligible: list[Practitioner] = []
    for practitioner in candidates:
        codes = set(PractitionerQualification.objects.filter(
            organization_id=organization_id, branch_id=branch_id,
            practitioner=practitioner, valid_from__lte=starts_at,
        ).filter(Q(valid_until__isnull=True) | Q(valid_until__gte=ends_at))
                  .values_list("code", flat=True))
        if required.issubset(codes):
            eligible.append(practitioner)
    return eligible


def validate_booking_rules(*, organization_id: UUID, branch_id: UUID,
                           service_code: str, starts_at: datetime, ends_at: datetime,
                           practitioner_id: UUID | None, resource_id: UUID | None) -> AppointmentService:
    """Apply explicitly configured service, branch-hours, roster and qualification rules."""
    _check_window(starts_at, ends_at)
    service = AppointmentService.objects.filter(
        organization_id=organization_id, branch_id=branch_id, code=service_code, active=True,
    ).first()
    if service is None:
        raise ValueError("select an active service configured for this branch")
    expected_minutes = service.duration_minutes + service.preparation_minutes + service.recovery_minutes
    actual_minutes = int((ends_at - starts_at).total_seconds() // 60)
    if actual_minutes != expected_minutes:
        raise ValueError(f"selected service reserves {expected_minutes} minutes including configured buffers")
    branch = BranchProfile.objects.filter(organization_id=organization_id, branch_id=branch_id).first()
    zone = ZoneInfo(branch.timezone_name if branch else "Asia/Ulaanbaatar")
    local_start = starts_at.astimezone(zone)
    local_end = ends_at.astimezone(zone)
    if local_start.date() != local_end.date():
        raise ValueError("appointments cannot cross local midnight")
    day = local_start.date()
    hours = BranchWorkingHours.objects.filter(
        organization_id=organization_id, branch_id=branch_id, weekday=day.weekday(),
    ).filter(Q(effective_from__isnull=True) | Q(effective_from__lte=day)).filter(
        Q(effective_until__isnull=True) | Q(effective_until__gte=day),
    ).order_by("-effective_from", "-created_at").first()
    if hours is None:
        raise ValueError("branch working hours are not configured for this date")
    if hours.closed or not hours.opens_at or not hours.closes_at:
        raise ValueError("branch is closed on the selected date")
    if local_start.time().replace(tzinfo=None) < hours.opens_at or local_end.time().replace(tzinfo=None) > hours.closes_at:
        raise ValueError("appointment is outside configured branch working hours")
    if service.required_resource_type:
        if resource_id is None:
            raise ValueError(f"service requires a {service.required_resource_type} resource")
        resource = ScheduleResource.objects.filter(
            pk=resource_id, organization_id=organization_id, branch_id=branch_id, active=True,
        ).first()
        if resource is None or resource.resource_type != service.required_resource_type:
            raise ValueError(f"choose an active {service.required_resource_type} resource")
    if practitioner_id:
        if not PractitionerShift.objects.filter(
            organization_id=organization_id, branch_id=branch_id, practitioner_id=practitioner_id,
            status="SCHEDULED", starts_at__lte=starts_at, ends_at__gte=ends_at,
        ).exists():
            raise ValueError("selected practitioner is not rostered for the full appointment window")
        codes = set(PractitionerQualification.objects.filter(
            organization_id=organization_id, branch_id=branch_id, practitioner_id=practitioner_id,
            valid_from__lte=starts_at,
        ).filter(Q(valid_until__isnull=True) | Q(valid_until__gte=ends_at)).values_list("code", flat=True))
        missing = set(service.qualification_codes) - codes
        if missing:
            raise ValueError("selected practitioner lacks required qualifications: " + ", ".join(sorted(missing)))
    return service


def booking_conflict_warnings(*, organization_id: UUID, branch_id: UUID, horse_id: UUID,
                              starts_at: datetime, ends_at: datetime,
                              practitioner_id: UUID | None, resource_id: UUID | None,
                              exclude_id: UUID | None = None) -> list[dict]:
    """Return visible conflict warnings; Moriton's answer allows the booking to proceed."""
    rows = Appointment.objects.filter(
        organization_id=organization_id, branch_id=branch_id,
        status__in=[Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED,
                    Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS],
        starts_at__lt=ends_at, ends_at__gt=starts_at,
    )
    if exclude_id:
        rows = rows.exclude(pk=exclude_id)
    warnings = []
    for row in rows.order_by("starts_at", "id"):
        conflict_types = []
        if row.horse_id == horse_id:
            conflict_types.append("horse")
        if practitioner_id and row.practitioner_id == practitioner_id:
            conflict_types.append("practitioner")
        if resource_id and row.resource_id == resource_id:
            conflict_types.append("resource")
        if conflict_types:
            warnings.append({"appointment_id": str(row.id), "conflict_types": conflict_types,
                "status": row.status, "starts_at": row.starts_at.isoformat(), "ends_at": row.ends_at.isoformat()})
    return warnings


def assign_appointment(*, appointment_id: UUID, organization_id: UUID, branch_id: UUID,
                       actor_id: UUID, expected_version: int, practitioner_id: UUID | None,
                       resource_id: UUID | None, reason: str) -> Appointment:
    if not reason.strip():
        raise ValueError("a reason is required for assignment or reassignment")
    with scoped_atomic(organization_id, branch_id):
        appointment = Appointment.objects.select_for_update().get(
            pk=appointment_id, organization_id=organization_id, branch_id=branch_id,
        )
        if appointment.version != expected_version:
            raise ValueError("appointment version conflict")
        if appointment.status not in {Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED}:
            raise ValueError("only requested or confirmed appointments can be assigned")
        validate_booking_rules(organization_id=organization_id, branch_id=branch_id,
            service_code=appointment.service_code, starts_at=appointment.starts_at,
            ends_at=appointment.ends_at, practitioner_id=practitioner_id, resource_id=resource_id)
        if practitioner_id is None and resource_id is None:
            raise ValueError("assign a practitioner or resource")
        warnings = booking_conflict_warnings(organization_id=organization_id, branch_id=branch_id,
            horse_id=appointment.horse_id, starts_at=appointment.starts_at, ends_at=appointment.ends_at,
            practitioner_id=practitioner_id, resource_id=resource_id, exclude_id=appointment.id)
        service = AppointmentService.objects.get(organization_id=organization_id,
            branch_id=branch_id, code=appointment.service_code, active=True)
        previous = {"practitioner_id": str(appointment.practitioner_id) if appointment.practitioner_id else None,
                    "resource_id": str(appointment.resource_id) if appointment.resource_id else None,
                    "status": appointment.status}
        appointment.practitioner_id = practitioner_id
        appointment.resource_id = resource_id
        appointment.conflict_warnings = warnings
        appointment.assignment_pending = bool(practitioner_id and service.assignment_approval_required)
        appointment.assignment_reason = reason.strip()
        appointment.assignment_approved_by = None if appointment.assignment_pending else (actor_id if practitioner_id else None)
        appointment.assignment_approved_at = None if appointment.assignment_pending else (timezone.now() if practitioner_id else None)
        if appointment.status == Appointment.Status.CONFIRMED:
            appointment.status = Appointment.Status.REQUESTED
            appointment.confirmed_at = appointment.confirmed_by = None
        appointment.version += 1
        appointment.save(update_fields=["practitioner_id", "resource_id", "assignment_pending",
            "assignment_reason", "assignment_approved_by", "assignment_approved_at", "status",
            "conflict_warnings", "confirmed_at", "confirmed_by", "version", "updated_at"])
        AuditEvent.objects.create(organization_id=organization_id, branch_id=branch_id,
            actor_id=actor_id, action="appointment.assigned", aggregate_type="appointment",
            aggregate_id=appointment.id, aggregate_version=appointment.version,
            correlation_id=appointment.id, details={"before": previous,
                "practitioner_id": str(practitioner_id) if practitioner_id else None,
                "resource_id": str(resource_id) if resource_id else None,
                "reason": reason.strip(), "approval_required": appointment.assignment_pending,
                "conflict_warnings": warnings})
        return appointment


def approve_appointment_assignment(*, appointment_id: UUID, organization_id: UUID,
                                   branch_id: UUID, actor_id: UUID,
                                   expected_version: int, decision: str, reason: str) -> Appointment:
    if decision not in {"approve", "reject"} or not reason.strip():
        raise ValueError("choose approve or reject and provide a reason")
    with scoped_atomic(organization_id, branch_id):
        appointment = Appointment.objects.select_for_update().get(
            pk=appointment_id, organization_id=organization_id, branch_id=branch_id,
        )
        if appointment.version != expected_version:
            raise ValueError("appointment version conflict")
        if not appointment.assignment_pending:
            raise ValueError("appointment has no pending assignment approval")
        if decision == "approve":
            appointment.assignment_pending = False
            appointment.assignment_approved_by = actor_id
            appointment.assignment_approved_at = timezone.now()
            action = "appointment.assignment_approved"
        else:
            appointment.practitioner = None
            appointment.assignment_pending = False
            appointment.assignment_approved_by = actor_id
            appointment.assignment_approved_at = timezone.now()
            action = "appointment.assignment_rejected"
        appointment.assignment_reason = f"{appointment.assignment_reason}\nDecision: {reason.strip()}"[:1000]
        appointment.version += 1
        appointment.save(update_fields=["practitioner", "assignment_pending", "assignment_approved_by",
            "assignment_approved_at", "assignment_reason", "version", "updated_at"])
        AuditEvent.objects.create(organization_id=organization_id, branch_id=branch_id,
            actor_id=actor_id, action=action, aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"decision": decision, "reason": reason.strip()})
        return appointment


def request_appointment(*, organization_id: UUID, branch_id: UUID, actor_id: UUID,
                        horse_id: UUID, starts_at: datetime, ends_at: datetime,
                        practitioner_id: UUID | None = None,
                        resource_id: UUID | None = None,
                        lead_id: UUID | None = None, care_setting: str = "CLINIC_OUTPATIENT",
                        arrival_type: str = "SCHEDULED", service_code: str = "", reason: str = "",
                        urgency: str = "ROUTINE", appointment_contact: str = "", notes: str = "",
                        request_key: str = "", request_fingerprint: str = "") -> Appointment:
    """Create a requested slot while serializing conflicts on the selected resources.

    Confirmation and clinical booking policy are deliberately separate. A requested
    appointment blocks double booking but does not assert that screening or clearance passed.
    """
    _check_window(starts_at, ends_at)
    if practitioner_id is None and resource_id is None:
        raise ValueError("an appointment must reserve a practitioner or a resource")
    with scoped_atomic(organization_id, branch_id):
        service = validate_booking_rules(organization_id=organization_id, branch_id=branch_id,
            service_code=service_code, starts_at=starts_at, ends_at=ends_at,
            practitioner_id=practitioner_id, resource_id=resource_id)
        horse = Horse.objects.get(pk=horse_id, organization_id=organization_id, branch_id=branch_id)
        lead = None
        if lead_id:
            lead = Lead.objects.select_for_update().get(
                pk=lead_id, organization_id=organization_id, branch_id=branch_id,
            )
        resource = None
        practitioner = None
        if resource_id:
            resource = ScheduleResource.objects.select_for_update().get(
                pk=resource_id, organization_id=organization_id, branch_id=branch_id, active=True,
            )
        if practitioner_id:
            practitioner = Practitioner.objects.select_for_update().get(
                pk=practitioner_id, organization_id=organization_id, branch_id=branch_id, active=True,
            )
        warnings = booking_conflict_warnings(organization_id=organization_id, branch_id=branch_id,
            horse_id=horse.id, starts_at=starts_at, ends_at=ends_at,
            practitioner_id=practitioner.id if practitioner else None,
            resource_id=resource.id if resource else None)
        appointment = Appointment.objects.create(
            organization_id=organization_id, branch_id=branch_id, created_by=actor_id,
            horse=horse, lead=lead, practitioner=practitioner, resource=resource,
            request_key=request_key[:120], request_fingerprint=request_fingerprint[:64],
            starts_at=starts_at, ends_at=ends_at, status=Appointment.Status.REQUESTED,
            care_setting=care_setting, arrival_type=arrival_type, service_code=service_code,
            reason=reason, urgency=urgency, appointment_contact=appointment_contact, notes=notes,
            conflict_warnings=warnings,
            assignment_pending=bool(practitioner_id and service.assignment_approval_required),
            assignment_approved_by=(None if practitioner_id and service.assignment_approval_required else actor_id if practitioner_id else None),
            assignment_approved_at=(None if practitioner_id and service.assignment_approval_required else timezone.now() if practitioner_id else None),
        )
        if lead:
            lead.version += 1
            lead.save(update_fields=["version", "updated_at"])
            LeadActivity.objects.create(
                organization_id=organization_id, branch_id=branch_id, lead=lead,
                actor_id=actor_id, kind="appointment_requested",
                details={"appointment_id": str(appointment.id), "starts_at": starts_at.isoformat(),
                         "ends_at": ends_at.isoformat(), "appointment_status": appointment.status},
            )
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.requested", aggregate_type="appointment",
            aggregate_id=appointment.id, aggregate_version=appointment.version,
            correlation_id=appointment.id,
            details={"horse_id": str(horse.id), "lead_id": str(lead.id) if lead else None,
                     "practitioner_id": str(practitioner.id) if practitioner else None,
                     "resource_id": str(resource.id) if resource else None,
                     "assignment_approval_required": bool(practitioner_id and service.assignment_approval_required),
                     "conflict_warnings": warnings,
                     "starts_at": starts_at.isoformat(),
                     "ends_at": ends_at.isoformat()},
        )
        return appointment


def _transition_appointment(*, appointment_id: UUID, organization_id: UUID, branch_id: UUID,
                            actor_id: UUID, expected_version: int, target: str) -> Appointment:
    with scoped_atomic(organization_id, branch_id):
        appointment = Appointment.objects.select_for_update().get(
            pk=appointment_id, organization_id=organization_id, branch_id=branch_id,
        )
        if appointment.version != expected_version:
            raise ValueError("appointment version conflict")
        old_status = appointment.status
        if target == Appointment.Status.CONFIRMED:
            if old_status != Appointment.Status.REQUESTED:
                raise ValueError("only a requested appointment can be confirmed")
            if appointment.practitioner_id is None:
                raise ValueError("assign an eligible practitioner before confirming the appointment")
            if appointment.assignment_pending:
                raise ValueError("head doctor approval is required for this veterinarian assignment")
            validate_booking_rules(organization_id=organization_id, branch_id=branch_id,
                service_code=appointment.service_code, starts_at=appointment.starts_at,
                ends_at=appointment.ends_at, practitioner_id=appointment.practitioner_id,
                resource_id=appointment.resource_id)
            appointment.conflict_warnings = booking_conflict_warnings(
                organization_id=organization_id, branch_id=branch_id, horse_id=appointment.horse_id,
                starts_at=appointment.starts_at, ends_at=appointment.ends_at,
                practitioner_id=appointment.practitioner_id, resource_id=appointment.resource_id,
                exclude_id=appointment.id)
            appointment.confirmed_at = timezone.now()
            appointment.confirmed_by = actor_id
            fields = ["status", "confirmed_at", "confirmed_by", "conflict_warnings", "version", "updated_at"]
            action = "appointment.confirmed"
        elif target == Appointment.Status.ARRIVED:
            if old_status != Appointment.Status.CONFIRMED:
                raise ValueError("only a confirmed appointment can be marked arrived")
            appointment.arrived_at = timezone.now()
            appointment.arrival_recorded_by = actor_id
            fields = ["status", "arrived_at", "arrival_recorded_by", "version", "updated_at"]
            action = "appointment.arrived"
        elif target == Appointment.Status.IN_PROGRESS:
            if old_status != Appointment.Status.ARRIVED:
                raise ValueError("only an arrived appointment can be started")
            fields = ["status", "version", "updated_at"]
            action = "appointment.started"
        else:
            raise ValueError("unsupported appointment transition")
        appointment.status = target
        appointment.version += 1
        appointment.save(update_fields=fields)
        if target == Appointment.Status.IN_PROGRESS and appointment.visit_id:
            visit = Visit.objects.select_for_update().filter(pk=appointment.visit_id,
                organization_id=organization_id, branch_id=branch_id).first()
            if visit and visit.status == Visit.Status.ARRIVED:
                visit.status = Visit.Status.IN_PROGRESS
                visit.version += 1
                visit.save(update_fields=["status", "version", "updated_at"])
                AuditEvent.objects.create(organization_id=organization_id, branch_id=branch_id,
                    actor_id=actor_id, action="visit.started", aggregate_type="visit", aggregate_id=visit.id,
                    aggregate_version=visit.version, correlation_id=appointment.id,
                    details={"appointment_id": str(appointment.id)})
        if appointment.lead_id:
            lead = Lead.objects.select_for_update().filter(
                pk=appointment.lead_id, organization_id=organization_id, branch_id=branch_id,
            ).first()
            target_lead_status = (Lead.Status.APPOINTMENT_BOOKED if target == Appointment.Status.CONFIRMED
                                  else Lead.Status.ARRIVED)
            terminal_or_exception = {Lead.Status.CLOSED, Lead.Status.CANCELLED, Lead.Status.NO_SHOW,
                                     Lead.Status.NOT_PROCEEDING, Lead.Status.REFERRED}
            if lead and lead.status not in terminal_or_exception and lead.status != target_lead_status:
                previous_lead_status = lead.status
                lead.status = target_lead_status
                lead.version += 1
                lead.save(update_fields=["status", "version", "updated_at"])
                LeadActivity.objects.create(
                    organization_id=organization_id, branch_id=branch_id, lead=lead,
                    actor_id=actor_id, kind="appointment_status_changed",
                    from_status=previous_lead_status, to_status=target_lead_status,
                    details={"appointment_id": str(appointment.id), "appointment_status": target},
                )
                AuditEvent.objects.create(
                    organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
                    action="lead.appointment_status_changed", aggregate_type="lead", aggregate_id=lead.id,
                    aggregate_version=lead.version, correlation_id=appointment.id,
                    details={"appointment_id": str(appointment.id), "from_status": previous_lead_status,
                             "to_status": target_lead_status},
                )
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action=action, aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"previous_status": old_status, "expected_version": expected_version,
                     "clinical_clearance_granted": False, "visit_created": False,
                     "conflict_warnings": appointment.conflict_warnings or []},
        )
        return appointment


def confirm_appointment(*, appointment_id: UUID, organization_id: UUID, branch_id: UUID,
                        actor_id: UUID, expected_version: int) -> Appointment:
    """Confirm staff booking; this does not record arrival or clinical clearance."""
    return _transition_appointment(
        appointment_id=appointment_id, organization_id=organization_id, branch_id=branch_id,
        actor_id=actor_id, expected_version=expected_version, target=Appointment.Status.CONFIRMED,
    )


def mark_appointment_arrived(*, appointment_id: UUID, organization_id: UUID, branch_id: UUID,
                             actor_id: UUID, expected_version: int) -> Appointment:
    """Record physical arrival independently from visit creation and screening."""
    return _transition_appointment(
        appointment_id=appointment_id, organization_id=organization_id, branch_id=branch_id,
        actor_id=actor_id, expected_version=expected_version, target=Appointment.Status.ARRIVED,
    )


def check_in_appointment(*, appointment_id: UUID, organization_id: UUID, branch_id: UUID,
                         actor_id: UUID, expected_version: int):
    """Check in a confirmed booking, create its visit, and place it in the waiting workflow."""
    from .workflows import create_visit, record_arrival
    with scoped_atomic(organization_id, branch_id):
        appointment = Appointment.objects.select_for_update().get(
            pk=appointment_id, organization_id=organization_id, branch_id=branch_id,
        )
        if appointment.version != expected_version:
            raise ValueError("appointment version conflict")
        if appointment.status != Appointment.Status.CONFIRMED:
            raise ValueError("only a confirmed appointment can be checked in")
        if appointment.visit_id:
            raise ValueError("appointment already has a linked visit")
        visit = create_visit(organization_id=organization_id, branch_id=branch_id,
            actor_id=actor_id, horse_id=appointment.horse_id)
        visit = record_arrival(visit_id=visit.id, organization_id=organization_id,
            branch_id=branch_id, actor_id=actor_id, expected_version=visit.version)
        appointment.visit = visit
        appointment.status = Appointment.Status.ARRIVED
        appointment.arrived_at = visit.arrived_at
        appointment.arrival_recorded_by = actor_id
        appointment.version += 1
        appointment.save(update_fields=["visit", "status", "arrived_at", "arrival_recorded_by", "version", "updated_at"])
        _update_appointment_lead(appointment=appointment, organization_id=organization_id,
            branch_id=branch_id, actor_id=actor_id, status=Lead.Status.ARRIVED,
            kind="appointment_checked_in", details={"visit_id": str(visit.id), "slip_number": visit.slip_number})
        AuditEvent.objects.create(organization_id=organization_id, branch_id=branch_id,
            actor_id=actor_id, action="appointment.checked_in", aggregate_type="appointment",
            aggregate_id=appointment.id, aggregate_version=appointment.version,
            correlation_id=appointment.id, details={"visit_id": str(visit.id), "slip_number": visit.slip_number})
        return appointment


def start_appointment(*, appointment_id: UUID, organization_id: UUID, branch_id: UUID,
                      actor_id: UUID, expected_version: int) -> Appointment:
    return _transition_appointment(
        appointment_id=appointment_id, organization_id=organization_id, branch_id=branch_id,
        actor_id=actor_id, expected_version=expected_version, target=Appointment.Status.IN_PROGRESS,
    )


def _update_appointment_lead(*, appointment: Appointment, organization_id: UUID,
                             branch_id: UUID, actor_id: UUID, status: str,
                             kind: str, details: dict, closure_reason: str = "") -> None:
    if not appointment.lead_id:
        return
    lead = Lead.objects.select_for_update().filter(
        pk=appointment.lead_id, organization_id=organization_id, branch_id=branch_id,
    ).first()
    if not lead or lead.status in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING}:
        return
    previous = lead.status
    lead.status = status
    if status == Lead.Status.CLOSED:
        lead.closure_reason = closure_reason[:240]
    lead.version += 1
    fields = ["status", "version", "updated_at"]
    if status == Lead.Status.CLOSED:
        fields.append("closure_reason")
    lead.save(update_fields=fields)
    LeadActivity.objects.create(
        organization_id=organization_id, branch_id=branch_id, lead=lead,
        actor_id=actor_id, kind=kind, from_status=previous, to_status=status,
        next_action=("Contact caller" if details.get("follow_up_due_at") else ""),
        next_contact_at=parse_datetime(details["follow_up_due_at"]) if details.get("follow_up_due_at") else None,
        details={"appointment_id": str(appointment.id), **details},
    )
    AuditEvent.objects.create(
        organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
        action=f"lead.{kind}", aggregate_type="lead", aggregate_id=lead.id,
        aggregate_version=lead.version, correlation_id=appointment.id,
        details={"from_status": previous, "to_status": status,
                 "appointment_id": str(appointment.id), **details},
    )


def mark_appointment_no_show(*, appointment_id: UUID, organization_id: UUID,
                             branch_id: UUID, actor_id: UUID,
                             expected_version: int, notes: str = "") -> Appointment:
    grace_minutes = max(0, int(getattr(settings, "APPOINTMENT_NO_SHOW_GRACE_MINUTES", 15)))
    with scoped_atomic(organization_id, branch_id):
        appointment = Appointment.objects.select_for_update().get(
            pk=appointment_id, organization_id=organization_id, branch_id=branch_id,
        )
        if appointment.version != expected_version:
            raise ValueError("appointment version conflict")
        if appointment.status != Appointment.Status.CONFIRMED:
            raise ValueError("only a confirmed appointment can be marked no-show")
        if timezone.now() < appointment.starts_at + timedelta(minutes=grace_minutes):
            raise ValueError(f"wait at least {grace_minutes} minutes after the appointment start before recording a no-show")
        appointment.status = Appointment.Status.NO_SHOW
        appointment.no_show_at = timezone.now()
        appointment.no_show_by = actor_id
        appointment.completion_notes = notes.strip()
        appointment.version += 1
        appointment.save(update_fields=["status", "no_show_at", "no_show_by", "completion_notes", "version", "updated_at"])
        _update_appointment_lead(
            appointment=appointment, organization_id=organization_id, branch_id=branch_id,
            actor_id=actor_id, status=Lead.Status.FOLLOW_UP_REQUIRED, kind="appointment_no_show",
            details={"notes": notes.strip(), "follow_up_required": True},
        )
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.no_show", aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"expected_version": expected_version, "grace_minutes": grace_minutes,
                     "notes": notes.strip()},
        )
        return appointment


def complete_appointment(*, appointment_id: UUID, organization_id: UUID,
                         branch_id: UUID, actor_id: UUID, expected_version: int,
                         disposition: str, notes: str = "",
                         follow_up_due_at: datetime | None = None,
                         follow_up_owner: UUID | None = None) -> Appointment:
    target_by_disposition = {
        "NO_FOLLOW_UP": Lead.Status.CLOSED,
        "CONTACT_REQUIRED": Lead.Status.FOLLOW_UP_REQUIRED,
        "APPOINTMENT_REQUIRED": Lead.Status.FOLLOW_UP_REQUIRED,
        "INPATIENT": Lead.Status.INPATIENT,
        "REFERRED": Lead.Status.REFERRED,
    }
    if disposition not in target_by_disposition:
        raise ValueError("choose a supported visit disposition")
    if disposition in {"CONTACT_REQUIRED", "APPOINTMENT_REQUIRED"} and follow_up_due_at is None:
        raise ValueError("a due date is required when follow-up is needed")
    if follow_up_due_at and follow_up_due_at.tzinfo is None:
        raise ValueError("follow-up due date must include a timezone")
    with scoped_atomic(organization_id, branch_id):
        appointment = Appointment.objects.select_for_update().get(
            pk=appointment_id, organization_id=organization_id, branch_id=branch_id,
        )
        if appointment.version != expected_version:
            raise ValueError("appointment version conflict")
        if appointment.status not in {Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS}:
            raise ValueError("only an arrived or in-progress appointment can be completed")
        appointment.status = Appointment.Status.COMPLETED
        appointment.completion_disposition = disposition
        appointment.completion_notes = notes.strip()
        appointment.follow_up_due_at = follow_up_due_at
        appointment.follow_up_owner = follow_up_owner or (actor_id if follow_up_due_at else None)
        appointment.version += 1
        appointment.save(update_fields=["status", "completion_disposition", "completion_notes",
            "follow_up_due_at", "follow_up_owner", "version", "updated_at"])
        if appointment.visit_id:
            visit = Visit.objects.select_for_update().filter(pk=appointment.visit_id,
                organization_id=organization_id, branch_id=branch_id).first()
            if visit and visit.status in {Visit.Status.ARRIVED, Visit.Status.IN_PROGRESS}:
                visit.status = Visit.Status.CLOSED
                visit.version += 1
                visit.save(update_fields=["status", "version", "updated_at"])
                AuditEvent.objects.create(organization_id=organization_id, branch_id=branch_id,
                    actor_id=actor_id, action="visit.closed", aggregate_type="visit", aggregate_id=visit.id,
                    aggregate_version=visit.version, correlation_id=appointment.id,
                    details={"appointment_id": str(appointment.id), "disposition": disposition})
        lead_status = target_by_disposition[disposition]
        _update_appointment_lead(
            appointment=appointment, organization_id=organization_id, branch_id=branch_id,
            actor_id=actor_id, status=lead_status, kind="appointment_completed",
            closure_reason=("Visit completed; no follow-up required" if disposition == "NO_FOLLOW_UP" else ""),
            details={"disposition": disposition, "notes": notes.strip(),
                     "follow_up_due_at": follow_up_due_at.isoformat() if follow_up_due_at else None,
                     "follow_up_owner": str(appointment.follow_up_owner) if appointment.follow_up_owner else None},
        )
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.completed", aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"expected_version": expected_version, "disposition": disposition,
                     "notes": notes.strip(), "follow_up_due_at": follow_up_due_at.isoformat() if follow_up_due_at else None,
                     "follow_up_owner": str(appointment.follow_up_owner) if appointment.follow_up_owner else None},
        )
        return appointment


def cancel_appointment(*, appointment_id: UUID, organization_id: UUID, branch_id: UUID,
                       actor_id: UUID, expected_version: int, reason: str = "") -> Appointment:
    with scoped_atomic(organization_id, branch_id):
        appointment = Appointment.objects.select_for_update().get(
            pk=appointment_id, organization_id=organization_id, branch_id=branch_id,
        )
        if appointment.version != expected_version:
            raise ValueError("appointment version conflict")
        if appointment.status not in {Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED}:
            raise ValueError("only requested or confirmed appointments can be cancelled")
        old_status = appointment.status
        appointment.status = Appointment.Status.CANCELLED
        appointment.version += 1
        appointment.cancellation_reason = reason.strip()
        appointment.cancelled_at = timezone.now()
        appointment.cancelled_by = actor_id
        appointment.save(update_fields=["status", "cancellation_reason", "cancelled_at",
                                        "cancelled_by", "version", "updated_at"])
        if appointment.lead_id:
            lead = Lead.objects.select_for_update().filter(
                pk=appointment.lead_id, organization_id=organization_id, branch_id=branch_id,
            ).first()
            if lead and lead.status not in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING}:
                previous = lead.status
                lead.status = Lead.Status.FOLLOW_UP_REQUIRED
                lead.version += 1
                lead.save(update_fields=["status", "version", "updated_at"])
                LeadActivity.objects.create(
                    organization_id=organization_id, branch_id=branch_id, lead=lead,
                    actor_id=actor_id, kind="appointment_cancelled",
                    from_status=previous, to_status=lead.status,
                    details={"appointment_id": str(appointment.id), "reason": reason.strip()},
                )
                AuditEvent.objects.create(
                    organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
                    action="lead.appointment_cancelled", aggregate_type="lead", aggregate_id=lead.id,
                    aggregate_version=lead.version, correlation_id=appointment.id,
                    details={"from_status": previous, "to_status": lead.status,
                             "appointment_id": str(appointment.id), "reason": reason.strip()},
                )
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.cancelled", aggregate_type="appointment",
            aggregate_id=appointment.id, aggregate_version=appointment.version,
            correlation_id=appointment.id,
            details={"previous_status": old_status, "expected_version": expected_version,
                     "reason": reason},
        )
        return appointment


def reschedule_appointment(*, appointment_id: UUID, organization_id: UUID, branch_id: UUID,
                           actor_id: UUID, expected_version: int, starts_at: datetime,
                           ends_at: datetime, reason: str) -> Appointment:
    """Local policy-neutral prototype. A changed booking requires fresh confirmation.

    The HTTP adapter keeps this disabled outside the opted-in local environment
    until the client's booking rules have been approved.
    """
    _check_window(starts_at, ends_at)
    if not reason.strip():
        raise ValueError("a rescheduling reason is required")
    with scoped_atomic(organization_id, branch_id):
        appointment = Appointment.objects.select_for_update().get(
            pk=appointment_id, organization_id=organization_id, branch_id=branch_id,
        )
        if appointment.version != expected_version:
            raise ValueError("appointment version conflict")
        if appointment.status not in {Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED}:
            raise ValueError("only requested or confirmed appointments can be rescheduled")
        validate_booking_rules(organization_id=organization_id, branch_id=branch_id,
            service_code=appointment.service_code, starts_at=starts_at, ends_at=ends_at,
            practitioner_id=appointment.practitioner_id, resource_id=appointment.resource_id)
        # Match the resource -> practitioner lock order used by request_appointment.
        if appointment.resource_id:
            ScheduleResource.objects.select_for_update().get(
                pk=appointment.resource_id, organization_id=organization_id,
                branch_id=branch_id, active=True,
            )
        if appointment.practitioner_id:
            Practitioner.objects.select_for_update().get(
                pk=appointment.practitioner_id, organization_id=organization_id,
                branch_id=branch_id, active=True,
            )
        warnings = booking_conflict_warnings(organization_id=organization_id, branch_id=branch_id,
            horse_id=appointment.horse_id, starts_at=starts_at, ends_at=ends_at,
            practitioner_id=appointment.practitioner_id, resource_id=appointment.resource_id,
            exclude_id=appointment.id)
        if (appointment.starts_at, appointment.ends_at) == (starts_at, ends_at):
            return appointment
        before = {"starts_at": appointment.starts_at.isoformat(),
                  "ends_at": appointment.ends_at.isoformat(), "status": appointment.status}
        appointment.starts_at, appointment.ends_at = starts_at, ends_at
        appointment.conflict_warnings = warnings
        appointment.status = Appointment.Status.REQUESTED
        appointment.confirmed_at = appointment.confirmed_by = None
        appointment.version += 1
        appointment.save(update_fields=["starts_at", "ends_at", "status", "confirmed_at",
                                        "confirmed_by", "conflict_warnings", "version", "updated_at"])
        _update_appointment_lead(
            appointment=appointment, organization_id=organization_id, branch_id=branch_id,
            actor_id=actor_id, status=Lead.Status.APPOINTMENT_REQUIRED,
            kind="appointment_rescheduled",
            details={"previous_starts_at": before["starts_at"], "previous_ends_at": before["ends_at"],
                     "starts_at": starts_at.isoformat(), "ends_at": ends_at.isoformat(), "reason": reason.strip()},
        )
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.rescheduled", aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"before": before, "starts_at": starts_at.isoformat(), "ends_at": ends_at.isoformat(),
                     "reason": reason.strip(), "confirmation_required": True,
                     "conflict_warnings": warnings},
        )
        return appointment
