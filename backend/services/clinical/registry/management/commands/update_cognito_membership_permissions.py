from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from registry.identity import scoped_atomic
from registry.models import CognitoIdentityLink, ServiceMembership


class Command(BaseCommand):
    help = "Update permissions on an existing, explicitly scoped Cognito membership."

    def add_arguments(self, parser):
        parser.add_argument("--issuer", required=True)
        parser.add_argument("--subject", required=True, help="Cognito sub claim; never a password or token.")
        parser.add_argument("--organization-id", required=True,
                            help="Must match the scope already attached to this Cognito subject.")
        parser.add_argument("--branch-id", required=True,
                            help="Must match the scope already attached to this Cognito subject.")
        parser.add_argument("--permission", action="append", required=True,
                            help="Repeat for each explicitly approved permission.")
        parser.add_argument("--display-name", help="Optional staff name for branch queues; does not alter permissions.")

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
        except ValueError as exc:
            raise CommandError("Organization and branch IDs must be UUIDs.") from exc

        permissions = sorted({value.strip() for value in options["permission"] if value.strip()})
        if not permissions:
            raise CommandError("At least one explicit permission is required.")

        link = CognitoIdentityLink.objects.filter(issuer=issuer, subject=subject).first()
        if link is None:
            raise CommandError("No existing Cognito link was found; use provision_cognito_membership first.")
        if not link.active:
            raise CommandError("The existing Cognito link is inactive; reactivate it through the approved access process.")
        if (link.organization_id, link.branch_id) != (organization_id, branch_id):
            raise CommandError("Requested organization/branch do not match the existing Cognito link; no changes were made.")

        with scoped_atomic(organization_id, branch_id):
            membership = ServiceMembership.objects.select_for_update().filter(
                actor_id=link.actor_id,
                organization_id=organization_id,
                branch_id=branch_id,
                role=link.role,
            ).first()
            if membership is None:
                raise CommandError("No membership matches the existing Cognito link; no changes were made.")
            if not membership.active:
                raise CommandError("The existing membership is inactive; reactivate it through the approved access process.")
            if membership.valid_until is not None and membership.valid_until <= timezone.now():
                raise CommandError("The existing membership is expired; correct it through the approved access process.")

            display_name = options.get("display_name")
            display_name = str(display_name).strip()[:200] if display_name is not None else membership.display_name
            if sorted(membership.permissions) == permissions and display_name == membership.display_name:
                self.stdout.write(self.style.SUCCESS(
                    f"Permissions already match for actor {membership.actor_id}; no update was needed."
                ))
                return

            membership.permissions = permissions
            membership.policy_version += 1
            membership.display_name = display_name
            membership.save(update_fields=["permissions", "policy_version", "display_name", "updated_at"])

        self.stdout.write(self.style.SUCCESS(
            f"Updated permissions for existing actor {membership.actor_id}; "
            f"policy version is now {membership.policy_version}."
        ))
