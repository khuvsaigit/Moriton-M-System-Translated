"""Rule-neutral roster and appointment foundations for the R2 scheduling work."""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from django.db.models import Q
from django.utils import timezone

from .models import (
    Appointment,
    AuditEvent,
    Horse,
    Lead,
    LeadActivity,
    Practitioner,
    PractitionerQualification,
    PractitionerShift,
    ScheduleResource,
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


def request_appointment(*, organization_id: UUID, branch_id: UUID, actor_id: UUID,
                        horse_id: UUID, starts_at: datetime, ends_at: datetime,
                        practitioner_id: UUID | None = None,
                        resource_id: UUID | None = None,
                        lead_id: UUID | None = None) -> Appointment:
    """Create a requested slot while serializing conflicts on the selected resources.

    Confirmation and clinical booking policy are deliberately separate. A requested
    appointment blocks double booking but does not assert that screening or clearance passed.
    """
    _check_window(starts_at, ends_at)
    if practitioner_id is None and resource_id is None:
        raise ValueError("an appointment must reserve a practitioner or a resource")
    with scoped_atomic(organization_id, branch_id):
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
        conflicts = Appointment.objects.filter(
            organization_id=organization_id, branch_id=branch_id,
            status__in=[Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED, Appointment.Status.ARRIVED],
            starts_at__lt=ends_at, ends_at__gt=starts_at,
        )
        conflict_scope = Q(pk__in=[])
        if practitioner:
            conflict_scope |= Q(practitioner=practitioner)
        if resource:
            conflict_scope |= Q(resource=resource)
        if conflicts.filter(conflict_scope).exists():
            raise ValueError("appointment conflicts with an existing reservation")
        appointment = Appointment.objects.create(
            organization_id=organization_id, branch_id=branch_id, created_by=actor_id,
            horse=horse, lead=lead, practitioner=practitioner, resource=resource,
            starts_at=starts_at, ends_at=ends_at, status=Appointment.Status.REQUESTED,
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
            appointment.confirmed_at = timezone.now()
            appointment.confirmed_by = actor_id
            fields = ["status", "confirmed_at", "confirmed_by", "version", "updated_at"]
            action = "appointment.confirmed"
        elif target == Appointment.Status.ARRIVED:
            if old_status != Appointment.Status.CONFIRMED:
                raise ValueError("only a confirmed appointment can be marked arrived")
            appointment.arrived_at = timezone.now()
            appointment.arrival_recorded_by = actor_id
            fields = ["status", "arrived_at", "arrival_recorded_by", "version", "updated_at"]
            action = "appointment.arrived"
        else:
            raise ValueError("unsupported appointment transition")
        appointment.status = target
        appointment.version += 1
        appointment.save(update_fields=fields)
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
                     "clinical_clearance_granted": False, "visit_created": False},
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
        appointment.save(update_fields=["status", "version", "updated_at"])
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
        resources = Q(pk__in=[])
        if appointment.resource_id:
            resources |= Q(resource_id=appointment.resource_id)
        if appointment.practitioner_id:
            resources |= Q(practitioner_id=appointment.practitioner_id)
        conflicts = Appointment.objects.filter(
            organization_id=organization_id, branch_id=branch_id,
            status__in=[Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED, Appointment.Status.ARRIVED],
            starts_at__lt=ends_at, ends_at__gt=starts_at,
        ).exclude(pk=appointment.id).filter(resources)
        if conflicts.exists():
            raise ValueError("appointment conflicts with an existing reservation")
        if (appointment.starts_at, appointment.ends_at) == (starts_at, ends_at):
            return appointment
        before = {"starts_at": appointment.starts_at.isoformat(),
                  "ends_at": appointment.ends_at.isoformat(), "status": appointment.status}
        appointment.starts_at, appointment.ends_at = starts_at, ends_at
        appointment.status = Appointment.Status.REQUESTED
        appointment.confirmed_at = appointment.confirmed_by = None
        appointment.version += 1
        appointment.save(update_fields=["starts_at", "ends_at", "status", "confirmed_at",
                                        "confirmed_by", "version", "updated_at"])
        AuditEvent.objects.create(
            organization_id=organization_id, branch_id=branch_id, actor_id=actor_id,
            action="appointment.rescheduled", aggregate_type="appointment", aggregate_id=appointment.id,
            aggregate_version=appointment.version, correlation_id=appointment.id,
            details={"before": before, "starts_at": starts_at.isoformat(), "ends_at": ends_at.isoformat(),
                     "reason": reason.strip(), "confirmation_required": True},
        )
        return appointment
