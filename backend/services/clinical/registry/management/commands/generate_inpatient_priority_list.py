from types import SimpleNamespace
from datetime import timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from registry.models import AuditEvent, BranchProfile, InpatientPriorityList
from registry.priority_api import _build_priority_list
from registry.security import scoped_atomic


class Command(BaseCommand):
    help = "Generate an idempotent next-day inpatient priority list for one branch (EventBridge target)."

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--branch-id", required=True)
        parser.add_argument("--actor-id", required=True, help="Approved automation actor UUID recorded in audit history.")

    def handle(self, *args, **options):
        try:
            org_id, branch_id, actor_id = (UUID(options[k]) for k in ("organization_id", "branch_id", "actor_id"))
        except ValueError as exc:
            raise CommandError("Organization, branch, and actor IDs must be UUIDs.") from exc
        with scoped_atomic(org_id, branch_id):
            profile = BranchProfile.objects.filter(organization_id=org_id, branch_id=branch_id).first()
            zone = ZoneInfo(profile.timezone_name if profile else "Asia/Ulaanbaatar")
            service_date = timezone.now().astimezone(zone).date() + timedelta(days=1)
            existing = InpatientPriorityList.objects.filter(organization_id=org_id, branch_id=branch_id,
                service_date=service_date).order_by("-revision").first()
            if existing:
                self.stdout.write(f"Existing revision {existing.revision} for {service_date}; unchanged (idempotent).")
                return
            scope = SimpleNamespace(organization_id=org_id, branch_id=branch_id, actor_id=actor_id)
            row = _build_priority_list(scope, service_date - timedelta(days=1), service_date)
            AuditEvent.objects.create(organization_id=org_id, branch_id=branch_id, actor_id=actor_id,
                action="inpatient.priority_list.scheduled_generation", aggregate_type="inpatient_priority_list",
                aggregate_id=row.id, aggregate_version=row.version, correlation_id=row.id,
                details={"service_date": service_date.isoformat(), "revision": row.revision,
                    "status": row.status, "blocker_count": len(row.blockers)})
        self.stdout.write(self.style.SUCCESS(f"Generated revision {row.revision} for {service_date}: {row.status}."))
