from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0025_appointment_assignment_approval")]
    operations = [
        migrations.AddField("appointment", "request_key", models.CharField(blank=True, max_length=120)),
        migrations.AddField("appointment", "request_fingerprint", models.CharField(blank=True, max_length=64)),
        migrations.AddConstraint("appointment", models.UniqueConstraint(fields=("organization_id", "branch_id", "request_key"), condition=~models.Q(request_key=""), name="appointment_request_key_unique")),
    ]
