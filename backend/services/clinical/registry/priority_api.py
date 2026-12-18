"""Branch-scoped inpatient assessment and veterinarian priority review API."""
from datetime import datetime, timedelta
from uuid import uuid4
from django.conf import settings
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .api import _scope, _uuid
from .clinical_priority import DAILY_FIELDS, PRIORITY_ORDER, recommend_priority, validate_assessment_payload
from .models import (
    AuditEvent, BranchProfile, Horse, InpatientAssessment, InpatientEpisode,
    InpatientPriorityReview, InpatientPriorityList, Practitioner, PractitionerQualification,
    PractitionerShift, Appointment, OutboxEvent, Visit,
)
from .security import scoped_atomic


PRIORITY_VALUES = set(PRIORITY_ORDER)
COMMERCIAL_FLAGS = {"PUREBRED", "RACEHORSE", "VIP_OWNER"}
MIN_DOWNGRADE_STABILITY_DAYS = 7  # lower end of Moriton's 7–10 day range; approval is still mandatory


def _latest_review(assessment):
    return assessment.reviews.order_by("-reviewed_at", "-created_at").first()


def _assessment_json(row):
    review = _latest_review(row)
    return {
        "id": str(row.id), "episode_id": str(row.episode_id), "assessed_at": row.assessed_at.isoformat(),
        "assessment_date": row.assessment_date.isoformat(), "clinical_data": row.clinical_data,
        "recommended_priority": row.recommended_priority, "recommendation_reasons": row.recommendation_reasons,
        "review_required": row.review_required, "rule_version": row.rule_version, "version": row.version,
        "confirmed_priority": review.priority if review else None,
        "reviewed_by": str(review.reviewed_by) if review else None,
        "reviewed_at": review.reviewed_at.isoformat() if review else None,
        "override_reason": review.reason if review else "",
    }


def _episode_json(row):
    assessment = row.assessments.order_by("-assessed_at", "-created_at").first()
    review = _latest_review(assessment) if assessment else None
    current_priority = review.priority if review else assessment.recommended_priority if assessment else None
    return {
        "id": str(row.id), "horse_id": str(row.horse_id), "horse_name": row.horse.name,
        "horse_tamga": row.horse.tamga, "visit_id": str(row.visit_id) if row.visit_id else None,
        "status": row.status, "admitted_at": row.admitted_at.isoformat(),
        "primary_practitioner_id": str(row.primary_practitioner_id) if row.primary_practitioner_id else None,
        "location": row.location, "commercial_flags": row.commercial_flags,
        "stable_since": row.stable_since.isoformat() if row.stable_since else None,
        "priority": current_priority, "priority_is_confirmed": bool(review),
        "latest_assessment": _assessment_json(assessment) if assessment else None,
        "version": row.version,
    }


def _priority_list_json(row):
    return {"id": str(row.id), "service_date": row.service_date.isoformat(),
            "assessment_date": row.assessment_date.isoformat(), "revision": row.revision,
            "status": row.status, "items": row.items, "blockers": row.blockers,
            "version": row.version,
            "generated_at": row.generated_at.isoformat(), "generated_by": str(row.generated_by),
            "approved_at": row.approved_at.isoformat() if row.approved_at else None,
            "approved_by": str(row.approved_by) if row.approved_by else None,
            "published_at": row.published_at.isoformat() if row.published_at else None}


def _queue_notification_intent(scope, *, message_type, aggregate_id, aggregate_version, correlation_id, payload):
    event_id = uuid4()
    OutboxEvent.objects.create(id=event_id, organization_id=scope.organization_id,
        branch_id=scope.branch_id, message_type=message_type, aggregate_id=aggregate_id,
        aggregate_version=aggregate_version, correlation_id=correlation_id,
        payload={"schema_version": 1, "message_id": str(event_id), "message_type": message_type,
            "producer": "clinical", "destination": "clinical-notifications",
            "organization_id": str(scope.organization_id), "branch_id": str(scope.branch_id),
            "aggregate_id": str(aggregate_id), "aggregate_version": aggregate_version,
            "correlation_id": str(correlation_id), "occurred_at": timezone.now().isoformat(),
            "payload": {**payload, "delivery_status": "awaiting_notification_transport_configuration"}})


def _build_priority_list(scope, assessment_date, service_date):
    episodes = list(InpatientEpisode.objects.select_related("horse").filter(
        organization_id=scope.organization_id, branch_id=scope.branch_id,
        status=InpatientEpisode.Status.ACTIVE).order_by("admitted_at", "id"))
    items, blockers = [], []
    for episode in episodes:
        assessment = episode.assessments.filter(assessment_date=assessment_date).order_by("-assessed_at", "-created_at").first()
        if not assessment:
            blockers.append({"episode_id": str(episode.id), "horse_name": episode.horse.name, "issue": "MISSING_DAILY_ASSESSMENT"})
            continue
        review = _latest_review(assessment)
        if not review:
            blockers.append({"episode_id": str(episode.id), "horse_name": episode.horse.name, "issue": "AWAITING_VETERINARIAN_REVIEW"})
        clinical = assessment.clinical_data.get("rule_inputs", {})
        items.append({"episode_id": str(episode.id), "horse_id": str(episode.horse_id),
            "horse_name": episode.horse.name, "location": episode.location,
            "priority": review.priority if review else assessment.recommended_priority,
            "priority_confirmed": bool(review), "assessment_id": str(assessment.id),
            "admitted_at": episode.admitted_at.isoformat(),
            "deterioration": bool(clinical.get("deterioration") or clinical.get("deteriorating") or any(
                clinical.get(key) is True for key in ("sudden_fever", "sudden_temperature_change", "increased_respiratory_rate",
                    "increased_heart_rate", "irregular_heart_rhythm", "reduced_appetite", "dehydration",
                    "increased_discomfort", "reduced_movement"))),
            "surgery_required_tomorrow": bool(clinical.get("surgery_required_tomorrow") or clinical.get("surgery_tomorrow")),
            "transport_duration_minutes": clinical.get("transport_duration_minutes"),
            "pain_severity": clinical.get("pain_severity"),
            "tie_break_note": "Equal-priority transport duration and pain severity require human judgment; no direction or scale was specified."})
    # Documented order: priority, deterioration, surgery required tomorrow, waiting time.
    # Transport/pain are exposed for clinical tie-break because their ordering rule is unspecified.
    items.sort(key=lambda x: (PRIORITY_ORDER.get(x["priority"], 5), not x["deterioration"],
                            not x["surgery_required_tomorrow"], x["admitted_at"], x["horse_name"].casefold()))
    revision = (InpatientPriorityList.objects.filter(organization_id=scope.organization_id,
        branch_id=scope.branch_id, service_date=service_date).order_by("-revision").values_list("revision", flat=True).first() or 0) + 1
    return InpatientPriorityList.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
        created_by=scope.actor_id, service_date=service_date, assessment_date=assessment_date,
        revision=revision, status=InpatientPriorityList.Status.LOCKED if blockers else InpatientPriorityList.Status.PENDING_REVIEW,
        items=items, blockers=blockers, generated_at=timezone.now(), generated_by=scope.actor_id)


class InpatientPriorityListView(APIView):
    def get(self, request):
        scope = _scope(request, "inpatient.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            rows = InpatientPriorityList.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id).order_by("-service_date", "-revision")[:30]
            return Response({"items": [_priority_list_json(row) for row in rows],
                "assessment_deadline_local": getattr(settings, "INPATIENT_ASSESSMENT_DEADLINE", "18:00"),
                "generation_time_local": getattr(settings, "INPATIENT_PRIORITY_LIST_TIME", "18:30")})

    def post(self, request):
        scope = _scope(request, "inpatient.priority_list.generate")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            branch = BranchProfile.objects.filter(organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            zone = ZoneInfo(branch.timezone_name if branch else "Asia/Ulaanbaatar")
            today = timezone.now().astimezone(zone).date()
            try:
                service_date = datetime.fromisoformat(str(request.data.get("service_date"))).date() if request.data.get("service_date") else today + timedelta(days=1)
            except ValueError as exc:
                raise ValidationError({"service_date": "Use YYYY-MM-DD."}) from exc
            assessment_date = service_date - timedelta(days=1)
            row = _build_priority_list(scope, assessment_date, service_date)
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="inpatient.priority_list.generated", aggregate_type="inpatient_priority_list",
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id,
                details={"revision": row.revision, "status": row.status, "blocker_count": len(row.blockers),
                         "service_date": service_date.isoformat(), "assessment_date": assessment_date.isoformat()})
            return Response(_priority_list_json(row), status=201)


class InpatientPriorityListActionView(APIView):
    def post(self, request, list_id):
        action = request.data.get("action")
        permission = {"approve": "inpatient.priority_list.approve", "publish": "inpatient.priority_list.publish"}.get(action)
        if not permission:
            raise ValidationError({"action": "Use approve or publish."})
        scope = _scope(request, permission)
        expected_version = request.data.get("expected_version")
        if type(expected_version) is not int or expected_version < 1:
            raise ValidationError({"expected_version": "A positive integer is required."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            row = InpatientPriorityList.objects.select_for_update().filter(pk=list_id,
                organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            if row is None:
                raise NotFound("Priority list not found.")
            if row.version != expected_version:
                raise ValidationError({"expected_version": "List version conflict; refresh and retry."})
            if row.status == InpatientPriorityList.Status.LOCKED:
                raise ValidationError({"status": "Resolve every blocker and generate a new revision before approval."})
            if action == "approve":
                if row.status != InpatientPriorityList.Status.PENDING_REVIEW:
                    raise ValidationError({"status": "Only a pending-review list can be approved."})
                row.status = InpatientPriorityList.Status.APPROVED
                row.approved_at = timezone.now(); row.approved_by = scope.actor_id
                fields = ["status", "approved_at", "approved_by", "updated_at"]
            else:
                if row.status != InpatientPriorityList.Status.APPROVED:
                    raise ValidationError({"status": "Approve the list before publishing."})
                row.status = InpatientPriorityList.Status.PUBLISHED; row.published_at = timezone.now()
                fields = ["status", "published_at", "updated_at"]
                _queue_notification_intent(scope, message_type="clinical.inpatient_priority_list.notification_intent",
                    aggregate_id=row.id, aggregate_version=row.version + 1, correlation_id=row.id,
                    payload={"list_id": str(row.id), "recipient_roles": ["CHIEF_VETERINARIAN", "HEAD_OF_CLINICAL_SERVICES", "SENIOR_VETERINARIAN", "VETERINARIAN"],
                             "service_date": row.service_date.isoformat()})
            row.version += 1; row.save(update_fields=fields + ["version"])
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action=f"inpatient.priority_list.{action}d" if action == "approve" else "inpatient.priority_list.published",
                aggregate_type="inpatient_priority_list", aggregate_id=row.id, aggregate_version=row.version,
                correlation_id=row.id, details={"revision": row.revision, "notification_queued": action == "publish"})
            return Response(_priority_list_json(row))


class InpatientAssignmentSuggestionsView(APIView):
    def get(self, request, episode_id):
        scope = _scope(request, "inpatient.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            episode = InpatientEpisode.objects.filter(pk=episode_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, status=InpatientEpisode.Status.ACTIVE).first()
            if episode is None:
                raise NotFound("Active inpatient episode not found.")
            now = timezone.now()
            shifts = PractitionerShift.objects.filter(organization_id=scope.organization_id, branch_id=scope.branch_id,
                status="SCHEDULED", starts_at__lte=now, ends_at__gt=now, practitioner__active=True).select_related("practitioner")
            configured = getattr(settings, "INPATIENT_REQUIRED_QUALIFICATION_CODES", "")
            required_codes = {x.strip() for x in configured.split(",") if x.strip()} if isinstance(configured, str) else set(configured)
            result = []
            for shift in shifts:
                qualification_codes = set(PractitionerQualification.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, practitioner=shift.practitioner, valid_from__lte=now)
                    .filter(models_q_valid(now)).values_list("code", flat=True))
                missing = sorted(required_codes - qualification_codes)
                active_count = InpatientEpisode.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, status="ACTIVE", primary_practitioner_id=shift.practitioner_id).count()
                appointment_count = Appointment.objects.filter(organization_id=scope.organization_id, branch_id=scope.branch_id,
                    practitioner=shift.practitioner, starts_at__gte=now, status__in=["REQUESTED", "CONFIRMED"]).count()
                result.append({"practitioner_id": str(shift.practitioner_id), "display_name": shift.practitioner.display_name,
                    "shift_ends_at": shift.ends_at.isoformat(), "qualification_codes": sorted(qualification_codes),
                    "missing_required_qualifications": missing, "active_inpatient_count": active_count,
                    "upcoming_appointment_count": appointment_count, "continuity_match": episode.primary_practitioner_id == shift.practitioner_id,
                    "eligible": not missing})
            result.sort(key=lambda x: (not x["eligible"], not x["continuity_match"], x["active_inpatient_count"], x["upcoming_appointment_count"], x["display_name"].casefold()))
            return Response({"items": result, "required_qualification_codes": sorted(required_codes),
                "qualification_configuration": "configured" if required_codes else "not configured; no qualification filter applied",
                "workload_score": "active inpatient count first, then upcoming appointment count"})


def models_q_valid(now):
    from django.db.models import Q
    return Q(valid_until__isnull=True) | Q(valid_until__gt=now)


class InpatientAssignmentView(APIView):
    def post(self, request, episode_id):
        scope = _scope(request, "inpatient.assignment.manage")
        practitioner_id = _uuid(request.data.get("practitioner_id"), "practitioner_id")
        reason = str(request.data.get("reason", "")).strip()
        expected = request.data.get("expected_version")
        if type(expected) is not int or expected < 1:
            raise ValidationError({"expected_version": "A positive integer is required."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            episode = InpatientEpisode.objects.select_for_update().filter(pk=episode_id,
                organization_id=scope.organization_id, branch_id=scope.branch_id, status="ACTIVE").first()
            if episode is None: raise NotFound("Active inpatient episode not found.")
            if episode.version != expected: raise ValidationError({"expected_version": "Episode version conflict; refresh and retry."})
            practitioner = Practitioner.objects.filter(pk=practitioner_id, organization_id=scope.organization_id,
                branch_id=scope.branch_id, active=True).first()
            now = timezone.now()
            if practitioner is None or not PractitionerShift.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, practitioner=practitioner, status="SCHEDULED", starts_at__lte=now, ends_at__gt=now).exists():
                raise ValidationError({"practitioner_id": "Choose an active practitioner currently on shift."})
            configured = getattr(settings, "INPATIENT_REQUIRED_QUALIFICATION_CODES", "")
            required_codes = {x.strip() for x in configured.split(",") if x.strip()} if isinstance(configured, str) else set(configured)
            qualifications = set(PractitionerQualification.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id, practitioner=practitioner, valid_from__lte=now)
                .filter(models_q_valid(now)).values_list("code", flat=True))
            missing = required_codes - qualifications
            if missing:
                raise ValidationError({"practitioner_id": "Practitioner lacks required qualifications: " + ", ".join(sorted(missing))})
            previous_practitioner_id = episode.primary_practitioner_id
            episode.primary_practitioner_id = practitioner.id; episode.version += 1
            episode.save(update_fields=["primary_practitioner_id", "version", "updated_at"])
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="inpatient.practitioner.assigned", aggregate_type="inpatient_episode",
                aggregate_id=episode.id, aggregate_version=episode.version, correlation_id=episode.id,
                details={"practitioner_id": str(practitioner.id), "previous_practitioner_id": str(previous_practitioner_id) if previous_practitioner_id else None,
                         "reason": reason})
            return Response(_episode_json(episode))


class InpatientEpisodeListCreateView(APIView):
    def get(self, request):
        scope = _scope(request, "inpatient.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            rows = list(InpatientEpisode.objects.select_related("horse").filter(
                organization_id=scope.organization_id, branch_id=scope.branch_id,
                status=InpatientEpisode.Status.ACTIVE,
            ).order_by("admitted_at", "id"))
            items = [_episode_json(row) for row in rows]
            items.sort(key=lambda item: (PRIORITY_ORDER.get(item["priority"], 5), item["admitted_at"]))
            return Response({"items": items,
                             "priority_order": ["P1", "P2", "P3", "P4"],
                             "note": "Priority is advisory until confirmed by an authorized veterinarian."})

    def post(self, request):
        scope = _scope(request, "inpatient.manage")
        horse_id = _uuid(request.data.get("horse_id"), "horse_id")
        visit_id = _uuid(request.data["visit_id"], "visit_id") if request.data.get("visit_id") else None
        raw = request.data.get("admitted_at")
        try:
            admitted_at = timezone.now() if raw in (None, "") else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationError({"admitted_at": "Use an ISO date/time with an explicit timezone offset."}) from exc
        if timezone.is_naive(admitted_at):
            raise ValidationError({"admitted_at": "Include a timezone offset."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            horse = Horse.objects.select_for_update().filter(pk=horse_id, organization_id=scope.organization_id,
                                        branch_id=scope.branch_id, merged_into__isnull=True).first()
            if horse is None:
                raise NotFound("Horse not found in the active branch.")
            visit = None
            if visit_id:
                visit = Visit.objects.filter(pk=visit_id, horse=horse,
                    organization_id=scope.organization_id, branch_id=scope.branch_id).first()
                if visit is None:
                    raise ValidationError({"visit_id": "Choose a visit for this horse in the active branch."})
            if InpatientEpisode.objects.filter(organization_id=scope.organization_id,
                    branch_id=scope.branch_id, horse=horse, status=InpatientEpisode.Status.ACTIVE).exists():
                raise ValidationError({"horse_id": "This horse already has an active inpatient episode."})
            try:
                with transaction.atomic():
                    row = InpatientEpisode.objects.create(organization_id=scope.organization_id,
                        branch_id=scope.branch_id, created_by=scope.actor_id, horse=horse, visit=visit,
                        admitted_at=admitted_at, location=str(request.data.get("location", ""))[:120],
                        primary_practitioner_id=_uuid(request.data["primary_practitioner_id"], "primary_practitioner_id")
                            if request.data.get("primary_practitioner_id") else None)
            except IntegrityError as exc:
                raise ValidationError({"horse_id": "This horse already has an active inpatient episode."}) from exc
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="inpatient.episode.admitted", aggregate_type="inpatient_episode",
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id,
                details={"horse_id": str(horse.id), "visit_id": str(visit.id) if visit else None,
                         "admitted_at": admitted_at.isoformat()})
            return Response(_episode_json(row), status=201)


class InpatientEpisodeActionsView(APIView):
    def post(self, request, episode_id):
        action = request.data.get("action")
        if action == "commercial_flags":
            # The identity provider must map this permission only to the Chief Veterinarian role.
            if "inpatient.flags.chief_veterinarian" in getattr(getattr(request, "moriton_scope", None), "permissions", ()):
                scope = _scope(request, "inpatient.flags.chief_veterinarian")
            else:
                scope = _scope(request, "inpatient.flags.manage")
        else:
            scope = _scope(request, "inpatient.manage")
        expected_version = request.data.get("expected_version")
        if type(expected_version) is not int or expected_version < 1:
            raise ValidationError({"expected_version": "A positive integer is required."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            row = InpatientEpisode.objects.select_for_update().select_related("horse").filter(
                pk=episode_id, organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            if row is None:
                raise NotFound("Inpatient episode not found.")
            if row.version != expected_version:
                raise ValidationError({"expected_version": "Episode version conflict; refresh and retry."})
            if action == "discharge":
                if row.status != InpatientEpisode.Status.ACTIVE:
                    raise ValidationError({"action": "Only an active inpatient episode can be discharged."})
                row.status = InpatientEpisode.Status.DISCHARGED
                row.discharged_at = timezone.now()
                row.version += 1
                row.save(update_fields=["status", "discharged_at", "version", "updated_at"])
                audit_action = "inpatient.episode.discharged"
                details = {"discharged_at": row.discharged_at.isoformat()}
            elif action == "commercial_flags":
                flags = request.data.get("flags")
                if not isinstance(flags, list) or any(not isinstance(flag, str) or flag not in COMMERCIAL_FLAGS for flag in flags):
                    raise ValidationError({"flags": "Use only PUREBRED, RACEHORSE, and VIP_OWNER flags."})
                before = list(row.commercial_flags or [])
                row.commercial_flags = sorted(set(flags))
                row.version += 1
                row.save(update_fields=["commercial_flags", "version", "updated_at"])
                audit_action = "inpatient.commercial_flags.updated"
                details = {"before": before, "after": row.commercial_flags,
                           "notification_intent": "Notify Chief Veterinarian and Head of Clinical Services; delivery needs configured recipients."}
                if before != row.commercial_flags:
                    _queue_notification_intent(scope, message_type="clinical.inpatient_commercial_flags.notification_intent",
                        aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id,
                        payload={"episode_id": str(row.id), "recipient_roles": ["CHIEF_VETERINARIAN", "HEAD_OF_CLINICAL_SERVICES"],
                                 "flags": row.commercial_flags})
            else:
                raise ValidationError({"action": "Use discharge or commercial_flags."})
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action=audit_action, aggregate_type="inpatient_episode",
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id, details=details)
            return Response(_episode_json(row))


class InpatientAssessmentListCreateView(APIView):
    def get(self, request, episode_id):
        scope = _scope(request, "inpatient.read")
        with scoped_atomic(scope.organization_id, scope.branch_id):
            if not InpatientEpisode.objects.filter(pk=episode_id, organization_id=scope.organization_id,
                    branch_id=scope.branch_id).exists():
                raise NotFound("Inpatient episode not found.")
            rows = InpatientAssessment.objects.filter(episode_id=episode_id,
                organization_id=scope.organization_id, branch_id=scope.branch_id).order_by("-assessed_at", "-created_at")[:100]
            return Response({"items": [_assessment_json(row) for row in rows], "mandatory_daily_fields": list(DAILY_FIELDS)})

    def post(self, request, episode_id):
        scope = _scope(request, "inpatient.assessment.create")
        try:
            daily_fields, rule_inputs = validate_assessment_payload(request.data.get("clinical_data"))
        except ValueError as exc:
            raise ValidationError({"clinical_data": str(exc)}) from exc
        recommendation, reasons = recommend_priority(rule_inputs)
        with scoped_atomic(scope.organization_id, scope.branch_id):
            episode = InpatientEpisode.objects.select_for_update().select_related("horse").filter(
                pk=episode_id, organization_id=scope.organization_id, branch_id=scope.branch_id,
                status=InpatientEpisode.Status.ACTIVE).first()
            if episode is None:
                raise NotFound("Active inpatient episode not found.")
            branch = BranchProfile.objects.filter(organization_id=scope.organization_id,
                branch_id=scope.branch_id).first()
            zone = ZoneInfo(branch.timezone_name if branch else "Asia/Ulaanbaatar")
            assessed_at = timezone.now()
            local_date = assessed_at.astimezone(zone).date()
            stored_data = {"daily_fields": daily_fields, "rule_inputs": rule_inputs}
            row = InpatientAssessment.objects.create(organization_id=scope.organization_id,
                branch_id=scope.branch_id, created_by=scope.actor_id, episode=episode,
                assessed_at=assessed_at, assessment_date=local_date, clinical_data=stored_data,
                recommended_priority=recommendation, recommendation_reasons=reasons)
            stable = rule_inputs.get("clinically_stable") is True
            prior = episode.assessments.exclude(pk=row.pk).order_by("-assessed_at", "-created_at").first()
            if stable:
                if not prior or prior.clinical_data.get("rule_inputs", {}).get("clinically_stable") is not True:
                    episode.stable_since = assessed_at
            else:
                episode.stable_since = None
            episode.version += 1
            episode.save(update_fields=["stable_since", "version", "updated_at"])
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="inpatient.assessment.recorded", aggregate_type="inpatient_assessment",
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=episode.id,
                details={"episode_id": str(episode.id), "horse_id": str(episode.horse_id),
                         "assessment_date": local_date.isoformat(), "recommended_priority": recommendation,
                         "recommendation_reasons": reasons, "review_required": True})
            # P1 alert intent is audited. Actual delivery depends on Moriton's named recipients/channel setup.
            if recommendation == "P1":
                AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                    actor_id=scope.actor_id, action="inpatient.priority.p1_alert_intent", aggregate_type="inpatient_assessment",
                    aggregate_id=row.id, aggregate_version=row.version, correlation_id=episode.id,
                    details={"recipient_roles": ["CHIEF_VETERINARIAN", "HEAD_OF_CLINICAL_SERVICES", "SENIOR_VETERINARIAN"],
                             "delivery": "pending recipient and channel configuration"})
                _queue_notification_intent(scope, message_type="clinical.inpatient_p1.notification_intent",
                    aggregate_id=row.id, aggregate_version=row.version, correlation_id=episode.id,
                    payload={"episode_id": str(episode.id), "assessment_id": str(row.id), "priority": "P1",
                        "recipient_roles": ["CHIEF_VETERINARIAN", "HEAD_OF_CLINICAL_SERVICES", "SENIOR_VETERINARIAN"]})
            return Response(_assessment_json(row), status=201)


class InpatientPriorityReviewView(APIView):
    def post(self, request, assessment_id):
        scope = _scope(request, "inpatient.priority.review")
        priority = request.data.get("priority")
        reason = str(request.data.get("reason", "")).strip()
        if not isinstance(priority, str) or priority not in PRIORITY_VALUES:
            raise ValidationError({"priority": "Choose P1, P2, P3, or P4."})
        with scoped_atomic(scope.organization_id, scope.branch_id):
            assessment = InpatientAssessment.objects.select_for_update().select_related("episode").filter(
                pk=assessment_id, organization_id=scope.organization_id, branch_id=scope.branch_id).first()
            if assessment is None:
                raise NotFound("Assessment not found.")
            episode = InpatientEpisode.objects.select_for_update().get(pk=assessment.episode_id,
                organization_id=scope.organization_id, branch_id=scope.branch_id)
            latest_assessment = episode.assessments.order_by("-assessed_at", "-created_at").first()
            if latest_assessment is None or latest_assessment.id != assessment.id:
                raise ValidationError({"assessment_id": "Only the latest assessment can receive a priority decision."})
            previous_assessment = episode.assessments.exclude(pk=assessment.pk).order_by("-assessed_at", "-created_at").first()
            previous_review = _latest_review(previous_assessment) if previous_assessment else None
            previous_priority = previous_review.priority if previous_review else previous_assessment.recommended_priority if previous_assessment else None
            baseline_priority = min(
                [value for value in (previous_priority, assessment.recommended_priority) if value in PRIORITY_VALUES],
                key=lambda value: PRIORITY_ORDER[value],
            )
            if priority != assessment.recommended_priority and not reason:
                raise ValidationError({"reason": "A reason is required when the veterinarian changes the recommendation."})
            is_downgrade = PRIORITY_ORDER[priority] > PRIORITY_ORDER[baseline_priority]
            if is_downgrade and not scope.permissions.intersection({"inpatient.priority.downgrade", "inpatient.priority.downgrade.approve"}):
                raise PermissionDenied("Downgrading requires the configured senior-clinician approval permission.")
            if is_downgrade and baseline_priority in {"P1", "P2"}:
                since = episode.stable_since
                if not since or timezone.now() - since < timedelta(days=MIN_DOWNGRADE_STABILITY_DAYS):
                    raise ValidationError({"priority": f"A P1/P2 downgrade requires at least {MIN_DOWNGRADE_STABILITY_DAYS} days of recorded stability."})
            review = InpatientPriorityReview.objects.create(organization_id=scope.organization_id,
                branch_id=scope.branch_id, created_by=scope.actor_id, assessment=assessment,
                priority=priority, reason=reason, reviewed_at=timezone.now(), reviewed_by=scope.actor_id)
            episode.version += 1
            episode.save(update_fields=["version", "updated_at"])
            AuditEvent.objects.create(organization_id=scope.organization_id, branch_id=scope.branch_id,
                actor_id=scope.actor_id, action="inpatient.priority.reviewed", aggregate_type="inpatient_assessment",
                aggregate_id=assessment.id, aggregate_version=episode.version, correlation_id=episode.id,
                details={"recommendation": assessment.recommended_priority, "confirmed_priority": priority,
                         "previous_priority": previous_priority, "reason": reason,
                         "downgrade": bool(is_downgrade), "review_id": str(review.id)})
            return Response(_assessment_json(assessment))
