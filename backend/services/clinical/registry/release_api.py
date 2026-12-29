"""Scoped R1-R3 wiring that does not assume client-specific business policies."""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.conf import settings
from django.db import IntegrityError
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .api import _appointment_json, _horse_json, _scope, _task_json, _uuid, _version, normalize_mongolian_phone
from .errors import api_error
from .models import (
    Appointment, AppointmentService, BranchWorkingHours, AuditEvent, BranchProfile, Contact, Horse, HorsePartyRole,
    Lead, LeadActivity, Practitioner, PractitionerQualification, PractitionerShift,
    ReceptionTask, ScheduleResource, ServiceMembership,
)
from .security import scoped_atomic
from .workflows import (
    DuplicateIdentity, create_contact, create_horse, create_manual_reception_task,
    set_horse_party_role, transition_reception_task,
)


def require_local_prototype():
    """Client-dependent writes remain unavailable in staging/production."""
    if not (settings.DEBUG and settings.MORITON_LOCAL_AUTH_ENABLED):
        raise PermissionDenied("This prototype requires an opted-in local environment; client policy is pending.")


def _authorized_branch_choices(scope):
    """List named branch profiles visible under this actor's branch-scoped RLS context."""
    now = timezone.now()
    with scoped_atomic(scope.organization_id, scope.branch_id):
        memberships = list(ServiceMembership.objects.filter(
            organization_id=scope.organization_id, actor_id=scope.actor_id, active=True,
        ).filter(Q(valid_until__isnull=True) | Q(valid_until__gt=now)).order_by("branch_id"))
    choices = []
    seen = set()
    for membership in memberships:
        if membership.branch_id in seen or "branch.read" not in (membership.permissions or []):
            continue
        seen.add(membership.branch_id)
        with scoped_atomic(scope.organization_id, membership.branch_id):
            branch = BranchProfile.objects.filter(
                organization_id=scope.organization_id, branch_id=membership.branch_id,
            ).first()
        if branch:
            choices.append({"id": str(branch.branch_id), "name": branch.display_name, "code": branch.code})
    return choices


class BranchChoiceListView(APIView):
    def get(self, request):
        scope = _scope(request, "branch.read")
        return Response({"items": _authorized_branch_choices(scope)})


class WindowInput(serializers.Serializer):
    # Require an offset rather than interpreting an unspecified source timezone.
    starts_at = serializers.CharField(max_length=80)
    ends_at = serializers.CharField(max_length=80)

    def validate(self, data):
        from django.utils.dateparse import parse_datetime
        from datetime import timedelta
        for key in ("starts_at", "ends_at"):
            try:
                value = parse_datetime(data[key])
            except (ValueError, OverflowError):
                value = None
            if value is None or value.utcoffset() is None:
                raise serializers.ValidationError({key: "Use an ISO timestamp with an explicit timezone offset."})
            data[key] = value
        if data["ends_at"] <= data["starts_at"]:
            raise serializers.ValidationError("End must be later than start.")
        if data["ends_at"] - data["starts_at"] > timedelta(days=31):
            raise serializers.ValidationError("Read windows are limited to 31 days; narrow the range.")
        return data


def read_window(data):
    value = WindowInput(data=data)
    value.is_valid(raise_exception=True)
    return value.validated_data


class CurrentSessionView(APIView):
    def get(self, request):
        scope = request.moriton_scope
        return Response({"actor_id": str(scope.actor_id), "organization_id": str(scope.organization_id),
                         "branch_id": str(scope.branch_id), "permissions": sorted(scope.permissions),
                         "policy_version": scope.policy_version,
                         "expires_at": scope.expires_at.isoformat() if scope.expires_at else None,
                         "local_prototype": settings.DEBUG and settings.MORITON_LOCAL_AUTH_ENABLED})

    def delete(self, request):
        request.session.flush()
        return Response(status=204)


class BranchInput(serializers.Serializer):
    display_name = serializers.CharField(max_length=160)
    code = serializers.CharField(max_length=32)
    timezone_name = serializers.CharField(max_length=80, default="Asia/Ulaanbaatar")

    def validate_timezone_name(self, value):
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise serializers.ValidationError("Use a valid IANA timezone name.") from exc
        return value


def branch_json(row):
    return {"id": str(row.id), "branch_id": str(row.branch_id), "display_name": row.display_name,
            "code": row.code, "timezone_name": row.timezone_name, "version": row.version}


class CurrentBranchView(APIView):
    """Only current-branch metadata; does not create memberships or switch scope."""
    def get(self, request):
        scope = _scope(request, "branch.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            row = BranchProfile.objects.filter(organization_id=scope.organization_id,
                                               branch_id=scope.branch_id).first()
            return Response({"branch_id": str(scope.branch_id), "profile": branch_json(row) if row else None})

    def post(self, request):
        scope = _scope(request, "branch.manage")
        require_local_prototype()
        value = BranchInput(data=request.data)
        value.is_valid(raise_exception=True)
        try:
            with scoped_atomic(scope.organization_id, scope.branch_id):
                row = BranchProfile.objects.create(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, created_by=scope.actor_id, **value.validated_data)
                AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, action="branch.profile.created", aggregate_type="branch_profile",
                    aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id,
                    details=value.validated_data)
        except IntegrityError:
            return api_error(request, code="branch_profile_conflict", message="Profile already exists.", status_code=409)
        return Response(branch_json(row), status=201)

    def patch(self, request):
        scope = _scope(request, "branch.manage")
        require_local_prototype()
        value = BranchInput(data=request.data)
        value.is_valid(raise_exception=True)
        with scoped_atomic(scope.organization_id, scope.branch_id):
            row = BranchProfile.objects.select_for_update().filter(organization_id=scope.organization_id,
                                                                   branch_id=scope.branch_id).first()
            if row is None:
                raise NotFound("Branch profile not found.")
            if row.version != _version(request.data):
                return api_error(request, code="branch_profile_conflict", message="Profile version conflict.", status_code=409)
            before = branch_json(row)
            row.display_name, row.code = value.validated_data["display_name"], value.validated_data["code"]
            row.timezone_name = value.validated_data["timezone_name"]
            row.version += 1
            row.save(update_fields=["display_name", "code", "timezone_name", "version", "updated_at"])
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="branch.profile.updated", aggregate_type="branch_profile",
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id,
                details={"before": before, "after": branch_json(row)})
            return Response(branch_json(row))


class ContactInput(serializers.Serializer):
    display_name = serializers.CharField(max_length=200)
    phone = serializers.CharField(max_length=32, allow_blank=True, default="")
    email = serializers.EmailField(allow_blank=True, default="")


class IntakePartyInput(serializers.Serializer):
    role = serializers.ChoiceField(choices=["owner", "representative", "payer", "trainer"])
    contact_id = serializers.UUIDField(required=False)
    display_name = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    phone = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    email = serializers.EmailField(required=False, allow_blank=True, default="")

    def validate(self, data):
        if not data.get("contact_id") and not data.get("display_name", "").strip():
            raise serializers.ValidationError("A new party needs a name or an existing contact ID.")
        return data


class RegistrationIntakeInput(serializers.Serializer):
    horse = serializers.DictField(required=False)
    horse_id = serializers.UUIDField(required=False)
    parties = IntakePartyInput(many=True, allow_empty=False)
    summary = serializers.CharField(allow_blank=False)
    phone = serializers.CharField(max_length=32, allow_blank=True, required=False, default="")

    def validate(self, data):
        if bool(data.get("horse")) == bool(data.get("horse_id")):
            raise serializers.ValidationError("Provide exactly one of a new horse or an explicitly selected existing horse.")
        if data.get("horse") and not str(data["horse"].get("name", "")).strip():
            raise serializers.ValidationError({"horse": {"name": "A horse name is required."}})
        if not any(row["role"] == "owner" for row in data["parties"]):
            raise serializers.ValidationError({"parties": "An owner role is required."})
        if len({row["role"] for row in data["parties"]}) != len(data["parties"]):
            raise serializers.ValidationError({"parties": "Each party role can be submitted once."})
        return data


class RegistrationIntakeCreateView(APIView):
    """Create registration records and a reception task without starting a visit."""
    required_permissions = (
        "contact.read", "party.create",
        "reception.create", "reception.link",
    )

    def post(self, request):
        scope = _scope(request, self.required_permissions[0])
        for permission in self.required_permissions[1:]:
            _scope(request, permission)
        require_local_prototype()
        value = RegistrationIntakeInput(data=request.data)
        value.is_valid(raise_exception=True)
        data = value.validated_data
        if data.get("horse_id"):
            _scope(request, "registry.read")
        else:
            _scope(request, "registry.create")
        if any(not row.get("contact_id") for row in data["parties"]):
            _scope(request, "contact.create")
        horse_data = data.get("horse") or {}
        identifiers = horse_data.get("identifiers", [])
        if not isinstance(identifiers, list) or any(not isinstance(row, dict) for row in identifiers):
            raise ValidationError({"horse": {"identifiers": "Expected a list of identifier objects."}})
        if any(not str(row.get("type", "")).strip() or not str(row.get("value", "")).strip()
               for row in identifiers):
            raise ValidationError({"horse": {"identifiers": "Each identifier needs a type and value."}})
        try:
            with scoped_atomic(scope.organization_id, scope.branch_id):
                if data.get("horse_id"):
                    horse = Horse.objects.filter(
                        pk=data["horse_id"], organization_id=scope.organization_id,
                        branch_id=scope.branch_id, merged_into__isnull=True,
                    ).first()
                    if horse is None:
                        raise NotFound("Selected horse was not found in the active branch.")
                else:
                    try:
                        horse = create_horse(
                            organization_id=scope.organization_id, branch_id=scope.branch_id,
                            actor_id=scope.actor_id, name=str(horse_data["name"]).strip(),
                            breed=str(horse_data.get("breed", "")), tamga=str(horse_data.get("tamga", "")),
                            identifiers=identifiers,
                        )
                    except DuplicateIdentity as exc:
                        candidates = [_horse_json(row) for row in exc.candidates]
                        return api_error(request, code="duplicate_candidate",
                            message="Possible duplicate horses need staff review.", status_code=409,
                            details={"candidates": candidates})

                party_results = []
                for party in data["parties"]:
                    if party.get("contact_id"):
                        contact = Contact.objects.filter(
                            pk=party["contact_id"], organization_id=scope.organization_id,
                            branch_id=scope.branch_id,
                        ).first()
                        if contact is None:
                            raise NotFound("Selected contact was not found in the active branch.")
                    else:
                        contact = create_contact(
                            organization_id=scope.organization_id, branch_id=scope.branch_id,
                            actor_id=scope.actor_id, display_name=party["display_name"],
                            phone=party.get("phone", ""), email=party.get("email", ""),
                        )
                        AuditEvent.objects.create(
                            organization_id=scope.organization_id, branch_id=scope.branch_id,
                            actor_id=scope.actor_id, action="contact.created", aggregate_type="contact",
                            aggregate_id=contact.id, aggregate_version=contact.version,
                            correlation_id=contact.id, details={"display_name": contact.display_name},
                        )
                    role = set_horse_party_role(
                        organization_id=scope.organization_id, branch_id=scope.branch_id,
                        actor_id=scope.actor_id, horse=horse, contact=contact, role=party["role"],
                        valid_from=timezone.now(),
                    )
                    AuditEvent.objects.create(
                        organization_id=scope.organization_id, branch_id=scope.branch_id,
                        actor_id=scope.actor_id, action="horse.party.recorded", aggregate_type="horse",
                        aggregate_id=horse.id, aggregate_version=horse.version,
                        correlation_id=role.id,
                        details={"party_role_id": str(role.id), "contact_id": str(contact.id), "role": role.role,
                                 "valid_from": role.valid_from.isoformat(), "valid_to": None},
                    )
                    party_results.append({"role": role.role, "contact": contact_json(contact)})

                owner = next(row["contact"] for row in party_results if row["role"] == "owner")
                task = create_manual_reception_task(
                    organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, customer_name=owner["display_name"],
                    phone=data.get("phone") or owner["phone"], summary=data["summary"],
                )
                task = transition_reception_task(
                    task_id=task.id, organization_id=scope.organization_id,
                    branch_id=scope.branch_id, actor_id=scope.actor_id, action="link",
                    expected_version=task.version, horse_id=horse.id,
                )
                task.refresh_from_db()
                return Response({"horse": _horse_json(horse), "parties": party_results,
                                 "reception_task": _task_json(task)}, status=201)
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc


def contact_json(row):
    return {"id": str(row.id), "display_name": row.display_name,
            "phone": row.normalized_phone, "email": row.email, "version": row.version}


class ContactListView(APIView):
    def get(self, request):
        scope = _scope(request, "contact.read")
        query = request.query_params.get("q", "").strip()[:120]
        with scoped_atomic(scope.organization_id, scope.branch_id):
            rows = Contact.objects.filter(organization_id=scope.organization_id, branch_id=scope.branch_id)
            if query:
                rows = rows.filter(Q(display_name__icontains=query) | Q(normalized_phone__icontains=query))
            return Response({"items": [contact_json(row) for row in rows.order_by("display_name", "id")[:100]],
                             "matching_requires_staff_review": True})

    def post(self, request):
        scope = _scope(request, "contact.create")
        require_local_prototype()
        value = ContactInput(data=request.data)
        value.is_valid(raise_exception=True)
        with scoped_atomic(scope.organization_id, scope.branch_id):
            row = create_contact(organization_id=scope.organization_id, branch_id=scope.branch_id,
                                 actor_id=scope.actor_id, **value.validated_data)
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="contact.created", aggregate_type="contact",
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id,
                details={"display_name": row.display_name})
            return Response(contact_json(row), status=201)


class PartyInput(serializers.Serializer):
    contact_id = serializers.UUIDField()
    role = serializers.ChoiceField(choices=["owner", "representative", "payer", "trainer"])
    valid_from = serializers.CharField(max_length=80)
    valid_to = serializers.CharField(max_length=80, allow_null=True, required=False)


class HorsePartiesView(APIView):
    def get(self, request, horse_id):
        scope = _scope(request, "contact.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            if not Horse.objects.filter(pk=horse_id, organization_id=scope.organization_id,
                                        branch_id=scope.branch_id).exists():
                raise NotFound("Horse not found.")
            rows = HorsePartyRole.objects.filter(horse_id=horse_id, organization_id=scope.organization_id,
                                                 branch_id=scope.branch_id).select_related("contact")
            return Response({"items": [{"id": str(row.id), "role": row.role,
                "contact": contact_json(row.contact), "valid_from": row.valid_from.isoformat(),
                "valid_to": row.valid_to.isoformat() if row.valid_to else None}
                for row in rows.order_by("valid_from", "id")[:100]]})

    def post(self, request, horse_id):
        scope = _scope(request, "party.create")
        require_local_prototype()
        value = PartyInput(data=request.data)
        value.is_valid(raise_exception=True)
        from django.utils.dateparse import parse_datetime
        dates = {}
        for key in ("valid_from", "valid_to"):
            raw = value.validated_data.get(key)
            try:
                parsed = parse_datetime(raw) if raw else None
            except (ValueError, OverflowError):
                parsed = None
            if (key == "valid_from" or raw) and (parsed is None or parsed.utcoffset() is None):
                raise ValidationError({key: "Use an ISO timestamp with an explicit timezone offset."})
            dates[key] = parsed
        with scoped_atomic(scope.organization_id, scope.branch_id):
            horse = Horse.objects.filter(pk=horse_id, organization_id=scope.organization_id,
                                         branch_id=scope.branch_id).first()
            contact = Contact.objects.filter(pk=value.validated_data["contact_id"],
                organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            if horse is None or contact is None:
                raise NotFound("Horse or contact not found in this branch.")
            try:
                row = set_horse_party_role(organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, horse=horse, contact=contact,
                    role=value.validated_data["role"], **dates)
            except ValueError as exc:
                raise ValidationError({"detail": str(exc)}) from exc
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="horse.party.recorded", aggregate_type="horse",
                aggregate_id=horse.id, aggregate_version=horse.version, correlation_id=row.id,
                details={"party_role_id": str(row.id), "contact_id": str(contact.id), "role": row.role,
                         "valid_from": row.valid_from.isoformat(),
                         "valid_to": row.valid_to.isoformat() if row.valid_to else None})
            return Response({"id": str(row.id), "role": row.role, "horse_id": str(horse.id),
                             "contact_id": str(contact.id)}, status=201)


class AuditListView(APIView):
    def get(self, request):
        scope = _scope(request, "audit.read")
        try:
            limit = int(request.query_params.get("limit", 50))
        except (ValueError, TypeError) as exc:
            raise ValidationError({"limit": "Use an integer between 1 and 100."}) from exc
        if not 1 <= limit <= 100:
            raise ValidationError({"limit": "Use an integer between 1 and 100."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            base = AuditEvent.objects.filter(organization_id=scope.organization_id, branch_id=scope.branch_id)
            rows = base
            for key in ("aggregate_type", "action"):
                if request.query_params.get(key):
                    rows = rows.filter(**{key: request.query_params[key]})
            if request.query_params.get("aggregate_id"):
                rows = rows.filter(aggregate_id=_uuid(request.query_params["aggregate_id"], "aggregate_id"))
            if request.query_params.get("cursor"):
                anchor = base.filter(pk=_uuid(request.query_params["cursor"], "cursor")).first()
                if anchor is None:
                    raise NotFound("Audit cursor not found in this branch.")
                rows = rows.filter(Q(occurred_at__lt=anchor.occurred_at) |
                    Q(occurred_at=anchor.occurred_at, id__lt=anchor.id))
            page = list(rows.order_by("-occurred_at", "-id")[:limit + 1])
            return Response({"items": [{"id": str(row.id), "action": row.action,
                "aggregate_type": row.aggregate_type, "aggregate_id": str(row.aggregate_id),
                "aggregate_version": row.aggregate_version, "actor_id": str(row.actor_id) if row.actor_id else None,
                "occurred_at": row.occurred_at.isoformat(), "details": row.details} for row in page[:limit]],
                "next_cursor": str(page[limit - 1].id) if len(page) > limit else None})


class AppointmentListView(APIView):
    def get(self, request):
        scope = _scope(request, "appointment.read")
        window = read_window(request.query_params)
        with scoped_atomic(scope.organization_id, scope.branch_id):
            rows = Appointment.objects.filter(organization_id=scope.organization_id, branch_id=scope.branch_id,
                starts_at__lt=window["ends_at"], ends_at__gt=window["starts_at"])
            for key in ("status", "care_setting", "arrival_type", "urgency"):
                value = request.query_params.get(key, "").strip()
                if value:
                    rows = rows.filter(**{key: value[:80]})
            service_filter = request.query_params.get("service_code", "").strip()
            if service_filter:
                rows = rows.filter(Q(service_code=service_filter[:80]) | Q(service_codes__contains=[service_filter[:80]]))
            for key in ("practitioner_id", "resource_id", "horse_id"):
                value = request.query_params.get(key, "").strip()
                if value:
                    rows = rows.filter(**{key: _uuid(value, key)})
            page = list(rows.select_related("horse", "practitioner", "resource").order_by("starts_at", "id")[:200])
            active_rows = [row for row in page if row.status in {
                Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED,
                Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS,
            }]
            workload = {}
            for row in active_rows:
                if not row.practitioner_id:
                    continue
                key = str(row.practitioner_id)
                bucket = workload.setdefault(key, {"practitioner_id": key, "appointments": 0,
                    "practitioner_name": row.practitioner.display_name if row.practitioner_id else "",
                    "scheduled_minutes": 0, "remaining_shift_minutes": None, "over_capacity": False})
                bucket["appointments"] += 1
                bucket["scheduled_minutes"] += max(0, int((row.ends_at - row.starts_at).total_seconds() // 60))
            if workload:
                from .models import PractitionerShift
                shifts = PractitionerShift.objects.filter(
                    organization_id=scope.organization_id, branch_id=scope.branch_id,
                    practitioner_id__in=list(workload), status="SCHEDULED", kind="CLINIC",
                    starts_at__lt=window["ends_at"], ends_at__gt=window["starts_at"],
                )
                capacity = {}
                for shift in shifts:
                    start = max(shift.starts_at, window["starts_at"])
                    end = min(shift.ends_at, window["ends_at"])
                    capacity[str(shift.practitioner_id)] = capacity.get(str(shift.practitioner_id), 0) + max(0, int((end - start).total_seconds() // 60))
                unavailable = PractitionerShift.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, practitioner_id__in=list(workload), status="SCHEDULED",
                    kind__in=["BREAK", "LEAVE"], starts_at__lt=window["ends_at"], ends_at__gt=window["starts_at"])
                for blocked in unavailable:
                    start = max(blocked.starts_at, window["starts_at"])
                    end = min(blocked.ends_at, window["ends_at"])
                    key = str(blocked.practitioner_id)
                    capacity[key] = max(0, capacity.get(key, 0) - max(0, int((end - start).total_seconds() // 60)))
                for key, bucket in workload.items():
                    if key in capacity:
                        bucket["remaining_shift_minutes"] = max(0, capacity[key] - bucket["scheduled_minutes"])
                        bucket["over_capacity"] = bucket["scheduled_minutes"] > capacity[key]
            return Response({"items": [_appointment_json(row) for row in page],
                             "workload": list(workload.values()), "limit": 200,
                             "filters": {key: request.query_params.get(key) for key in
                                ("status", "service_code", "care_setting", "arrival_type", "urgency",
                                 "practitioner_id", "resource_id", "horse_id") if request.query_params.get(key)}})


class AppointmentFollowUpListView(APIView):
    """Branch-scoped queue for completed appointments with an outstanding due date."""
    def get(self, request):
        scope = _scope(request, "appointment.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            rows = Appointment.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, status__in=[Appointment.Status.COMPLETED, Appointment.Status.NO_SHOW],
                follow_up_due_at__isnull=False).select_related("horse").order_by("follow_up_due_at", "id")
            owner = request.query_params.get("owner_id", "").strip()
            if owner:
                rows = rows.filter(follow_up_owner=_uuid(owner, "owner_id"))
            if request.query_params.get("overdue", "").lower() in {"1", "true", "yes"}:
                rows = rows.filter(follow_up_due_at__lt=timezone.now())
            items = [{"appointment": _appointment_json(row), "horse_name": row.horse.name,
                "due_at": row.follow_up_due_at.isoformat(),
                "owner_id": str(row.follow_up_owner) if row.follow_up_owner else None,
                "owner_name": ServiceMembership.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, actor_id=row.follow_up_owner, active=True).exclude(
                        display_name="").values_list("display_name", flat=True).first() if row.follow_up_owner else None,
                "disposition": row.completion_disposition} for row in rows[:200]]
        return Response({"items": items, "limit": 200})


class AppointmentConfigurationView(APIView):
    """Branch-scoped services and weekly hours, managed as versioned audited records."""
    def get(self, request):
        try:
            scope = _scope(request, "appointment.read")
        except PermissionDenied:
            try: scope = _scope(request, "roster.read")
            except PermissionDenied: scope = _scope(request, "roster.manage")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            branch = BranchProfile.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id).first()
            services = AppointmentService.objects.filter(
                organization_id=scope.organization_id, branch_id=scope.branch_id,
            ).order_by("display_name", "code")
            hours = BranchWorkingHours.objects.filter(
                organization_id=scope.organization_id, branch_id=scope.branch_id,
            ).order_by("weekday", "effective_from", "id")
            return Response({
                "services": [{"id": str(row.id), "code": row.code, "display_name": row.display_name,
                    "duration_minutes": row.duration_minutes, "preparation_minutes": row.preparation_minutes,
                    "recovery_minutes": row.recovery_minutes, "preparation_instructions": row.preparation_instructions,
                    "qualification_codes": row.qualification_codes,
                    "required_resource_type": row.required_resource_type,
                    "assignment_approval_required": row.assignment_approval_required, "active": row.active,
                    "version": row.version} for row in services],
                "working_hours": [{"id": str(row.id), "weekday": row.weekday,
                    "opens_at": row.opens_at.isoformat() if row.opens_at else None,
                    "closes_at": row.closes_at.isoformat() if row.closes_at else None,
                    "closed": row.closed, "effective_from": row.effective_from.isoformat() if row.effective_from else None,
                    "effective_until": row.effective_until.isoformat() if row.effective_until else None,
                    "version": row.version} for row in hours],
                "timezone": branch.timezone_name if branch else "Asia/Ulaanbaatar",
                "timezone_is_default": branch is None,
            })

    def post(self, request):
        from datetime import date, time
        scope = _scope(request, "roster.manage")
        kind = str(request.data.get("kind", ""))
        with scoped_atomic(scope.organization_id, scope.branch_id):
            if kind == "service":
                code = str(request.data.get("code", "")).strip()
                name = str(request.data.get("display_name", "")).strip()
                try:
                    duration = int(request.data.get("duration_minutes", 60))
                    prep = int(request.data.get("preparation_minutes", 0))
                    recovery = int(request.data.get("recovery_minutes", 0))
                except (TypeError, ValueError) as exc:
                    raise ValidationError({"duration_minutes": "Durations must be whole minutes."}) from exc
                qualifications = request.data.get("qualification_codes", [])
                resource_type = str(request.data.get("required_resource_type", "")).strip()
                assignment_approval = request.data.get("assignment_approval_required", False)
                preparation_instructions = str(request.data.get("preparation_instructions", "")).strip()
                if len(preparation_instructions) > 4000:
                    raise ValidationError({"preparation_instructions": "Maximum length is 4000."})
                if not isinstance(assignment_approval, bool):
                    raise ValidationError({"assignment_approval_required": "Use true or false."})
                if not code or len(code) > 80 or not name or len(name) > 160:
                    raise ValidationError({"service": "Provide a service code (80 characters max) and display name (160 max)."})
                if not 1 <= duration <= 1440 or not 0 <= prep <= 1440 or not 0 <= recovery <= 1440:
                    raise ValidationError({"duration_minutes": "Use a duration from 1 to 1440 minutes; buffers may be 0 to 1440."})
                if not isinstance(qualifications, list) or any(not isinstance(item, str) or not item.strip() or len(item) > 80 for item in qualifications):
                    raise ValidationError({"qualification_codes": "Provide a list of non-empty qualification codes (80 characters max each)."})
                if AppointmentService.objects.filter(organization_id=scope.organization_id,
                        branch_id=scope.branch_id, code=code).exists():
                    return api_error(request, code="service_code_exists",
                        message="A service with this code already exists in this branch.", status_code=409)
                row = AppointmentService.objects.create(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, created_by=scope.actor_id, code=code,
                    display_name=name, duration_minutes=duration, preparation_minutes=prep,
                    recovery_minutes=recovery, qualification_codes=sorted(set(item.strip() for item in qualifications)),
                    preparation_instructions=preparation_instructions,
                    required_resource_type=resource_type[:40], assignment_approval_required=assignment_approval)
                details = {"code": code, "display_name": name, "duration_minutes": duration,
                    "preparation_instructions": preparation_instructions,
                    "preparation_minutes": prep, "recovery_minutes": recovery,
                    "qualification_codes": row.qualification_codes, "required_resource_type": row.required_resource_type,
                    "assignment_approval_required": row.assignment_approval_required}
                action, aggregate_type = "appointment.service_configured", "appointment_service"
            elif kind == "working_hours":
                try:
                    weekday = int(request.data.get("weekday"))
                except (TypeError, ValueError) as exc:
                    raise ValidationError({"weekday": "Use 0 for Monday through 6 for Sunday."}) from exc
                if weekday not in range(7):
                    raise ValidationError({"weekday": "Use 0 for Monday through 6 for Sunday."})
                closed = bool(request.data.get("closed", False))
                def parse_time_value(key):
                    value = str(request.data.get(key, "")).strip()
                    try:
                        return time.fromisoformat(value) if value else None
                    except ValueError as exc:
                        raise ValidationError({key: "Use a local time in HH:MM format."}) from exc
                opens_at, closes_at = parse_time_value("opens_at"), parse_time_value("closes_at")
                if not closed and (opens_at is None or closes_at is None or closes_at <= opens_at):
                    raise ValidationError({"opens_at": "For open days, provide a closing time later than the opening time."})
                def parse_date_value(key):
                    value = str(request.data.get(key, "")).strip()
                    if not value: return None
                    try: return date.fromisoformat(value)
                    except ValueError as exc: raise ValidationError({key: "Use YYYY-MM-DD."}) from exc
                effective_from, effective_until = parse_date_value("effective_from"), parse_date_value("effective_until")
                if effective_from and effective_until and effective_until < effective_from:
                    raise ValidationError({"effective_until": "Must be on or after the start date."})
                new_start, new_end = effective_from or date.min, effective_until or date.max
                for prior in BranchWorkingHours.objects.filter(organization_id=scope.organization_id,
                        branch_id=scope.branch_id, weekday=weekday):
                    old_start, old_end = prior.effective_from or date.min, prior.effective_until or date.max
                    if old_start <= new_end and old_end >= new_start:
                        return api_error(request, code="working_hours_overlap",
                            message="Working-hours effective dates overlap an existing rule for this weekday.", status_code=409)
                row = BranchWorkingHours.objects.create(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, created_by=scope.actor_id, weekday=weekday,
                    opens_at=opens_at, closes_at=closes_at, closed=closed,
                    effective_from=effective_from, effective_until=effective_until)
                details = {"weekday": weekday, "opens_at": opens_at.isoformat() if opens_at else None,
                    "closes_at": closes_at.isoformat() if closes_at else None, "closed": closed,
                    "effective_from": effective_from.isoformat() if effective_from else None,
                    "effective_until": effective_until.isoformat() if effective_until else None}
                action, aggregate_type = "appointment.working_hours_configured", "branch_working_hours"
            else:
                raise ValidationError({"kind": "Choose service or working_hours."})
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action=action, aggregate_type=aggregate_type,
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id, details=details)
        return Response({"id": str(row.id), "kind": kind, "version": row.version, **details}, status=201)


class AppointmentConfigurationItemView(APIView):
    def patch(self, request, kind, row_id):
        from datetime import date, time
        scope = _scope(request, "roster.manage")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            if kind == "service":
                row = AppointmentService.objects.select_for_update().filter(pk=row_id,
                    organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            elif kind == "working-hours":
                row = BranchWorkingHours.objects.select_for_update().filter(pk=row_id,
                    organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            else:
                raise NotFound("Configuration kind not found.")
            if row is None:
                raise NotFound("Configuration record not found in this branch.")
            if row.version != _version(request.data):
                return api_error(request, code="configuration_conflict", message="Configuration changed; refresh and retry.", status_code=409)
            before = {field: (getattr(row, field).isoformat() if hasattr(getattr(row, field), "isoformat") else getattr(row, field))
                for field in ("code", "display_name", "duration_minutes", "preparation_minutes", "recovery_minutes", "preparation_instructions",
                    "qualification_codes", "required_resource_type", "assignment_approval_required", "active",
                    "weekday", "opens_at", "closes_at", "closed", "effective_from", "effective_until") if hasattr(row, field)}
            if kind == "service":
                updates = {}
                for field, maximum in (("display_name", 160), ("code", 80), ("required_resource_type", 40)):
                    if field in request.data:
                        value = str(request.data[field]).strip()
                        if not value or len(value) > maximum:
                            raise ValidationError({field: f"Provide a non-empty value of at most {maximum} characters."})
                        updates[field] = value
                if "preparation_instructions" in request.data:
                    value = str(request.data["preparation_instructions"]).strip()
                    if len(value) > 4000:
                        raise ValidationError({"preparation_instructions": "Maximum length is 4000."})
                    updates["preparation_instructions"] = value
                for field in ("duration_minutes", "preparation_minutes", "recovery_minutes"):
                    if field in request.data:
                        try: updates[field] = int(request.data[field])
                        except (TypeError, ValueError) as exc: raise ValidationError({field: "Use whole minutes."}) from exc
                if "duration_minutes" in updates and not 1 <= updates["duration_minutes"] <= 1440:
                    raise ValidationError({"duration_minutes": "Use 1–1440 minutes."})
                if any(field in updates and not 0 <= updates[field] <= 1440 for field in ("preparation_minutes", "recovery_minutes")):
                    raise ValidationError({"preparation_minutes": "Buffers must be 0–1440 minutes."})
                if "qualification_codes" in request.data:
                    values = request.data["qualification_codes"]
                    if not isinstance(values, list) or any(not isinstance(item, str) or not item.strip() for item in values):
                        raise ValidationError({"qualification_codes": "Use a list of non-empty qualification codes."})
                    updates["qualification_codes"] = sorted(set(item.strip() for item in values))
                for field in ("assignment_approval_required", "active"):
                    if field in request.data:
                        if not isinstance(request.data[field], bool):
                            raise ValidationError({field: "Use true or false."})
                        updates[field] = request.data[field]
                for field, value in updates.items(): setattr(row, field, value)
                action, aggregate = "appointment.service_updated", "appointment_service"
            else:
                updates = {}
                if "weekday" in request.data:
                    try: updates["weekday"] = int(request.data["weekday"])
                    except (TypeError, ValueError) as exc: raise ValidationError({"weekday": "Use 0–6."}) from exc
                    if updates["weekday"] not in range(7): raise ValidationError({"weekday": "Use 0–6."})
                for field in ("opens_at", "closes_at"):
                    if field in request.data:
                        raw = str(request.data[field]).strip()
                        try: updates[field] = time.fromisoformat(raw) if raw else None
                        except ValueError as exc: raise ValidationError({field: "Use HH:MM."}) from exc
                if "closed" in request.data:
                    if not isinstance(request.data["closed"], bool): raise ValidationError({"closed": "Use true or false."})
                    updates["closed"] = request.data["closed"]
                for field in ("effective_from", "effective_until"):
                    if field in request.data:
                        raw = str(request.data[field]).strip()
                        try: updates[field] = date.fromisoformat(raw) if raw else None
                        except ValueError as exc: raise ValidationError({field: "Use YYYY-MM-DD."}) from exc
                closed = updates.get("closed", row.closed)
                opens = updates.get("opens_at", row.opens_at); closes = updates.get("closes_at", row.closes_at)
                new_weekday = updates.get("weekday", row.weekday)
                new_start = updates.get("effective_from", row.effective_from) or date.min
                new_end = updates.get("effective_until", row.effective_until) or date.max
                if new_end < new_start:
                    raise ValidationError({"effective_until": "Must be on or after the start date."})
                if not closed and (opens is None or closes is None or closes <= opens):
                    raise ValidationError({"closes_at": "Opening hours must end after they start."})
                for prior in BranchWorkingHours.objects.filter(organization_id=scope.organization_id,
                        branch_id=scope.branch_id, weekday=new_weekday).exclude(pk=row.id):
                    old_start, old_end = prior.effective_from or date.min, prior.effective_until or date.max
                    if old_start <= new_end and old_end >= new_start:
                        return api_error(request, code="working_hours_overlap",
                            message="Working-hours effective dates overlap another rule for this weekday.", status_code=409)
                for field, value in updates.items(): setattr(row, field, value)
                action, aggregate = "appointment.working_hours_updated", "branch_working_hours"
            row.version += 1
            row.save()
            after = {field: (getattr(row, field).isoformat() if hasattr(getattr(row, field), "isoformat") else getattr(row, field))
                for field in before}
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action=action, aggregate_type=aggregate, aggregate_id=row.id,
                aggregate_version=row.version, correlation_id=row.id, details={"before": before, "after": after})
            return Response({"id": str(row.id), "kind": kind, "version": row.version, **after})


class AppointmentAvailabilityView(APIView):
    """Return only configured, service-qualified slots; all timestamps carry branch offset."""
    def get(self, request):
        scope = _scope(request, "appointment.read")
        service_code = request.query_params.get("service_code", "").strip()
        service_codes = list(dict.fromkeys(code.strip() for code in request.query_params.get("service_codes", service_code).split(",") if code.strip()))
        try:
            days = int(request.query_params.get("days", 7))
            step = int(request.query_params.get("step_minutes", 15))
        except (TypeError, ValueError) as exc:
            raise ValidationError({"days": "Use integer days and slot steps."}) from exc
        if not 1 <= days <= 14 or step not in {5, 10, 15, 20, 30, 60}:
            raise ValidationError({"days": "Choose 1–14 days and a 5, 10, 15, 20, 30 or 60 minute step."})
        raw_date = request.query_params.get("start_date", "").strip()
        with scoped_atomic(scope.organization_id, scope.branch_id):
            branch = BranchProfile.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id).first()
        zone = ZoneInfo(branch.timezone_name if branch else "Asia/Ulaanbaatar")
        try:
            first_day = date.fromisoformat(raw_date) if raw_date else timezone.now().astimezone(zone).date()
        except ValueError as exc:
            raise ValidationError({"start_date": "Use YYYY-MM-DD."}) from exc
        horse_id = _uuid(request.query_params["horse_id"], "horse_id") if request.query_params.get("horse_id") else None
        lead_id = _uuid(request.query_params["lead_id"], "lead_id") if request.query_params.get("lead_id") else None
        owner_name = request.query_params.get("owner_name", "").strip()[:200]
        care_setting = request.query_params.get("care_setting", "CLINIC_OUTPATIENT").strip().upper()
        urgency = request.query_params.get("urgency", "ROUTINE").strip().upper()
        support_raw = request.query_params.get("supporting_staff_ids", "")
        support_ids = [_uuid(item, "supporting_staff_ids") for item in support_raw.split(",") if item.strip()]
        if len(support_ids) > 10 or len(set(support_ids)) != len(support_ids):
            raise ValidationError({"supporting_staff_ids": "Choose at most ten unique staff IDs."})
        range_start = datetime.combine(first_day, time.min, tzinfo=zone)
        range_end = datetime.combine(first_day + timedelta(days=days), time.min, tzinfo=zone)
        with scoped_atomic(scope.organization_id, scope.branch_id):
            services = list(AppointmentService.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, code__in=service_codes, active=True))
            services_by_code = {row.code: row for row in services}
            if not service_codes or set(services_by_code) != set(service_codes):
                raise ValidationError({"service_code": "Choose an active service configured for this branch."})
            service = services_by_code[service_codes[0]]
            resource_types = {row.required_resource_type for row in services if row.required_resource_type}
            if len(resource_types) > 1:
                raise ValidationError({"service_codes": "These services require different resource types and cannot share a slot."})
            required_resource_type = next(iter(resource_types), "")
            required_qualifications = {code for row in services for code in row.qualification_codes}
            if horse_id and not Horse.objects.filter(pk=horse_id, organization_id=scope.organization_id,
                    branch_id=scope.branch_id, merged_into__isnull=True).exists():
                raise NotFound("Horse not found in the active branch.")
            if support_ids and Practitioner.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, active=True, id__in=support_ids).count() != len(support_ids):
                raise NotFound("A supporting staff member is not active in this branch.")
            hours = list(BranchWorkingHours.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id))
            if not hours:
                return Response({"items": [], "timezone": str(zone), "step_minutes": step,
                    "message": "Branch working hours must be configured before valid slots can be offered."})
            people = list(Practitioner.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, active=True).order_by("display_name", "id"))
            shifts = list(PractitionerShift.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, status="SCHEDULED", kind="CLINIC", starts_at__lt=range_end,
                ends_at__gt=range_start))
            unavailable = list(PractitionerShift.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, status="SCHEDULED", kind__in=["BREAK", "LEAVE"],
                starts_at__lt=range_end, ends_at__gt=range_start))
            qualifications = list(PractitionerQualification.objects.filter(
                organization_id=scope.organization_id, branch_id=scope.branch_id,
                practitioner_id__in=[person.id for person in people],
                code__in=required_qualifications))
            resources = list(ScheduleResource.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, active=True))
            appointments = list(Appointment.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, status__in=[Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED,
                    Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS],
                starts_at__lt=range_end + timedelta(minutes=max(0, settings.APPOINTMENT_FIELD_TRAVEL_BUFFER_MINUTES)),
                ends_at__gt=range_start - timedelta(minutes=max(0, settings.APPOINTMENT_FIELD_TRAVEL_BUFFER_MINUTES))))
            on_call_shifts = list(PractitionerShift.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, status="SCHEDULED", kind="ON_CALL", starts_at__lt=range_end,
                ends_at__gt=range_start))
            continuity_ids = set(Appointment.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, lead_id=lead_id, practitioner_id__isnull=False).values_list(
                    "practitioner_id", flat=True).distinct()) if lead_id else set()
            slots = []
            length = sum(row.duration_minutes + row.preparation_minutes + row.recovery_minutes for row in services)
            for day_offset in range(days):
                day = first_day + timedelta(days=day_offset)
                day_hours = [row for row in hours if row.weekday == day.weekday()
                    and (row.effective_from is None or row.effective_from <= day)
                    and (row.effective_until is None or row.effective_until >= day)]
                if not day_hours:
                    continue
                day_rule = sorted(day_hours, key=lambda row: (row.effective_from is not None,
                    row.effective_from or date.min), reverse=True)[0]
                if day_rule.closed or not day_rule.opens_at or not day_rule.closes_at:
                    continue
                start_minute = day_rule.opens_at.hour * 60 + day_rule.opens_at.minute
                close_minute = day_rule.closes_at.hour * 60 + day_rule.closes_at.minute
                cursor = ((start_minute + step - 1) // step) * step
                while cursor + length <= close_minute:
                    start = datetime.combine(day, time(cursor // 60, cursor % 60), tzinfo=zone)
                    end = start + timedelta(minutes=length)
                    if start < range_start or start >= range_end:
                        cursor += step; continue
                    if any(not any(row.practitioner_id == staff_id and row.starts_at <= start and row.ends_at >= end for row in shifts)
                           or any(row.practitioner_id == staff_id and row.starts_at < end and row.ends_at > start for row in unavailable)
                           for staff_id in support_ids):
                        cursor += step; continue
                    eligible = []
                    excluded = []
                    for person in people:
                        if person.id in support_ids:
                            continue
                        on_duty = any(row.practitioner_id == person.id and row.starts_at <= start and row.ends_at >= end for row in shifts)
                        if not on_duty:
                            continue
                        if any(row.practitioner_id == person.id and row.starts_at < end and row.ends_at > start for row in unavailable):
                            continue
                        codes = {row.code for row in qualifications if row.practitioner_id == person.id
                            and row.valid_from <= start and (row.valid_until is None or row.valid_until >= end)}
                        if not required_qualifications.issubset(codes):
                            excluded.append({"display_name": person.display_name,
                                "reason": "Missing required qualification: " + ", ".join(sorted(required_qualifications - codes))})
                            continue
                        candidate_warnings = []
                        hard_overlap = False
                        for booked in appointments:
                            overlaps = booked.starts_at < end and booked.ends_at > start
                            kinds = []
                            if overlaps and horse_id and booked.horse_id == horse_id:
                                kinds.append("horse")
                            if overlaps and booked.practitioner_id == person.id:
                                kinds.append("practitioner")
                            if overlaps and support_ids and (str(booked.practitioner_id) in {str(item) for item in support_ids}
                                or set(booked.supporting_staff_ids or []).intersection({str(item) for item in support_ids})
                                or str(person.id) in {str(item) for item in (booked.supporting_staff_ids or [])}):
                                kinds.append("supporting_staff")
                            if overlaps and owner_name and booked.owner_name and booked.owner_name.casefold() == owner_name.casefold():
                                kinds.append("owner_overlap")
                            if (care_setting == "FIELD_VISIT" or booked.care_setting == "FIELD_VISIT") and booked.practitioner_id == person.id:
                                gap = (start - booked.ends_at) if booked.ends_at <= start else (booked.starts_at - end) if end <= booked.starts_at else timedelta(0)
                                if gap < timedelta(minutes=max(0, settings.APPOINTMENT_FIELD_TRAVEL_BUFFER_MINUTES)):
                                    kinds.append("field_travel")
                            if kinds:
                                candidate_warnings.append({"appointment_id": str(booked.id), "conflict_types": kinds,
                                    "status": booked.status, "starts_at": booked.starts_at.isoformat(),
                                    "ends_at": booked.ends_at.isoformat()})
                            hard_overlap = hard_overlap or bool(set(kinds).intersection({"horse", "practitioner", "supporting_staff"}))
                        same_day = [row for row in appointments if row.practitioner_id == person.id
                            and row.starts_at.astimezone(zone).date() == start.date()]
                        workload = len(same_day)
                        workload_minutes = sum(max(0, int((row.ends_at - row.starts_at).total_seconds() // 60)) for row in same_day)
                        if workload_minutes + length > settings.APPOINTMENT_DAILY_WORKLOAD_LIMIT_MINUTES:
                            candidate_warnings.append({"appointment_id": None, "conflict_types": ["workload"],
                                "details": {"booked_minutes": workload_minutes, "requested_minutes": length,
                                    "soft_limit_minutes": settings.APPOINTMENT_DAILY_WORKLOAD_LIMIT_MINUTES}})
                        if hard_overlap:
                            excluded.append({"display_name": person.display_name,
                                "reason": "Hard overlap with the horse, veterinarian, or supporting staff"})
                            continue
                        is_on_call = any(row.practitioner_id == person.id and row.starts_at <= start and row.ends_at >= end
                            for row in on_call_shifts)
                        reasons = ["qualified", "on clinic shift", "no hard overlap"]
                        if person.id in continuity_ids: reasons.append("continuity with this lead")
                        if is_on_call and urgency == "EMERGENCY": reasons.append("on-call priority for emergency")
                        reasons.append(f"{workload_minutes} scheduled minutes this local day")
                        eligible.append({"id": str(person.id), "display_name": person.display_name,
                            "recommendation_reasons": reasons,
                            "conflict_warnings": candidate_warnings,
                            "appointments_that_day": workload, "scheduled_minutes_that_day": workload_minutes,
                            "continuity_match": person.id in continuity_ids, "on_call": is_on_call})
                    eligible.sort(key=lambda row: (not row["continuity_match"], not (urgency == "EMERGENCY" and row["on_call"]),
                        row["scheduled_minutes_that_day"], row["display_name"].casefold()))
                    available_resources = []
                    for row in resources:
                        if required_resource_type and row.resource_type != required_resource_type:
                            continue
                        resource_warnings = [{"appointment_id": str(item.id), "conflict_types": ["resource"],
                            "status": item.status, "starts_at": item.starts_at.isoformat(), "ends_at": item.ends_at.isoformat()}
                            for item in appointments if item.resource_id == row.id and item.starts_at < end and item.ends_at > start]
                        if not resource_warnings:
                            available_resources.append({"id": str(row.id), "name": row.name,
                                "resource_type": row.resource_type, "conflict_warnings": []})
                    if eligible and (not required_resource_type or available_resources):
                        slots.append({"starts_at": start.isoformat(), "ends_at": end.isoformat(),
                            "service_code": service.code, "service_codes": service_codes, "practitioners": eligible,
                            "excluded_practitioners": excluded,
                            "resources": available_resources,
                            "has_conflict_warnings": any(row["conflict_warnings"] for row in eligible)
                                or any(row["conflict_warnings"] for row in available_resources)})
                    cursor += step
            return Response({"items": slots, "timezone": str(zone), "step_minutes": step,
                "duration_minutes": length, "service_code": service.code, "service_codes": service_codes,
                "policy_defaults": {"daily_workload_soft_limit_minutes": settings.APPOINTMENT_DAILY_WORKLOAD_LIMIT_MINUTES,
                    "field_travel_buffer_minutes": settings.APPOINTMENT_FIELD_TRAVEL_BUFFER_MINUTES,
                    "supervision_required": False},
                "note": "Hard horse, veterinarian, resource and supporting-staff overlaps block slots. Owner overlaps, field travel buffers and workload above the default soft limit are shown as warnings. Vets are ranked by continuity, emergency on-call status and lower scheduled minutes."})


LEAD_STATUSES = {value for value, _label in Lead.Status.choices}
LEAD_MANUAL_STATUSES = {
    Lead.Status.NEW, Lead.Status.UNDER_REVIEW, Lead.Status.CONTACT_ATTEMPTED,
    Lead.Status.CONTACTED, Lead.Status.APPOINTMENT_REQUIRED, Lead.Status.FOLLOW_UP_REQUIRED,
    Lead.Status.ENQUIRY_ANSWERED, Lead.Status.UNABLE_TO_CONTACT,
    Lead.Status.NOT_PROCEEDING, Lead.Status.REFERRED, Lead.Status.CLOSED,
}


def _lead_json(row):
    latest_contact = row.activities.filter(kind__in=["contact_attempt", "appointment_completed", "appointment_no_show",
        "appointment_cancelled", "appointment_rescheduled"]).order_by("-occurred_at", "-id").first()
    intake_rows = list(row.reception_tasks.order_by("created_at", "id"))
    appointments = list(row.appointments.order_by("starts_at", "id"))
    now = timezone.now()
    latest_appointment = max(appointments, key=lambda item: (item.updated_at, str(item.id)), default=None)
    status_events = list(row.activities.filter(kind__in=["status_changed", "appointment_status_reconciled"])
                         .order_by("occurred_at", "id"))
    closure_event = next((item for item in reversed(status_events)
                          if item.to_status in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING,
                                                Lead.Status.ENQUIRY_ANSWERED}), None)
    reopen_event = next((item for item in reversed(status_events)
                         if item.from_status in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING,
                                                 Lead.Status.ENQUIRY_ANSWERED}
                         and item.to_status not in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING,
                                                   Lead.Status.ENQUIRY_ANSWERED}), None)
    attendance_status = ("ARRIVED" if any(item.status in {Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS}
        for item in appointments) else latest_appointment.status if latest_appointment else "NOT_SCHEDULED")
    assigned_name = ServiceMembership.objects.filter(organization_id=row.organization_id,
        branch_id=row.branch_id, actor_id=row.assigned_to, active=True).exclude(display_name="").values_list("display_name", flat=True).first() if row.assigned_to else None
    branch_name = BranchProfile.objects.filter(organization_id=row.organization_id,
        branch_id=row.branch_id).values_list("display_name", flat=True).first()
    return {
        "id": str(row.id), "organization_id": str(row.organization_id), "branch_id": str(row.branch_id),
        "branch_name": branch_name,
        "source": row.source, "request_type": row.request_type, "status": row.status,
        "contact_name": row.contact_name, "phone": row.phone,
        "requested_service": row.requested_service, "summary": row.summary,
        "requested_at": row.requested_at.isoformat() if row.requested_at else None,
        "horse_id": str(row.horse_id) if row.horse_id else None,
        "horse_name": row.horse.name if row.horse_id else None,
        "assigned_to": str(row.assigned_to) if row.assigned_to else None,
        "assigned_to_name": assigned_name,
        "closure_reason": row.closure_reason, "version": row.version,
        "closed_at": closure_event.occurred_at.isoformat() if closure_event and row.status in {
            Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING, Lead.Status.ENQUIRY_ANSWERED} else None,
        "closed_by": str(closure_event.actor_id) if closure_event and row.status in {
            Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING, Lead.Status.ENQUIRY_ANSWERED} and closure_event.actor_id else None,
        "closed_by_name": ServiceMembership.objects.filter(organization_id=row.organization_id,
            branch_id=row.branch_id, actor_id=closure_event.actor_id, active=True).exclude(
                display_name="").values_list("display_name", flat=True).first()
            if closure_event and closure_event.actor_id and row.status in {
                Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING, Lead.Status.ENQUIRY_ANSWERED} else None,
        "reopened_at": reopen_event.occurred_at.isoformat() if reopen_event else None,
        "reopened_by": str(reopen_event.actor_id) if reopen_event and reopen_event.actor_id else None,
        "attendance_status": attendance_status,
        "follow_up_status": "OVERDUE" if latest_contact and latest_contact.next_contact_at and latest_contact.next_contact_at < now else
            "SCHEDULED" if latest_contact and latest_contact.next_contact_at else "NONE",
        "age_hours": max(0, int((now - row.created_at).total_seconds() // 3600)),
        "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat(),
        "intake_ids": [str(task.id) for task in intake_rows],
        "intakes": [{"id": str(task.id), "source": task.source, "status": task.status,
                     "customer_name": task.customer_name, "phone": task.phone,
                     "summary": task.summary, "requested_at": task.requested_at.isoformat() if task.requested_at else None}
                    for task in intake_rows],
        "intake_count": len(intake_rows),
        "appointments": [{"id": str(item.id), "status": item.status,
                          "starts_at": item.starts_at.isoformat(), "ends_at": item.ends_at.isoformat()}
                         for item in appointments],
        "appointment_count": len(appointments),
        "activity_count": row.activities.count(),
        "contact_attempt_count": row.activities.filter(kind="contact_attempt").count(),
        "last_contact_at": latest_contact.occurred_at.isoformat() if latest_contact else None,
        "last_contact_outcome": latest_contact.outcome if latest_contact else None,
        "next_contact_at": latest_contact.next_contact_at.isoformat() if latest_contact and latest_contact.next_contact_at else None,
        "overdue_follow_up": bool(latest_contact and latest_contact.next_contact_at and latest_contact.next_contact_at < now),
    }


def _lead_activity_json(row):
    actor_name = ServiceMembership.objects.filter(organization_id=row.organization_id,
        branch_id=row.branch_id, actor_id=row.actor_id, active=True).exclude(display_name="").values_list("display_name", flat=True).first() if row.actor_id else None
    return {
        "id": str(row.id), "kind": row.kind, "channel": row.channel,
        "outcome": row.outcome, "notes": row.notes, "next_action": row.next_action,
        "next_contact_at": row.next_contact_at.isoformat() if row.next_contact_at else None,
        "from_status": row.from_status, "to_status": row.to_status,
        "details": row.details, "actor_id": str(row.actor_id) if row.actor_id else None,
        "actor_name": actor_name,
        "occurred_at": row.occurred_at.isoformat(),
    }


class LeadListCreateView(APIView):
    def get(self, request):
        scope = _scope(request, "lead.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            rows = Lead.objects.filter(organization_id=scope.organization_id, branch_id=scope.branch_id)
            status_filter = request.query_params.get("status", "").strip()
            query = request.query_params.get("q", "").strip()
            if status_filter:
                if status_filter not in LEAD_STATUSES:
                    raise ValidationError({"status": "Unknown lead status."})
                rows = rows.filter(status=status_filter)
            if query:
                rows = rows.filter(Q(contact_name__icontains=query) | Q(phone__icontains=query)
                                   | Q(requested_service__icontains=query) | Q(summary__icontains=query))
            source = request.query_params.get("source", "").strip()
            if source:
                rows = rows.filter(source=source[:32])
            assignee = request.query_params.get("assigned_to", "").strip()
            if assignee:
                rows = rows.filter(assigned_to=_uuid(assignee, "assigned_to"))
            if request.query_params.get("overdue", "").lower() in {"1", "true", "yes"}:
                latest_contact = LeadActivity.objects.filter(lead_id=OuterRef("pk"), kind__in=["contact_attempt",
                    "appointment_completed", "appointment_no_show", "appointment_cancelled", "appointment_rescheduled"]).order_by("-occurred_at", "-id")
                rows = rows.annotate(latest_contact_due=Subquery(latest_contact.values("next_contact_at")[:1])).filter(latest_contact_due__lt=timezone.now())
            items = [_lead_json(row) for row in rows.prefetch_related("reception_tasks", "activities", "appointments").order_by("-updated_at", "id")[:100]]
        return Response({"items": items, "limit": 100,
                         "status_choices": [{"value": value, "label": label} for value, label in Lead.Status.choices],
                         "editable_status_choices": [{"value": value, "label": label} for value, label in Lead.Status.choices if value in LEAD_MANUAL_STATUSES],
                         "rules_pending_client_confirmation": True})

    def post(self, request):
        from django.utils.dateparse import parse_datetime
        scope = _scope(request, "lead.create")
        data = request.data
        if data.get("reception_task_id"):
            intake_scope = _scope(request, "reception.read")
            if (intake_scope.organization_id, intake_scope.branch_id) != (scope.organization_id, scope.branch_id):
                raise PermissionDenied("Lead and intake must use the same authorized branch.")
        name = str(data.get("contact_name", "")).strip()
        phone = str(data.get("phone", "")).strip()
        normalized_phone = normalize_mongolian_phone(phone)
        service = str(data.get("requested_service", "")).strip()
        summary = str(data.get("summary", "")).strip()
        source = str(data.get("source", "")).strip()
        request_type = str(data.get("request_type", Lead.RequestType.UNCLASSIFIED)).strip()
        if request_type not in Lead.RequestType.values:
            raise ValidationError({"request_type": "Choose a supported request type."})
        if len(name) > 200 or len(phone) > 32 or len(service) > 160 or len(source) > 32:
            raise ValidationError({"detail": "A lead field is longer than the supported limit."})
        requested_at = None
        if data.get("requested_at"):
            requested_at = parse_datetime(str(data["requested_at"]))
            if requested_at is None or requested_at.utcoffset() is None:
                raise ValidationError({"requested_at": "Use an ISO timestamp with an explicit timezone offset."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            horse = None
            if data.get("horse_id"):
                horse_scope = _scope(request, "registry.read")
                if (horse_scope.organization_id, horse_scope.branch_id) != (scope.organization_id, scope.branch_id):
                    raise PermissionDenied("Lead and horse must use the same authorized branch.")
                horse = Horse.objects.filter(pk=data["horse_id"], organization_id=scope.organization_id,
                                             branch_id=scope.branch_id, merged_into__isnull=True).first()
                if horse is None:
                    raise NotFound("Horse is not available in the active branch.")
            task = None
            if data.get("reception_task_id"):
                task = ReceptionTask.objects.select_for_update().filter(pk=data["reception_task_id"],
                    organization_id=scope.organization_id, branch_id=scope.branch_id).first()
                if task is None:
                    raise NotFound("Reception intake is not available in the active branch.")
                if task.lead_id:
                    raise ValidationError({"reception_task_id": "This intake is already linked to a lead."})
                if not name:
                    name = task.customer_name
                if not phone:
                    phone = task.phone
                if not summary:
                    summary = task.summary
                if not service:
                    service = str(task.intake_details.get("requested_service", ""))
                if not source:
                    source = task.source
            normalized_phone = normalize_mongolian_phone(phone)
            if not phone:
                raise ValidationError({"phone": "A phone number is required to create a lead."})
            if not normalized_phone:
                raise ValidationError({"phone": "Enter a Mongolian number as +976 followed by exactly 8 digits."})
            if not summary:
                raise ValidationError({"summary": "A request summary is required to create a lead."})
            if not source:
                source = "manual"
            row = Lead.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                created_by=scope.actor_id, assigned_to=scope.actor_id, source=source, contact_name=name, phone=normalized_phone,
                request_type=request_type, requested_service=service, summary=summary, requested_at=requested_at, horse=horse)
            if task:
                task.lead = row
                task.version += 1
                task.save(update_fields=["lead", "version", "updated_at"])
                LeadActivity.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                    lead=row, actor_id=scope.actor_id, kind="intake_linked", details={"reception_task_id": str(task.id)})
            LeadActivity.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                lead=row, actor_id=scope.actor_id, kind="created", to_status=row.status)
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="lead.created", aggregate_type="lead", aggregate_id=row.id,
                aggregate_version=row.version, correlation_id=row.id,
                details={"source": row.source, "reception_task_id": str(task.id) if task else None})
            result = _lead_json(row)
        return Response(result, status=201)


class LeadAssigneeListView(APIView):
    def get(self, request):
        scope = _scope(request, "lead.assign")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            memberships = ServiceMembership.objects.filter(
                organization_id=scope.organization_id, branch_id=scope.branch_id,
                active=True,
            ).filter(Q(valid_until__isnull=True) | Q(valid_until__gt=timezone.now())).order_by("actor_id", "role")
            unique = {}
            for row in memberships:
                if "lead.read" not in (row.permissions or []):
                    continue
                entry = unique.setdefault(str(row.actor_id), {"actor_id": str(row.actor_id),
                    "display_name": row.display_name, "roles": []})
                if not entry["display_name"] and row.display_name:
                    entry["display_name"] = row.display_name
                entry["roles"].append(row.role)
        return Response({"items": list(unique.values())})


class LeadUpdateView(APIView):
    def patch(self, request, lead_id):
        scope = _scope(request, "lead.update")
        data = request.data
        allowed = {"status", "reason", "contact_name", "phone", "requested_service", "summary", "horse_id", "closure_reason", "request_type", "assigned_to", "assignment_reason"}
        if set(data.keys()) - allowed - {"expected_version"}:
            raise ValidationError({"detail": "Unsupported lead fields were supplied."})
        if "expected_version" not in data or type(data.get("expected_version")) is not int:
            raise ValidationError({"expected_version": "A positive current version is required."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            row = Lead.objects.select_for_update().filter(id=lead_id,
                organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            if row is None:
                raise NotFound("Lead not found in the active branch.")
            if row.version != data["expected_version"]:
                return api_error(request, code="version_conflict", message="Lead changed; refresh and retry.", status_code=409)
            old_status = row.status
            changed = []
            if "assigned_to" in data:
                assign_scope = _scope(request, "lead.assign")
                if (assign_scope.organization_id, assign_scope.branch_id) != (scope.organization_id, scope.branch_id):
                    raise PermissionDenied("Lead assignment must use the same authorized branch.")
                target_actor = _uuid(data["assigned_to"], "assigned_to") if data["assigned_to"] else None
                assignment_reason = str(data.get("assignment_reason", "")).strip()
                if target_actor != row.assigned_to and not assignment_reason:
                    raise ValidationError({"assignment_reason": "Enter a reason when assigning or reassigning a lead."})
                if len(assignment_reason) > 1000:
                    raise ValidationError({"assignment_reason": "Maximum length is 1000."})
                if target_actor:
                    membership = ServiceMembership.objects.filter(
                        organization_id=scope.organization_id, branch_id=scope.branch_id,
                        actor_id=target_actor, active=True,
                    ).filter(Q(valid_until__isnull=True) | Q(valid_until__gt=timezone.now())).first()
                    if membership is None or "lead.read" not in (membership.permissions or []):
                        raise ValidationError({"assigned_to": "Choose an active branch member with lead.read access."})
                previous_assignee = str(row.assigned_to) if row.assigned_to else None
                row.assigned_to = target_actor
                changed.append("assigned_to")
            if "request_type" in data:
                request_type = str(data["request_type"])
                if request_type not in Lead.RequestType.values:
                    raise ValidationError({"request_type": "Choose a supported request type."})
                row.request_type = request_type
                changed.append("request_type")
            for field, limit in (("contact_name", 200), ("phone", 32), ("requested_service", 160),
                                 ("summary", 4000), ("closure_reason", 240)):
                if field in data:
                    value = str(data[field]).strip()
                    if len(value) > limit:
                        raise ValidationError({field: f"Maximum length is {limit}."})
                    setattr(row, field, value)
                    changed.append(field)
            if "horse_id" in data:
                horse_scope = _scope(request, "registry.read")
                if (horse_scope.organization_id, horse_scope.branch_id) != (scope.organization_id, scope.branch_id):
                    raise PermissionDenied("Lead and horse must use the same authorized branch.")
                row.horse = Horse.objects.filter(pk=data["horse_id"], organization_id=scope.organization_id,
                    branch_id=scope.branch_id, merged_into__isnull=True).first() if data["horse_id"] else None
                if data["horse_id"] and row.horse is None:
                    raise NotFound("Horse is not available in the active branch.")
                changed.append("horse")
            if "status" in data:
                status_value = str(data["status"])
                if status_value not in LEAD_MANUAL_STATUSES:
                    raise ValidationError({"status": "This status is recorded by appointment or visit workflow, or awaits an approved closure rule."})
                status_reason = str(data.get("reason", "")).strip()
                if status_value != old_status and not status_reason:
                    raise ValidationError({"reason": "Enter a reason for every lead status change."})
                if len(status_reason) > 1000:
                    raise ValidationError({"reason": "Maximum length is 1000."})
                closure_reason = str(data.get("closure_reason", row.closure_reason)).strip()
                if status_value in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING,
                                    Lead.Status.ENQUIRY_ANSWERED} and not closure_reason:
                    raise ValidationError({"closure_reason": "Enter a reason when closing a lead."})
                row.status = status_value
                if status_value in {Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING,
                                    Lead.Status.ENQUIRY_ANSWERED}:
                    row.closure_reason = str(data.get("closure_reason", status_reason)).strip()[:240]
                changed.append("status")
            if not changed:
                raise ValidationError({"detail": "Provide at least one field to update."})
            row.version += 1
            row.save()
            LeadActivity.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                lead=row, actor_id=scope.actor_id,
                kind="status_changed" if row.status != old_status else ("assigned" if "assigned_to" in changed else "updated"),
                from_status=old_status if row.status != old_status else "",
                to_status=row.status if row.status != old_status else "",
                details={"changed_fields": changed,
                         "reason": str(data.get("reason", "")).strip() if row.status != old_status else "",
                         "previous_assignee": previous_assignee if "assigned_to" in changed else None,
                         "assigned_to": str(row.assigned_to) if "assigned_to" in changed and row.assigned_to else None,
                         "assignment_reason": str(data.get("assignment_reason", "")).strip() if "assigned_to" in changed else "",
                         "closure_reason": row.closure_reason if row.status in {
                             Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING,
                             Lead.Status.ENQUIRY_ANSWERED} else ""})
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="lead.updated", aggregate_type="lead", aggregate_id=row.id,
                aggregate_version=row.version, correlation_id=row.id,
                details={"changed_fields": changed, "from_status": old_status, "to_status": row.status,
                         "reason": str(data.get("reason", "")).strip() if row.status != old_status else "",
                         "previous_assignee": previous_assignee if "assigned_to" in changed else None,
                         "assigned_to": str(row.assigned_to) if "assigned_to" in changed and row.assigned_to else None,
                         "assignment_reason": str(data.get("assignment_reason", "")).strip() if "assigned_to" in changed else "",
                         "closure_reason": row.closure_reason if row.status in {
                             Lead.Status.CLOSED, Lead.Status.NOT_PROCEEDING,
                             Lead.Status.ENQUIRY_ANSWERED} else ""})
            result = _lead_json(row)
        return Response(result)


class LeadIntakeLinkView(APIView):
    def post(self, request, lead_id):
        scope = _scope(request, "lead.update")
        intake_scope = _scope(request, "reception.read")
        if (intake_scope.organization_id, intake_scope.branch_id) != (scope.organization_id, scope.branch_id):
            raise PermissionDenied("Lead and intake must use the same authorized branch.")
        task_id = _uuid(request.data.get("reception_task_id"), "reception_task_id")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            lead = Lead.objects.select_for_update().filter(id=lead_id,
                organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            task = ReceptionTask.objects.select_for_update().filter(id=task_id,
                organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            if lead is None or task is None:
                raise NotFound("Lead or intake not found in the active branch.")
            if task.lead_id and task.lead_id != lead.id:
                raise ValidationError({"reception_task_id": "This intake is already linked to another lead."})
            if task.lead_id == lead.id:
                return Response({"lead_id": str(lead.id), "reception_task_id": str(task.id), "already_linked": True})
            task.lead = lead
            task.version += 1
            task.save(update_fields=["lead", "version", "updated_at"])
            lead.version += 1
            lead.save(update_fields=["version", "updated_at"])
            LeadActivity.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                lead=lead, actor_id=scope.actor_id, kind="intake_linked", details={"reception_task_id": str(task.id)})
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="lead.intake_linked", aggregate_type="lead", aggregate_id=lead.id,
                aggregate_version=lead.version, correlation_id=lead.id, details={"reception_task_id": str(task.id)})
        return Response({"lead_id": str(lead.id), "reception_task_id": str(task.id)})


class LeadActivityListCreateView(APIView):
    def get(self, request, lead_id):
        scope = _scope(request, "lead.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            lead = Lead.objects.filter(id=lead_id, organization_id=scope.organization_id,
                                       branch_id=scope.branch_id).first()
            if lead is None:
                raise NotFound("Lead not found in the active branch.")
            rows = LeadActivity.objects.filter(lead=lead, organization_id=scope.organization_id,
                branch_id=scope.branch_id).order_by("occurred_at", "id")[:500]
            return Response({"items": [_lead_activity_json(row) for row in rows], "limit": 500})

    def post(self, request, lead_id):
        from django.utils.dateparse import parse_datetime
        scope = _scope(request, "lead.activity.create")
        read_scope = _scope(request, "lead.read")
        if (read_scope.organization_id, read_scope.branch_id) != (scope.organization_id, scope.branch_id):
            raise PermissionDenied("Lead activity and lead must use the same authorized branch.")
        data = request.data
        channel = str(data.get("channel", "")).strip().lower()
        outcome = str(data.get("outcome", "")).strip()
        notes = str(data.get("notes", "")).strip()
        next_action = str(data.get("next_action", "")).strip()
        if channel not in {"phone", "messenger", "sms", "email", "in_person", "other"}:
            raise ValidationError({"channel": "Choose a supported contact channel."})
        if len(outcome) > 80 or len(next_action) > 240 or len(notes) > 4000:
            raise ValidationError({"detail": "A contact attempt field is longer than the supported limit."})
        next_at = None
        if data.get("next_contact_at"):
            next_at = parse_datetime(str(data["next_contact_at"]))
            if next_at is None or next_at.utcoffset() is None:
                raise ValidationError({"next_contact_at": "Use an ISO timestamp with an explicit timezone offset."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            lead = Lead.objects.select_for_update().filter(id=lead_id,
                organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            if lead is None:
                raise NotFound("Lead not found in the active branch.")
            row = LeadActivity.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                lead=lead, actor_id=scope.actor_id, kind="contact_attempt", channel=channel,
                outcome=outcome, notes=notes, next_action=next_action, next_contact_at=next_at)
            lead.version += 1
            lead.save(update_fields=["version", "updated_at"])
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="lead.contact_attempt_recorded", aggregate_type="lead",
                aggregate_id=lead.id, aggregate_version=lead.version, correlation_id=lead.id,
                details={"activity_id": str(row.id), "channel": channel, "outcome": outcome,
                         "next_contact_at": next_at.isoformat() if next_at else None})
            result = _lead_activity_json(row)
        return Response(result, status=201)


class RosterReadView(APIView):
    def get(self, request):
        scope = _scope(request, "roster.read")
        window = read_window(request.query_params)
        scope_filter = {"organization_id": scope.organization_id, "branch_id": scope.branch_id}
        with scoped_atomic(scope.organization_id, scope.branch_id):
            people = list(Practitioner.objects.filter(**scope_filter).order_by("display_name", "id")[:100])
            ids = [person.id for person in people]
            shifts = PractitionerShift.objects.filter(**scope_filter, practitioner_id__in=ids,
                starts_at__lt=window["ends_at"], ends_at__gt=window["starts_at"])
            quals = PractitionerQualification.objects.filter(**scope_filter, practitioner_id__in=ids)
            resources = ScheduleResource.objects.filter(**scope_filter).order_by("name", "id")[:100]
            return Response({"practitioners": [{"id": str(row.id), "display_name": row.display_name,
                "active": row.active} for row in people],
                "shifts": [{"id": str(row.id), "practitioner_id": str(row.practitioner_id),
                    "starts_at": row.starts_at.isoformat(), "ends_at": row.ends_at.isoformat(),
                    "status": row.status, "kind": row.kind} for row in shifts.order_by("starts_at", "id")[:500]],
                "qualifications": [{"practitioner_id": str(row.practitioner_id), "code": row.code,
                    "valid_from": row.valid_from.isoformat(),
                    "valid_until": row.valid_until.isoformat() if row.valid_until else None}
                    for row in quals.order_by("practitioner_id", "code", "id")[:500]],
                "resources": [{"id": str(row.id), "name": row.name, "resource_type": row.resource_type, "active": row.active}
                    for row in resources],
                "limits": {"practitioners": 100, "shifts": 500, "qualifications": 500, "resources": 100},
                "client_rules_pending": True})


class RosterPractitionerCreateView(APIView):
    def post(self, request):
        scope = _scope(request, "roster.manage")
        name = str(request.data.get("display_name", "")).strip()
        if not name or len(name) > 200:
            raise ValidationError({"display_name": "Enter a practitioner name (up to 200 characters)."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            row = Practitioner.objects.create(organization_id=scope.organization_id,
                branch_id=scope.branch_id, created_by=scope.actor_id, display_name=name)
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="roster.practitioner.created", aggregate_type="practitioner",
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id,
                details={"display_name": row.display_name})
        return Response({"id": str(row.id), "display_name": row.display_name, "active": row.active}, status=201)


class RosterResourceCreateView(APIView):
    def post(self, request):
        scope = _scope(request, "roster.manage")
        name = str(request.data.get("name", "")).strip()
        resource_type = str(request.data.get("resource_type", "")).strip()
        if not name or len(name) > 160 or not resource_type or len(resource_type) > 40:
            raise ValidationError({"resource": "Enter a resource name (160 characters max) and type (40 max)."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            row = ScheduleResource.objects.create(organization_id=scope.organization_id,
                branch_id=scope.branch_id, created_by=scope.actor_id, name=name,
                resource_type=resource_type)
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="roster.resource.created", aggregate_type="schedule_resource",
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id,
                details={"name": name, "resource_type": resource_type})
        return Response({"id": str(row.id), "name": row.name, "resource_type": row.resource_type,
                         "active": row.active, "version": row.version}, status=201)


class RosterEntryCreateView(APIView):
    def post(self, request, practitioner_id):
        from django.utils.dateparse import parse_datetime
        scope = _scope(request, "roster.manage")
        kind = str(request.data.get("kind", ""))
        def aware(key):
            value = parse_datetime(str(request.data.get(key, "")))
            if value is None or value.utcoffset() is None:
                raise ValidationError({key: "Use an ISO date and time with a timezone offset."})
            return value
        with scoped_atomic(scope.organization_id, scope.branch_id):
            person = Practitioner.objects.filter(pk=practitioner_id,
                organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            if person is None:
                raise NotFound("Practitioner not found in the active branch.")
            if kind == "qualification":
                code = str(request.data.get("code", "")).strip()
                if not code or len(code) > 80:
                    raise ValidationError({"code": "Enter a qualification code (up to 80 characters)."})
                valid_from = aware("valid_from")
                raw_until = request.data.get("valid_until")
                valid_until = aware("valid_until") if raw_until else None
                if valid_until and valid_until <= valid_from:
                    raise ValidationError({"valid_until": "Must be later than the start."})
                row = PractitionerQualification.objects.create(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, created_by=scope.actor_id, practitioner=person,
                    code=code, valid_from=valid_from, valid_until=valid_until)
                action, kind_name, aggregate = "roster.qualification.created", "qualification", row
                details = {"practitioner_id": str(person.id), "code": code,
                           "valid_from": valid_from.isoformat(),
                           "valid_until": valid_until.isoformat() if valid_until else None}
            elif kind == "shift":
                starts_at, ends_at = aware("starts_at"), aware("ends_at")
                if ends_at <= starts_at:
                    raise ValidationError({"ends_at": "Must be later than the start."})
                shift_kind = str(request.data.get("shift_kind", "CLINIC")).strip().upper()
                if shift_kind not in {"CLINIC", "BREAK", "LEAVE", "ON_CALL", "FIELD_DUTY"}:
                    raise ValidationError({"shift_kind": "Choose clinic, break, leave, on-call or field duty."})
                row = PractitionerShift.objects.create(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, created_by=scope.actor_id, practitioner=person,
                    starts_at=starts_at, ends_at=ends_at, kind=shift_kind)
                action, kind_name, aggregate = "roster.shift.created", "shift", row
                details = {"practitioner_id": str(person.id), "kind": shift_kind, "starts_at": starts_at.isoformat(),
                           "ends_at": ends_at.isoformat()}
            else:
                raise ValidationError({"kind": "Choose qualification or shift."})
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action=action, aggregate_type=f"practitioner_{kind_name}",
                aggregate_id=aggregate.id, aggregate_version=aggregate.version,
                correlation_id=aggregate.id, details=details)
            impacted_appointments = []
            if kind == "shift":
                candidates = Appointment.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id,
                    status__in=[Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED,
                        Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS],
                    starts_at__lt=ends_at, ends_at__gt=starts_at).select_related("practitioner").order_by("starts_at", "id")[:200]
                impacted_appointments = [item for item in candidates if item.practitioner_id == person.id
                    or str(person.id) in {str(value) for value in (item.supporting_staff_ids or [])}][:100]
            elif kind == "qualification":
                candidates = Appointment.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, practitioner=person,
                    status__in=[Appointment.Status.REQUESTED, Appointment.Status.CONFIRMED,
                        Appointment.Status.ARRIVED, Appointment.Status.IN_PROGRESS],
                    starts_at__gte=valid_from)
                if valid_until:
                    candidates = candidates.filter(ends_at__lte=valid_until)
                service_rules = list(AppointmentService.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, active=True).only("code", "qualification_codes"))
                for appointment in candidates.order_by("starts_at", "id")[:200]:
                    service_codes = appointment.service_codes or [appointment.service_code]
                    if any(rule.code in service_codes and code in (rule.qualification_codes or []) for rule in service_rules):
                        impacted_appointments.append(appointment)
        return Response({"id": str(row.id), "practitioner_id": str(person.id), "kind": kind,
                         "details": details, "impacted_appointments": [{"id": str(item.id),
                            "reference_number": f"APT-{item.id.hex[:12].upper()}", "status": item.status,
                            "starts_at": item.starts_at.isoformat(), "ends_at": item.ends_at.isoformat()}
                            for item in impacted_appointments]}, status=201)
