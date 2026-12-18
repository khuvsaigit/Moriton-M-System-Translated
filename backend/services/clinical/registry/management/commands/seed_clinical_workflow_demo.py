"""Create isolated, clearly labeled clinical scheduling and inpatient QA fixtures."""
from datetime import datetime, time, timedelta
from uuid import UUID
import os
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from registry.clinical_priority import DAILY_FIELDS, recommend_priority
from registry.models import (
    Appointment, AppointmentService, BranchProfile, BranchWorkingHours, Horse,
    InpatientAssessment, InpatientEpisode, InpatientPriorityReview, Practitioner,
    PractitionerQualification, PractitionerShift, ScheduleResource,
)
from registry.scheduling import booking_conflict_warnings
from registry.security import scoped_atomic


class Command(BaseCommand):
    help = "Seed guarded synthetic appointment and inpatient workflow data for a non-production branch."

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--branch-id", required=True)
        parser.add_argument("--actor-id", required=True, help="Existing authorized user UUID; never creates or changes permissions.")
        parser.add_argument("--confirm-nonproduction", action="store_true")

    def handle(self, *args, **options):
        environment = str(getattr(settings, "MORITON_ENVIRONMENT", os.environ.get("MORITON_ENVIRONMENT", ""))).lower()
        if not options["confirm_nonproduction"] or environment not in {"local", "development", "dev", "qa", "uat", "test", "staging", "nonproduction"}:
            raise CommandError("Refusing to seed data: set MORITON_ENVIRONMENT to a non-production environment and pass --confirm-nonproduction.")
        if environment in {"production", "prod"}:
            raise CommandError("Synthetic clinical data is prohibited in production.")
        try:
            organization_id, branch_id, actor_id = (UUID(options[k]) for k in ("organization_id", "branch_id", "actor_id"))
        except ValueError as exc:
            raise CommandError("Organization, branch, and actor IDs must be UUIDs.") from exc

        now = timezone.now()
        with scoped_atomic(organization_id, branch_id):
            profile = BranchProfile.objects.filter(organization_id=organization_id, branch_id=branch_id).first()
            zone = ZoneInfo(profile.timezone_name if profile else "Asia/Ulaanbaatar")
            local_today = now.astimezone(zone).date()
            start_day, end_day = local_today + timedelta(days=1), local_today + timedelta(days=14)
            for weekday in range(7):
                if not BranchWorkingHours.objects.filter(organization_id=organization_id, branch_id=branch_id,
                        created_by=actor_id, weekday=weekday, opens_at=time(8), closes_at=time(18), closed=False,
                        effective_from=start_day, effective_until=end_day).exists():
                    BranchWorkingHours.objects.create(organization_id=organization_id, branch_id=branch_id,
                        created_by=actor_id, weekday=weekday, opens_at=time(8), closes_at=time(18),
                        closed=False, effective_from=start_day, effective_until=end_day)

            service_specs = [
                ("QA_GENERAL_EXAM", "QA General Examination", 20, 5, 5, ["QA_GENERAL_VET"], ""),
                ("QA_XRAY", "QA X-ray Examination", 30, 5, 10, ["QA_DIAGNOSTIC_IMAGING"], "QA_XRAY_UNIT"),
            ]
            services = {}
            for code, name, duration, prep, recovery, qualifications, resource_type in service_specs:
                services[code], _ = AppointmentService.objects.update_or_create(
                    organization_id=organization_id, branch_id=branch_id, code=code,
                    defaults={"created_by": actor_id, "display_name": name, "duration_minutes": duration,
                        "preparation_minutes": prep, "recovery_minutes": recovery,
                        "qualification_codes": qualifications, "required_resource_type": resource_type,
                        "assignment_approval_required": False, "active": True})

            practitioners = {}
            for suffix, name, code in (("GENERAL", "QA Vet General", "QA_GENERAL_VET"),
                                       ("IMAGING", "QA Vet Imaging", "QA_DIAGNOSTIC_IMAGING")):
                practitioner, _ = Practitioner.objects.get_or_create(organization_id=organization_id,
                    branch_id=branch_id, display_name=name,
                    defaults={"created_by": actor_id, "active": True})
                practitioner.active = True; practitioner.save(update_fields=["active", "updated_at"])
                practitioners[suffix] = practitioner
                if not PractitionerQualification.objects.filter(organization_id=organization_id,
                        branch_id=branch_id, practitioner=practitioner, code=code,
                        valid_from__lte=now).filter(valid_until__isnull=True).exists():
                    PractitionerQualification.objects.create(organization_id=organization_id,
                        branch_id=branch_id, created_by=actor_id, practitioner=practitioner, code=code,
                        valid_from=now - timedelta(days=1))
                shift_start = datetime.combine(local_today, time(8), zone).astimezone(now.tzinfo)
                shift_end = datetime.combine(end_day, time(18), zone).astimezone(now.tzinfo)
                PractitionerShift.objects.get_or_create(organization_id=organization_id, branch_id=branch_id,
                    practitioner=practitioner, starts_at=shift_start, ends_at=shift_end,
                    defaults={"created_by": actor_id, "status": "SCHEDULED"})
            resource, _ = ScheduleResource.objects.get_or_create(organization_id=organization_id,
                branch_id=branch_id, name="QA X-ray Unit", resource_type="QA_XRAY_UNIT",
                defaults={"created_by": actor_id, "active": True})
            resource.active = True; resource.save(update_fields=["active", "updated_at"])

            horses = {}
            for suffix, name in (("APPT", "QA Appointment Horse"), ("P1", "QA Inpatient P1 Horse"),
                                 ("P3", "QA Inpatient P3 Horse"), ("P4", "QA Inpatient P4 Horse"),
                                 ("OPEN", "QA Inpatient Incomplete Horse")):
                horses[suffix], _ = Horse.objects.get_or_create(organization_id=organization_id,
                    branch_id=branch_id, name=name, tamga=f"QA-{suffix}",
                    defaults={"created_by": actor_id, "breed": "Synthetic QA record", "age_precision": "unknown"})

            local_slot = datetime.combine(start_day, time(10), zone)
            slot_start, slot_end = local_slot.astimezone(now.tzinfo), (local_slot + timedelta(minutes=30)).astimezone(now.tzinfo)
            appt, _ = Appointment.objects.update_or_create(organization_id=organization_id, branch_id=branch_id,
                request_key="QA-DEMO-CONFLICT-1", defaults={"created_by": actor_id, "horse": horses["APPT"],
                    "practitioner": practitioners["GENERAL"], "starts_at": slot_start, "ends_at": slot_end,
                    "status": Appointment.Status.CONFIRMED, "service_code": "QA_GENERAL_EXAM", "reason": "Synthetic conflict fixture",
                    "conflict_warnings": []})
            second_horse = Horse.objects.get_or_create(organization_id=organization_id, branch_id=branch_id,
                name="QA Appointment Horse 2", tamga="QA-APPT-2", defaults={"created_by": actor_id, "breed": "Synthetic QA record"})[0]
            second_appt, _ = Appointment.objects.update_or_create(organization_id=organization_id, branch_id=branch_id,
                request_key="QA-DEMO-CONFLICT-2", defaults={"created_by": actor_id, "horse": second_horse,
                    "practitioner": practitioners["GENERAL"], "starts_at": slot_start + timedelta(minutes=5),
                    "ends_at": slot_end + timedelta(minutes=5), "status": Appointment.Status.CONFIRMED,
                    "service_code": "QA_GENERAL_EXAM", "reason": "Synthetic overlapping appointment", "conflict_warnings": []})
            for fixture in (appt, second_appt):
                fixture.conflict_warnings = booking_conflict_warnings(organization_id=organization_id,
                    branch_id=branch_id, horse_id=fixture.horse_id, starts_at=fixture.starts_at,
                    ends_at=fixture.ends_at, practitioner_id=fixture.practitioner_id, resource_id=fixture.resource_id,
                    exclude_id=fixture.id)
                fixture.save(update_fields=["conflict_warnings", "updated_at"])

            assessment_date = local_today
            scenario_rules = {
                "P1": {"respiratory_rate": 45, "heart_rate": 70, "increased_respiratory_rate": True},
                "P3": {"treatment_every_two_to_four_hours": True},
                "P4": {"stable_routine_inpatient": True, "clinically_stable": True},
            }
            episodes = {}
            for suffix in ("P1", "P3", "P4", "OPEN"):
                episode, _ = InpatientEpisode.objects.get_or_create(organization_id=organization_id,
                    branch_id=branch_id, horse=horses[suffix], status=InpatientEpisode.Status.ACTIVE,
                    defaults={"created_by": actor_id, "admitted_at": now - timedelta(days=2 if suffix == "P1" else 1),
                        "location": f"QA bay {suffix}", "primary_practitioner_id": practitioners["GENERAL"].id,
                        "stable_since": now - timedelta(days=8) if suffix == "P4" else None})
                episodes[suffix] = episode
                if suffix == "OPEN":
                    continue
                if episode.assessments.filter(assessment_date=assessment_date).exists():
                    continue
                daily = {key: "QA synthetic assessment; not patient data." for key in DAILY_FIELDS}
                daily["treating_veterinarian_recommended_priority"] = suffix
                rules = scenario_rules[suffix]
                recommendation, reasons = recommend_priority(rules)
                assessment = InpatientAssessment.objects.create(organization_id=organization_id,
                    branch_id=branch_id, created_by=actor_id, episode=episode, assessed_at=now,
                    assessment_date=assessment_date, clinical_data={"daily_fields": daily, "rule_inputs": rules,
                        "transport_duration_minutes": 15, "pain_severity": "QA value; not clinically scored"},
                    recommended_priority=recommendation, recommendation_reasons=reasons)
                InpatientPriorityReview.objects.create(organization_id=organization_id, branch_id=branch_id,
                    created_by=actor_id, assessment=assessment, priority=recommendation,
                    reason="Synthetic QA veterinarian review.", reviewed_at=now, reviewed_by=actor_id)

        self.stdout.write(self.style.SUCCESS(
            "Seeded synthetic QA fixtures. Includes 2 services, 14-day opening hours, 2 on-call vets and qualifications, "
            "X-ray resource, an overlapping appointment pair, P1/P3/P4 reviewed inpatient examples, and one incomplete inpatient case. "
            "No users or permissions were created or changed."
        ))
