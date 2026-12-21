from uuid import UUID, uuid4

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from registry.identity import scoped_atomic
from registry.models import CognitoIdentityLink, ServiceMembership


class Command(BaseCommand):
    help = "Link one Cognito subject to an explicitly permissioned Moriton membership scope."

    def add_arguments(self, parser):
        parser.add_argument("--issuer", required=True)
        parser.add_argument("--subject", required=True, help="The Cognito access-token sub claim; never a password or token.")
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--branch-id", required=True)
        parser.add_argument("--role", required=True)
        parser.add_argument("--permission", action="append", required=True,
                            help="Repeat for each client-approved permission, e.g. --permission lead.read.")
        parser.add_argument("--actor-id", help="Optional existing actor UUID; otherwise a new UUID is created.")
        parser.add_argument("--display-name", default="", help="Optional staff name shown in branch work queues.")

    def handle(self, *args, **options):
        issuer = options["issuer"].rstrip("/")
        if issuer != settings.MORITON_COGNITO_ISSUER:
            raise CommandError("Issuer must exactly match MORITON_COGNITO_ISSUER configured for this deployment.")
        subject = options["subject"].strip()
        if not subject or len(subject) > 128:
            raise CommandError("Provide the Cognito user's sub claim (1–128 characters).")
        try:
            organization_id = UUID(options["organization_id"])
            branch_id = UUID(options["branch_id"])
            actor_id = UUID(options["actor_id"]) if options.get("actor_id") else uuid4()
        except ValueError as exc:
            raise CommandError("Organization, branch, and actor IDs must be UUIDs.") from exc

        role = options["role"].strip()
        permissions = sorted({value.strip() for value in options["permission"] if value.strip()})
        if not role or len(role) > 48 or not permissions:
            raise CommandError("Role and at least one explicit permission are required.")

        with scoped_atomic(organization_id, branch_id):
            membership, created = ServiceMembership.objects.get_or_create(
                organization_id=organization_id,
                branch_id=branch_id,
                actor_id=actor_id,
                role=role,
                defaults={"permissions": permissions, "active": True, "policy_version": 1,
                          "display_name": options["display_name"].strip()[:200]},
            )
            if not membership.active:
                raise CommandError("The matching membership is inactive; reactivate it through the approved access process.")
            if sorted(membership.permissions) != permissions:
                raise CommandError("An existing membership has different permissions; use a reviewed permission-change process.")
            if options["display_name"].strip() and membership.display_name != options["display_name"].strip()[:200]:
                membership.display_name = options["display_name"].strip()[:200]
                membership.save(update_fields=["display_name", "updated_at"])

            link, link_created = CognitoIdentityLink.objects.get_or_create(
                issuer=issuer,
                subject=subject,
                defaults={
                    "actor_id": actor_id,
                    "organization_id": organization_id,
                    "branch_id": branch_id,
                    "role": role,
                    "active": True,
                },
            )
            expected_link = (actor_id, organization_id, branch_id, role)
            actual_link = (link.actor_id, link.organization_id, link.branch_id, link.role)
            if actual_link != expected_link:
                raise CommandError("This Cognito subject is already linked to a different Moriton membership; no changes were made.")
            if not link.active:
                link.active = True
                link.save(update_fields=["active", "updated_at"])

        self.stdout.write(self.style.SUCCESS(
            f"{'Created' if created else 'Confirmed'} membership and "
            f"{'created' if link_created else 'confirmed'} Cognito link for actor {actor_id}."
        ))
