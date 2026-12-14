from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from registry.models import CognitoIdentityLink


class Command(BaseCommand):
    help = "Disable a Cognito-to-Moriton identity link immediately."

    def add_arguments(self, parser):
        parser.add_argument("--issuer", required=True)
        parser.add_argument("--subject", required=True)

    def handle(self, *args, **options):
        issuer = options["issuer"].rstrip("/")
        if issuer != settings.MORITON_COGNITO_ISSUER:
            raise CommandError("Issuer must exactly match MORITON_COGNITO_ISSUER configured for this deployment.")
        link = CognitoIdentityLink.objects.filter(
            issuer=issuer, subject=options["subject"].strip(), active=True,
        ).first()
        if link is None:
            self.stdout.write("No active Cognito identity link found.")
            return
        link.active = False
        link.save(update_fields=["active", "updated_at"])
        self.stdout.write(self.style.SUCCESS("Cognito identity link disabled."))
