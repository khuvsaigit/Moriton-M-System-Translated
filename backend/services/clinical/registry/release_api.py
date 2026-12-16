"""Scoped R1-R3 wiring that does not assume client-specific business policies."""
from django.conf import settings
from django.db import IntegrityError
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .api import _appointment_json, _horse_json, _scope, _task_json, _uuid, _version, _visit_json, normalize_mongolian_phone
from .errors import api_error
from .models import (
    Appointment, AuditEvent, BranchProfile, Contact, Horse, HorsePartyRole,
    Lead, LeadActivity, Practitioner, PractitionerQualification, PractitionerShift,
    ReceptionTask, ScheduleResource, ServiceMembership,
)
from .security import scoped_atomic
from .workflows import (
    DuplicateIdentity, create_contact, create_horse, create_manual_reception_task,
    create_visit, set_horse_party_role, transition_reception_task,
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


def branch_json(row):
    return {"id": str(row.id), "branch_id": str(row.branch_id), "display_name": row.display_name,
            "code": row.code, "version": row.version}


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
            row.version += 1
            row.save(update_fields=["display_name", "code", "version", "updated_at"])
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
    role = serializers.ChoiceField(choices=["owner", "representative", "payer"])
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
    """Atomically create a horse, reviewed party links, reception task and visit."""
    required_permissions = (
        "contact.read", "party.create",
        "reception.create", "reception.link", "visit.create",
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
                visit = create_visit(
                    organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, horse_id=horse.id, reception_task_id=task.id,
                )
                task.refresh_from_db()
                return Response({"horse": _horse_json(horse), "parties": party_results,
                                 "reception_task": _task_json(task), "visit": _visit_json(visit)}, status=201)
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
    role = serializers.ChoiceField(choices=["owner", "representative", "payer"])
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
            return Response({"items": [_appointment_json(row) for row in rows.order_by("starts_at", "id")[:200]],
                             "limit": 200})


LEAD_STATUSES = {value for value, _label in Lead.Status.choices}
LEAD_MANUAL_STATUSES = {
    Lead.Status.NEW, Lead.Status.UNDER_REVIEW, Lead.Status.CONTACT_ATTEMPTED,
    Lead.Status.CONTACTED, Lead.Status.APPOINTMENT_REQUIRED, Lead.Status.FOLLOW_UP_REQUIRED,
    Lead.Status.ENQUIRY_ANSWERED, Lead.Status.UNABLE_TO_CONTACT,
    Lead.Status.NOT_PROCEEDING, Lead.Status.REFERRED, Lead.Status.CLOSED,
}


def _lead_json(row):
    latest_contact = row.activities.filter(kind="contact_attempt").order_by("-occurred_at", "-id").first()
    intake_rows = list(row.reception_tasks.order_by("created_at", "id"))
    appointments = list(row.appointments.order_by("starts_at", "id"))
    now = timezone.now()
    return {
        "id": str(row.id), "source": row.source, "request_type": row.request_type, "status": row.status,
        "contact_name": row.contact_name, "phone": row.phone,
        "requested_service": row.requested_service, "summary": row.summary,
        "requested_at": row.requested_at.isoformat() if row.requested_at else None,
        "horse_id": str(row.horse_id) if row.horse_id else None,
        "assigned_to": str(row.assigned_to) if row.assigned_to else None,
        "closure_reason": row.closure_reason, "version": row.version,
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
    return {
        "id": str(row.id), "kind": row.kind, "channel": row.channel,
        "outcome": row.outcome, "notes": row.notes, "next_action": row.next_action,
        "next_contact_at": row.next_contact_at.isoformat() if row.next_contact_at else None,
        "from_status": row.from_status, "to_status": row.to_status,
        "details": row.details, "actor_id": str(row.actor_id) if row.actor_id else None,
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
                latest_contact = LeadActivity.objects.filter(lead_id=OuterRef("pk"), kind="contact_attempt").order_by("-occurred_at", "-id")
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
                unique.setdefault(str(row.actor_id), {"actor_id": str(row.actor_id), "roles": []})["roles"].append(row.role)
        return Response({"items": list(unique.values())})


class LeadUpdateView(APIView):
    def patch(self, request, lead_id):
        scope = _scope(request, "lead.update")
        data = request.data
        allowed = {"status", "contact_name", "phone", "requested_service", "summary", "horse_id", "closure_reason", "request_type", "assigned_to"}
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
                if target_actor:
                    membership = ServiceMembership.objects.filter(
                        organization_id=scope.organization_id, branch_id=scope.branch_id,
                        actor_id=target_actor, active=True,
                    ).filter(Q(valid_until__isnull=True) | Q(valid_until__gt=timezone.now())).first()
                    if membership is None or "lead.read" not in (membership.permissions or []):
                        raise ValidationError({"assigned_to": "Choose an active branch member with lead.read access."})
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
                closure_reason = str(data.get("closure_reason", row.closure_reason)).strip()
                if status_value == Lead.Status.CLOSED and not closure_reason:
                    raise ValidationError({"closure_reason": "Enter a reason when closing a lead."})
                row.status = status_value
                changed.append("status")
            if not changed:
                raise ValidationError({"detail": "Provide at least one field to update."})
            row.version += 1
            row.save()
            LeadActivity.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                lead=row, actor_id=scope.actor_id,
                kind="assigned" if "assigned_to" in changed else ("status_changed" if row.status != old_status else "updated"),
                from_status=old_status if row.status != old_status else "",
                to_status=row.status if row.status != old_status else "",
                details={"changed_fields": changed})
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="lead.updated", aggregate_type="lead", aggregate_id=row.id,
                aggregate_version=row.version, correlation_id=row.id,
                details={"changed_fields": changed, "from_status": old_status, "to_status": row.status})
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
                    "status": row.status} for row in shifts.order_by("starts_at", "id")[:500]],
                "qualifications": [{"practitioner_id": str(row.practitioner_id), "code": row.code,
                    "valid_from": row.valid_from.isoformat(),
                    "valid_until": row.valid_until.isoformat() if row.valid_until else None}
                    for row in quals.order_by("practitioner_id", "code", "id")[:500]],
                "resources": [{"id": str(row.id), "name": row.name, "active": row.active}
                    for row in resources],
                "limits": {"practitioners": 100, "shifts": 500, "qualifications": 500, "resources": 100},
                "client_rules_pending": True})


class RosterPractitionerCreateView(APIView):
    def post(self, request):
        scope = _scope(request, "roster.manage")
        require_local_prototype()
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


class RosterEntryCreateView(APIView):
    def post(self, request, practitioner_id):
        from django.utils.dateparse import parse_datetime
        scope = _scope(request, "roster.manage")
        require_local_prototype()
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
                row = PractitionerShift.objects.create(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, created_by=scope.actor_id, practitioner=person,
                    starts_at=starts_at, ends_at=ends_at)
                action, kind_name, aggregate = "roster.shift.created", "shift", row
                details = {"practitioner_id": str(person.id), "starts_at": starts_at.isoformat(),
                           "ends_at": ends_at.isoformat()}
            else:
                raise ValidationError({"kind": "Choose qualification or shift."})
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action=action, aggregate_type=f"practitioner_{kind_name}",
                aggregate_id=aggregate.id, aggregate_version=aggregate.version,
                correlation_id=aggregate.id, details=details)
        return Response({"id": str(row.id), "practitioner_id": str(person.id), "kind": kind,
                         "details": details}, status=201)
