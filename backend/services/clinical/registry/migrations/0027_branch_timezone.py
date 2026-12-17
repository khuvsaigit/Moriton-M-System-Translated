from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0026_appointment_request_idempotency")]
    operations = [migrations.AddField("branchprofile", "timezone_name",
        models.CharField(default="Asia/Ulaanbaatar", max_length=80))]
