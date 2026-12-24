"""Rule-neutral roster and appointment foundations for the R2 scheduling work."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone as datetime_timezone
from django.conf import settings
from zoneinfo import ZoneInfo
from uuid import UUID, uuid4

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
    InpatientEpisode,
    OutboxEvent,
    Practitioner,
    PractitionerQualification,
    PractitionerShift,
    ScheduleResource,
    Visit,
)
from .security import scoped_atomic


def _queue_appointment_intent(*, organization_id: UUID, branch_id: UUID, appointment: Appointment,
                              message_type: str, destination: str, details: dict) -> None:
    event_id = uuid4()
    OutboxEvent.objects.create(id=event_id, organization_id=organization_id, branch_id=branch_id,
        message_type=message_type, aggregate_id=appointment.id, aggregate_version=appointment.version,
        correlation_id=appointment.id,
        payload={"schema_version": 1, "message_id": str(event_id), "message_type": message_type,
            "producer": "clinical", "destination": destination,
            "organization_id": str(organization_id), "branch_id": str(branch_id),
            "aggregate_id": str(appointment.id), "aggregate_version": appointment.version,
            "correlation_id": str(appointment.id), "occurred_at": timezone.now().isoformat(),
            "payload": {"appointment_id": str(appointment.id), "reference_number": f"APT-{appointment.id.hex[:12].upper()}",
                "delivery_status": "awaiting_transport_configuration", **details}})


def _queue_appointment_integrations(*, organization_id: UUID, branch_id: UUID,
                                    appointment: Appointment, event: str) -> None:
    _queue_appointment_intent(organization_id=organization_id, branch_id=branch_id,
        appointment=appointment, message_type="clinical.appointment.notification_intent.v1",
        destination="clinical-notifications", details={"event": event, "status": appointment.status,
            "starts_at": appointment.starts_at.isoformat(), "ends_at": appointment.ends_at.isoformat(),
            "recipient_resolution": "manual_or_configured_contact_required"})
    if appointment.urgency == "EMERGENCY" or appointment.arrival_type == "EMERGENCY":
        on_call_ids = list(PractitionerShift.objects.filter(organization_id=organization_id,
            branch_id=branch_id, status="SCHEDULED", kind="ON_CALL",
            starts_at__lte=appointment.starts_at, ends_at__gte=appointment.ends_at)
            .values_list("practitioner_id", flat=True).distinct())
        _queue_appointment_intent(organization_id=organization_id, branch_id=branch_id,
            appointment=appointment, message_type="clinical.emergency.on_call_alert_intent.v1",
            destination="clinical-on-call-alerts", details={"event": event,
                "urgency": appointment.urgency, "arrival_type": appointment.arrival_type,
                "recipient_ids": [str(item) for item in on_call_ids],
                "recipient_resolution": "configured_on_call_roster_required" if not on_call_ids else "on_call_staff_ids_available"})
    # External customer/calendar integrations are intentionally disabled in Phase 1.


def _check_window(starts_at: datetime, ends_at: datetime) -> None:
    if starts_at.tzinfo is None or ends_at.tzinfo is None:
        raise ValueError("appointment and roster times must include a timezone")
    if ends_at <= starts_at:
        raise ValueError("end time must be after start time")


def _lock_appointment_resources(appointment: Appointment, organization_id: UUID, branch_id: UUID) -> None:
    """Serialize appointment actions against concurrent bookings of the same staff/resources."""
    if appointment.resource_id:
        ScheduleResource.objects.select_for_update().get(pk=appointment.resource_id,
            organization_id=organization_id, branch_id=branch_id, active=True)
    staff_ids = {str(value) for value in (appointment.supporting_staff_ids or [])}
    if appointment.practitioner_id:
        staff_ids.add(str(appointment.practitioner_id))
    if staff_ids:
        locked = list(Practitioner.objects.select_for_update().filter(
            organization_id=organization_id, branch_id=branch_id, active=True,
            id__in=[UUID(value) for value in staff_ids]).order_by("id"))
        if len(locked) != len(staff_ids):
            raise ValueError("the assigned veterinarian or supporting staff is no longer active in this branch")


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
        status="SCHEDULED", kind="CLINIC", starts_at__lte=starts_at, ends_at__gte=ends_at,
    ).values_list("practitioner_id", flat=True)
    candidates = Practitioner.objects.filter(
        id__in=practitioner_ids, organization_id=organization_id,
        branch_id=branch_id, active=True,
    ).order_by("display_name", "id")
    unavailable_ids = set(PractitionerShift.objects.filter(
        organization_id=organization_id, branch_id=branch_id,
        status="SCHEDULED", kind__in=["BREAK", "LEAVE"],
        starts_at__lt=ends_at, ends_at__gt=starts_at,
    ).values_list("practitioner_id", flat=True))
    eligible: list[Practitioner] = []
    for practitioner in candidates:
        if practitioner.id in unavailable_ids:
            continue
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
                           practitioner_id: UUID | None, resource_id: UUID | None,
                           service_codes: list[str] | None = None,
                           supporting_staff_ids: list[UUID] | None = None,
                           allow_on_call_night_surgery: bool = False) -> AppointmentService:
    """Apply explicitly configured service, branch-hours, roster and qualification rules."""
    _check_window(starts_at, ends_at)
    codes = list(dict.fromkeys([code.strip() for code in (service_codes or [service_code]) if code.strip()]))
    if not codes or len(codes) > 8:
        raise ValueError("select between one and eight active services")
    services = list(AppointmentService.objects.filter(organization_id=organization_id,
        branch_id=branch_id, code__in=codes, active=True))
    services_by_code = {row.code: row for row in services}
    if set(services_by_code) != set(codes):
        raise ValueError("select only active services configured for this branch")
    service = services_by_code[codes[0]]
    expected_minutes = sum(row.duration_minutes + row.preparation_minutes + row.recovery_minutes for row in services)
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
    surgery_service = any("SURGERY" in row.code.upper() or "SURGERY" in row.display_name.upper() for row in services)
    if hours.closed:
        if not (allow_on_call_night_surgery and surgery_service):
            raise ValueError("branch is closed on the selected date")
        outside_hours = True
    elif not hours.opens_at or not hours.closes_at:
        raise ValueError("branch working hours are incomplete for this date")
    else:
        outside_hours = local_start.time().replace(tzinfo=None) < hours.opens_at or local_end.time().replace(tzinfo=None) > hours.closes_at
    if outside_hours and not (allow_on_call_night_surgery and surgery_service):
        raise ValueError("appointment is outside configured branch working hours")
    resource_types = {row.required_resource_type for row in services if row.required_resource_type}
    if len(resource_types) > 1:
        raise ValueError("selected services require different resource types and cannot share one appointment")
    required_resource_type = next(iter(resource_types), "")
    if required_resource_type:
        if resource_id is None:
            raise ValueError(f"service requires a {required_resource_type} resource")
        resource = ScheduleResource.objects.filter(
            pk=resource_id, organization_id=organization_id, branch_id=branch_id, active=True,
        ).first()
        if resource is None or resource.resource_type != required_resource_type:
            raise ValueError(f"choose an active {required_resource_type} resource")
    if practitioner_id:
        if PractitionerShift.objects.filter(organization_id=organization_id, branch_id=branch_id,
            practitioner_id=practitioner_id, status="SCHEDULED", kind__in=["BREAK", "LEAVE"],
            starts_at__lt=ends_at, ends_at__gt=starts_at).exists():
            raise ValueError("selected practitioner has leave or a break during this appointment window")
        clinic_shift = PractitionerShift.objects.filter(
            organization_id=organization_id, branch_id=branch_id, practitioner_id=practitioner_id,
            status="SCHEDULED", kind="CLINIC", starts_at__lte=starts_at, ends_at__gte=ends_at,
        ).exists()
        on_call_shift = PractitionerShift.objects.filter(
            organization_id=organization_id, branch_id=branch_id, practitioner_id=practitioner_id,
            status="SCHEDULED", kind="ON_CALL", starts_at__lte=starts_at, ends_at__gte=ends_at,
        ).exists()
        if not clinic_shift and not (allow_on_call_night_surgery and surgery_service and on_call_shift):
            raise ValueError("selected practitioner is not rostered for the full appointment window")
        codes = set(PractitionerQualification.objects.filter(
            organization_id=organization_id, branch_id=branch_id, practitioner_id=practitioner_id,
            valid_from__lte=starts_at,
        ).filter(Q(valid_until__isnull=True) | Q(valid_until__gte=ends_at)).values_list("code", flat=True))
        required_qualifications = {code for row in services for code in row.qualification_codes}
        missing = required_qualifications - codes
        if missing:
            raise ValueError("selected practitioner lacks required qualifications: " + ", ".join(sorted(missing)))
    for staff_id in supporting_staff_ids or []:
        if staff_id == practitioner_id:
            raise ValueError("the primary veterinarian cannot also be listed as supporting staff")
        if PractitionerShift.objects.filter(organization_id=organization_id, branch_id=branch_id,
            practitioner_id=staff_id, status="SCHEDULED", kind__in=["BREAK", "LEAVE"],
            starts_at__lt=ends_at, ends_at__gt=starts_at).exists():
            raise ValueError("supporting staff has leave or a break during this appointment window")
        if not PractitionerShift.objects.filter(organization_id=organization_id, branch_id=branch_id,
            practitioner_id=staff_id, status="SCHEDULED", kind="CLINIC",
            starts_at__lte=starts_at, ends_at__gte=ends_at).exists():
            raise ValueError("supporting staff must have a covering clinic shift")
    return service


def booking_conflict_warnings(*, organization_id: UUID, branch_id: UUID, horse_id: UUID,
                              starts_at: datetime, ends_at: datetime,
                              practitioner_id: UUID | None, resource_id: UUID | None,
                              exclude_id: UUID | None = None,
                              supporting_staff_ids: list[UUID] | None = None,
                              owner_name: str = "", care_setting: str = "CLINIC_OUTPATIENT") -> list[dict]:
    """Return hard overlaps plus advisory owner, field-travel and workload warnings."""
    travel_minutes = max(0, int(getattr(settings, "APPOINTMENT_FIELD_TRAVEL_BUFFER_MINUTES", 60)))
    travel_window = timedelta(minutes=travel_minutes)
    field_booking = care_setting.upper() == "FIELD_VISIT"
    rows = Appointment.objects.filter(
        organization_id=organization_id, branch_id=branch_id,
        status__in=[Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED,
                    Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS],
        starts_at__lt=ends_at + travel_window, ends_at__gt=starts_at - travel_window,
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
        current_support = {str(item) for item in (supporting_staff_ids or [])}
        prior_support = {str(item) for item in (row.supporting_staff_ids or [])}
        if (practitioner_id and str(practitioner_id) in prior_support) or (
            current_support and (str(row.practitioner_id) in current_support or current_support.intersection(prior_support))
        ):
            conflict_types.append("supporting_staff")
        exact_overlap = row.starts_at < ends_at and row.ends_at > starts_at
        if owner_name and row.owner_name and owner_name.strip().casefold() == row.owner_name.strip().casefold() and exact_overlap:
            conflict_types.append("owner_overlap")
        if practitioner_id and row.practitioner_id == practitioner_id and (field_booking or row.care_setting == "FIELD_VISIT"):
            gap = (starts_at - row.ends_at) if row.ends_at <= starts_at else (row.starts_at - ends_at) if ends_at <= row.starts_at else timedelta(0)
            if gap < travel_window:
                conflict_types.append("field_travel")
        if conflict_types:
            warnings.append({"appointment_id": str(row.id), "conflict_types": conflict_types,
                "status": row.status, "starts_at": row.starts_at.isoformat(), "ends_at": row.ends_at.isoformat()})
    if practitioner_id:
        zone = ZoneInfo(BranchProfile.objects.filter(organization_id=organization_id,
            branch_id=branch_id).values_list("timezone_name", flat=True).first() or "Asia/Ulaanbaatar")
        day = starts_at.astimezone(zone).date()
        day_start = datetime.combine(day, datetime.min.time(), tzinfo=zone).astimezone(datetime_timezone.utc)
        day_end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=zone).astimezone(datetime_timezone.utc)
        daily = Appointment.objects.filter(organization_id=organization_id, branch_id=branch_id,
            practitioner_id=practitioner_id, status__in=[Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED,
                Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS],
            starts_at__lt=day_end, ends_at__gt=day_start).exclude(pk=exclude_id) if exclude_id else Appointment.objects.filter(
                organization_id=organization_id, branch_id=branch_id, practitioner_id=practitioner_id,
                status__in=[Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED, Appointment.Status.ARRIVED,
                    Appointment.Status.IN_PROGRESS], starts_at__lt=day_end, ends_at__gt=day_start)
        booked_minutes = sum(max(0, int((row.ends_at - row.starts_at).total_seconds() // 60)) for row in daily)
        requested_minutes = max(0, int((ends_at - starts_at).total_seconds() // 60))
        workload_limit = max(60, int(getattr(settings, "APPOINTMENT_DAILY_WORKLOAD_LIMIT_MINUTES", 480)))
        if booked_minutes + requested_minutes > workload_limit:
            warnings.append({"appointment_id": None, "conflict_types": ["workload"],
                "details": {"booked_minutes": booked_minutes, "requested_minutes": requested_minutes,
                    "soft_limit_minutes": workload_limit}})
    return warnings


def _assert_no_hard_booking_conflicts(warnings: list[dict]) -> None:
    """Hard conflicts confirmed by the Phase 1 client audit: horse, vet, resource."""
    if not warnings:
        return
    hard = {"horse", "practitioner", "resource", "supporting_staff"}
    names = sorted({kind for item in warnings for kind in item.get("conflict_types", []) if kind in hard})
    labels = {"horse": "horse", "practitioner": "veterinarian", "resource": "room/equipment",
              "supporting_staff": "supporting staff"}
    raise ValueError("booking overlaps an existing active appointment for the " +
                     ", ".join(labels.get(name, name) for name in names))


def _reconcile_appointment_lead(*, lead: Lead, organization_id: UUID, branch_id: UUID,
                                actor_id: UUID, cause: Appointment, reason: str = "") -> None:
    """Derive lead appointment status from every linked appointment, not one event."""
    active = list(lead.appointments.filter(status__in=[Appointment.Status.REQUESTED,
        Appointment.Status.CONFIRMED, Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS]))
    if any(row.status in {Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS} for row in active):
        target = Lead.Status.ARRIVED
    elif any(row.status == Appointment.Status.CONFIRMED for row in active):
        target = Lead.Status.APPOINTMENT_BOOKED
    elif active:
        target = Lead.Status.APPOINTMENT_REQUIRED
    else:
        target = Lead.Status.FOLLOW_UP_REQUIRED
    if lead.status in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING} or lead.status == target:
        return
    previous = lead.status
    lead.status = target
    lead.version += 1
    lead.save(update_fields=["status", "version", "updated_at"])
    LeadActivity.objects.create(organization_id=organization_id, branch_id=branch_id,
        lead=lead, actor_id=actor_id, kind="appointment_status_reconciled",
        from_status=previous, to_status=target,
        details={"appointment_id": str(cause.id), "reason": reason[:1000]})
    AuditEvent.objects.create(organization_id=organization_id, branch_id=branch_id,
        actor_id=actor_id, action="lead.appointment_status_reconciled", aggregate_type="lead",
        aggregate_id=lead.id, aggregate_version=lead.version, correlation_id=cause.id,
        details={"from_status": previous, "to_status": target,
                 "appointment_id": str(cause.id), "reason": reason[:1000]})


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
        Horse.objects.select_for_update().get(pk=appointment.horse_id,
            organization_id=organization_id, branch_id=branch_id)
        if resource_id:
            ScheduleResource.objects.select_for_update().get(pk=resource_id,
                organization_id=organization_id, branch_id=branch_id, active=True)
        lock_ids = {item for item in [practitioner_id, *[UUID(value) for value in appointment.supporting_staff_ids]] if item}
        locked_people = list(Practitioner.objects.select_for_update().filter(
            organization_id=organization_id, branch_id=branch_id, active=True, id__in=lock_ids).order_by("id"))
        if len(locked_people) != len(lock_ids):
            raise ValueError("the assigned veterinarian or supporting staff is not active in this branch")
        validate_booking_rules(organization_id=organization_id, branch_id=branch_id,
            service_code=appointment.service_code, starts_at=appointment.starts_at,
            ends_at=appointment.ends_at, practitioner_id=practitioner_id, resource_id=resource_id,
            service_codes=appointment.service_codes or [appointment.service_code],
            supporting_staff_ids=[UUID(value) for value in appointment.supporting_staff_ids],
            allow_on_call_night_surgery=appointment.arrival_type == "EMERGENCY" and appointment.urgency in {"URGENT", "EMERGENCY"})
        if practitioner_id is None and resource_id is None:
            raise ValueError("assign a practitioner or resource")
        warnings = booking_conflict_warnings(organization_id=organization_id, branch_id=branch_id,
            horse_id=appointment.horse_id, starts_at=appointment.starts_at, ends_at=appointment.ends_at,
            practitioner_id=practitioner_id, resource_id=resource_id, exclude_id=appointment.id,
            supporting_staff_ids=[UUID(value) for value in appointment.supporting_staff_ids],
            owner_name=appointment.owner_name, care_setting=appointment.care_setting)
        _assert_no_hard_booking_conflicts(warnings)
        service = AppointmentService.objects.filter(organization_id=organization_id,
            branch_id=branch_id, code__in=appointment.service_codes or [appointment.service_code], active=True)
        previous = {"practitioner_id": str(appointment.practitioner_id) if appointment.practitioner_id else None,
                    "resource_id": str(appointment.resource_id) if appointment.resource_id else None,
                    "status": appointment.status}
        appointment.practitioner_id = practitioner_id
        appointment.resource_id = resource_id
        appointment.conflict_warnings = warnings
        appointment.assignment_pending = bool(practitioner_id and service.filter(assignment_approval_required=True).exists())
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
        _queue_appointment_integrations(organization_id=organization_id, branch_id=branch_id,
            appointment=appointment, event="assigned")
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
                        request_key: str = "", request_fingerprint: str = "",
                        service_codes: list[str] | None = None, owner_name: str = "",
                        presenter_name: str = "", referring_vet: str = "",
                        preparation_instructions: str = "", supporting_staff_ids: list[UUID] | None = None,
                        allow_on_call_night_surgery: bool = False) -> Appointment:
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
            practitioner_id=practitioner_id, resource_id=resource_id, service_codes=service_codes,
            supporting_staff_ids=supporting_staff_ids,
            allow_on_call_night_surgery=allow_on_call_night_surgery)
        support_ids = list(dict.fromkeys(supporting_staff_ids or []))
        if len(support_ids) > 10:
            raise ValueError("choose up to ten supporting staff members")
        horse = Horse.objects.select_for_update().get(pk=horse_id,
            organization_id=organization_id, branch_id=branch_id)
        lead = None
        if lead_id:
            lead = Lead.objects.select_for_update().get(
                pk=lead_id, organization_id=organization_id, branch_id=branch_id,
            )
        else:
            # Phase 1 bookings are staff-entered. If reception starts from the
            # appointment page, create the separate lead record in the same
            # transaction so the appointment is never left unlinked.
            requested_type = Lead.RequestType.ROUTINE_APPOINTMENT
            if arrival_type.upper() == "EMERGENCY" or urgency.upper() == "EMERGENCY":
                requested_type = Lead.RequestType.EMERGENCY
            elif care_setting.upper() == "FIELD_VISIT":
                requested_type = Lead.RequestType.FIELD_VISIT
            elif care_setting.upper() == "EXPECTED_INPATIENT_ADMISSION":
                requested_type = Lead.RequestType.INPATIENT
            elif any("SURGERY" in code.upper() for code in (service_codes or [service_code])):
                requested_type = Lead.RequestType.SURGERY_SPECIALIST
            service_names = list(AppointmentService.objects.filter(
                organization_id=organization_id, branch_id=branch_id, code__in=service_codes or [service_code],
            ).values_list("display_name", flat=True))
            lead = Lead.objects.create(
                organization_id=organization_id, branch_id=branch_id, created_by=actor_id,
                assigned_to=actor_id, source="manual_appointment", request_type=requested_type,
                status=Lead.Status.APPOINTMENT_REQUIRED,
                contact_name=(appointment_contact or owner_name or presenter_name or "Appointment enquiry")[:200],
                requested_service=", ".join(service_names)[:160],
                summary=(reason or notes or "Appointment entered by reception")[:4000],
                requested_at=timezone.now(), horse=Horse.objects.get(pk=horse_id,
                    organization_id=organization_id, branch_id=branch_id),
            )
            AuditEvent.objects.create(organization_id=organization_id, branch_id=branch_id,
                actor_id=actor_id, action="lead.created_from_appointment", aggregate_type="lead",
                aggregate_id=lead.id, aggregate_version=lead.version, correlation_id=lead.id,
                details={"appointment_request_key": request_key, "source": "manual_appointment"})
        resource = None
        practitioner = None
        if resource_id:
            resource = ScheduleResource.objects.select_for_update().get(
                pk=resource_id, organization_id=organization_id, branch_id=branch_id, active=True,
            )
        if practitioner_id:
            practitioner = Practitioner.objects.get(
                pk=practitioner_id, organization_id=organization_id, branch_id=branch_id, active=True,
            )
        lock_ids = set(support_ids)
        if practitioner:
            lock_ids.add(practitioner.id)
        locked_people = list(Practitioner.objects.select_for_update().filter(
            organization_id=organization_id, branch_id=branch_id, active=True, id__in=lock_ids).order_by("id"))
        if len(locked_people) != len(lock_ids):
            raise ValueError("supporting staff must be active practitioners in this branch")
        if practitioner:
            practitioner = next(row for row in locked_people if row.id == practitioner.id)
        warnings = booking_conflict_warnings(organization_id=organization_id, branch_id=branch_id,
            horse_id=horse.id, starts_at=starts_at, ends_at=ends_at,
            practitioner_id=practitioner.id if practitioner else None,
            resource_id=resource.id if resource else None, supporting_staff_ids=support_ids,
            owner_name=owner_name, care_setting=care_setting)
        _assert_no_hard_booking_conflicts(warnings)
        appointment = Appointment.objects.create(
            organization_id=organization_id, branch_id=branch_id, created_by=actor_id,
            horse=horse, lead=lead, practitioner=practitioner, resource=resource,
            request_key=request_key[:120], request_fingerprint=request_fingerprint[:64],
            starts_at=starts_at, ends_at=ends_at, status=Appointment.Status.REQUESTED,
            care_setting=care_setting, arrival_type=arrival_type, service_code=service_code,
            service_codes=service_codes or [service_code], owner_name=owner_name[:200],
            presenter_name=presenter_name[:200], referring_vet=referring_vet[:200],
            preparation_instructions=preparation_instructions[:4000],
            supporting_staff_ids=[str(item) for item in support_ids],
            reason=reason, urgency=urgency, appointment_contact=appointment_contact, notes=notes,
            conflict_warnings=warnings,
            assignment_pending=bool(practitioner_id and AppointmentService.objects.filter(
                organization_id=organization_id, branch_id=branch_id,
                code__in=service_codes or [service_code], assignment_approval_required=True).exists()),
            assignment_approved_by=(None if practitioner_id and AppointmentService.objects.filter(
                organization_id=organization_id, branch_id=branch_id,
                code__in=service_codes or [service_code], assignment_approval_required=True).exists() else actor_id if practitioner_id else None),
            assignment_approved_at=(None if practitioner_id and AppointmentService.objects.filter(
                organization_id=organization_id, branch_id=branch_id,
                code__in=service_codes or [service_code], assignment_approval_required=True).exists() else timezone.now() if practitioner_id else None),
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
        _queue_appointment_integrations(organization_id=organization_id, branch_id=branch_id,
            appointment=appointment, event="requested")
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
            _lock_appointment_resources(appointment, organization_id, branch_id)
            validate_booking_rules(organization_id=organization_id, branch_id=branch_id,
                service_code=appointment.service_code, starts_at=appointment.starts_at,
                ends_at=appointment.ends_at, practitioner_id=appointment.practitioner_id,
                resource_id=appointment.resource_id, service_codes=appointment.service_codes or [appointment.service_code],
                supporting_staff_ids=[UUID(value) for value in appointment.supporting_staff_ids],
                allow_on_call_night_surgery=appointment.arrival_type == "EMERGENCY" and appointment.urgency in {"URGENT", "EMERGENCY"})
            appointment.conflict_warnings = booking_conflict_warnings(
                organization_id=organization_id, branch_id=branch_id, horse_id=appointment.horse_id,
                starts_at=appointment.starts_at, ends_at=appointment.ends_at,
                practitioner_id=appointment.practitioner_id, resource_id=appointment.resource_id,
                exclude_id=appointment.id, supporting_staff_ids=[UUID(value) for value in appointment.supporting_staff_ids],
                owner_name=appointment.owner_name, care_setting=appointment.care_setting)
            _assert_no_hard_booking_conflicts(appointment.conflict_warnings)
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
            if lead:
                _reconcile_appointment_lead(lead=lead, organization_id=organization_id,
                    branch_id=branch_id, actor_id=actor_id, cause=appointment)
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action=action, aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"previous_status": old_status, "expected_version": expected_version,
                     "clinical_clearance_granted": False, "visit_created": False,
                     "conflict_warnings": appointment.conflict_warnings or []},
        )
        if target == Appointment.Status.CONFIRMED:
            _queue_appointment_integrations(organization_id=organization_id, branch_id=branch_id,
                appointment=appointment, event="confirmed")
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
    if status in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING}:
        lead.closure_reason = closure_reason[:240]
    lead.version += 1
    fields = ["status", "version", "updated_at"]
    if status in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING}:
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
        follow_up_hours = max(1, int(getattr(settings, "APPOINTMENT_NO_SHOW_FOLLOW_UP_HOURS", 24)))
        appointment.follow_up_due_at = appointment.no_show_at + timedelta(hours=follow_up_hours)
        appointment.follow_up_owner = actor_id
        appointment.version += 1
        appointment.save(update_fields=["status", "no_show_at", "no_show_by", "completion_notes",
            "follow_up_due_at", "follow_up_owner", "version", "updated_at"])
        _update_appointment_lead(
            appointment=appointment, organization_id=organization_id, branch_id=branch_id,
            actor_id=actor_id, status=Lead.Status.FOLLOW_UP_REQUIRED, kind="appointment_no_show",
            details={"notes": notes.strip(), "follow_up_required": True,
                "follow_up_due_at": appointment.follow_up_due_at.isoformat(),
                "follow_up_owner": str(actor_id), "default_follow_up_hours": follow_up_hours},
        )
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.no_show", aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"expected_version": expected_version, "grace_minutes": grace_minutes,
                     "notes": notes.strip()},
        )
        _queue_appointment_integrations(organization_id=organization_id, branch_id=branch_id,
            appointment=appointment, event="no_show")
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
        inpatient_episode_id = None
        if disposition == "INPATIENT":
            # Completing a visit with an inpatient outcome must create or reuse the
            # horse's active stay so it immediately appears in the inpatient queue.
            horse = Horse.objects.select_for_update().get(
                pk=appointment.horse_id, organization_id=organization_id, branch_id=branch_id,
            )
            episode = InpatientEpisode.objects.select_for_update().filter(
                organization_id=organization_id, branch_id=branch_id,
                horse=horse, status=InpatientEpisode.Status.ACTIVE,
            ).first()
            if episode is None:
                episode = InpatientEpisode.objects.create(
                    organization_id=organization_id, branch_id=branch_id,
                    created_by=actor_id, horse=horse, visit=appointment.visit,
                    admitted_at=timezone.now(),
                    primary_practitioner_id=appointment.practitioner_id,
                    location="",
                )
                inpatient_action = "inpatient.episode.admitted_from_appointment"
            else:
                inpatient_action = "inpatient.episode.linked_from_appointment"
            inpatient_episode_id = str(episode.id)
            AuditEvent.objects.create(
                organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
                action=inpatient_action, aggregate_type="inpatient_episode", aggregate_id=episode.id,
                aggregate_version=episode.version, correlation_id=appointment.id,
                details={"appointment_id": str(appointment.id), "visit_id": str(appointment.visit_id) if appointment.visit_id else None,
                         "horse_id": str(appointment.horse_id), "reused_active_episode": inpatient_action.endswith("linked_from_appointment")},
            )
        _update_appointment_lead(
            appointment=appointment, organization_id=organization_id, branch_id=branch_id,
            actor_id=actor_id, status=lead_status, kind="appointment_completed",
            closure_reason=("Visit completed; no follow-up required" if disposition == "NO_FOLLOW_UP" else ""),
            details={"disposition": disposition, "notes": notes.strip(),
                     "follow_up_due_at": follow_up_due_at.isoformat() if follow_up_due_at else None,
                     "follow_up_owner": str(appointment.follow_up_owner) if appointment.follow_up_owner else None,
                     "inpatient_episode_id": inpatient_episode_id},
        )
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.completed", aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"expected_version": expected_version, "disposition": disposition,
                     "notes": notes.strip(), "follow_up_due_at": follow_up_due_at.isoformat() if follow_up_due_at else None,
                     "follow_up_owner": str(appointment.follow_up_owner) if appointment.follow_up_owner else None,
                     "inpatient_episode_id": inpatient_episode_id},
        )
        _queue_appointment_integrations(organization_id=organization_id, branch_id=branch_id,
            appointment=appointment, event="completed")
        return appointment


def cancel_appointment(*, appointment_id: UUID, organization_id: UUID, branch_id: UUID,
                       actor_id: UUID, expected_version: int, reason: str = "",
                       requester: str = "", outcome: str = "CANCELLED") -> Appointment:
    if not requester.strip() or len(requester.strip()) > 200:
        raise ValueError("record the customer or staff member who requested cancellation")
    if outcome not in {"CANCELLED", "CLOSED_NOT_PROCEEDING"}:
        raise ValueError("choose cancellation or closed-not-proceeding as the outcome")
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
        appointment.cancellation_requester = requester.strip()[:200]
        appointment.cancellation_outcome = outcome
        appointment.cancelled_at = timezone.now()
        appointment.cancelled_by = actor_id
        appointment.save(update_fields=["status", "cancellation_reason", "cancellation_requester",
                                        "cancellation_outcome", "cancelled_at",
                                        "cancelled_by", "version", "updated_at"])
        if appointment.lead_id and outcome == "CLOSED_NOT_PROCEEDING":
            _update_appointment_lead(appointment=appointment, organization_id=organization_id,
                branch_id=branch_id, actor_id=actor_id, status=Lead.Status.NOT_PROCEEDING,
                kind="appointment_cancelled", closure_reason=reason.strip(),
                details={"reason": reason.strip(), "requester": requester.strip(), "outcome": outcome})
        elif appointment.lead_id:
            lead = Lead.objects.select_for_update().filter(
                pk=appointment.lead_id, organization_id=organization_id, branch_id=branch_id,
            ).first()
            if lead:
                _reconcile_appointment_lead(lead=lead, organization_id=organization_id,
                    branch_id=branch_id, actor_id=actor_id, cause=appointment, reason=reason.strip())
                LeadActivity.objects.create(organization_id=organization_id, branch_id=branch_id,
                    lead=lead, actor_id=actor_id, kind="appointment_cancelled",
                    details={"appointment_id": str(appointment.id), "reason": reason.strip()})
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.cancelled", aggregate_type="appointment",
            aggregate_id=appointment.id, aggregate_version=appointment.version,
            correlation_id=appointment.id,
            details={"previous_status": old_status, "expected_version": expected_version,
                     "reason": reason, "requester": requester.strip(), "outcome": outcome},
        )
        _queue_appointment_integrations(organization_id=organization_id, branch_id=branch_id,
            appointment=appointment, event="cancelled")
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
        Horse.objects.select_for_update().get(pk=appointment.horse_id,
            organization_id=organization_id, branch_id=branch_id)
        _lock_appointment_resources(appointment, organization_id, branch_id)
        validate_booking_rules(organization_id=organization_id, branch_id=branch_id,
            service_code=appointment.service_code, starts_at=starts_at, ends_at=ends_at,
            practitioner_id=appointment.practitioner_id, resource_id=appointment.resource_id,
            service_codes=appointment.service_codes or [appointment.service_code],
            supporting_staff_ids=[UUID(value) for value in appointment.supporting_staff_ids],
            allow_on_call_night_surgery=appointment.arrival_type == "EMERGENCY" and appointment.urgency in {"URGENT", "EMERGENCY"})
        warnings = booking_conflict_warnings(organization_id=organization_id, branch_id=branch_id,
            horse_id=appointment.horse_id, starts_at=starts_at, ends_at=ends_at,
            practitioner_id=appointment.practitioner_id, resource_id=appointment.resource_id,
            exclude_id=appointment.id, supporting_staff_ids=[UUID(value) for value in appointment.supporting_staff_ids],
            owner_name=appointment.owner_name, care_setting=appointment.care_setting)
        _assert_no_hard_booking_conflicts(warnings)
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
        if appointment.lead_id:
            lead = Lead.objects.select_for_update().filter(pk=appointment.lead_id,
                organization_id=organization_id, branch_id=branch_id).first()
            if lead:
                _reconcile_appointment_lead(lead=lead, organization_id=organization_id,
                    branch_id=branch_id, actor_id=actor_id, cause=appointment, reason=reason.strip())
                LeadActivity.objects.create(organization_id=organization_id, branch_id=branch_id,
                    lead=lead, actor_id=actor_id, kind="appointment_rescheduled",
                    details={"appointment_id": str(appointment.id),
                        "previous_starts_at": before["starts_at"], "previous_ends_at": before["ends_at"],
                        "starts_at": starts_at.isoformat(), "ends_at": ends_at.isoformat(),
                        "reason": reason.strip(), "confirmation_required": True})
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.rescheduled", aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"before": before, "starts_at": starts_at.isoformat(), "ends_at": ends_at.isoformat(),
                     "reason": reason.strip(), "confirmation_required": True,
                     "conflict_warnings": warnings},
        )
        _queue_appointment_integrations(organization_id=organization_id, branch_id=branch_id,
            appointment=appointment, event="rescheduled")
        return appointment
