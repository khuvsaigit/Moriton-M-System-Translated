from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0024_appointment_configuration")]
    operations = [
        migrations.AddField("appointmentservice", "assignment_approval_required", models.BooleanField(default=False)),
        migrations.AddField("appointment", "assignment_pending", models.BooleanField(default=False)),
        migrations.AddField("appointment", "assignment_reason", models.CharField(blank=True, max_length=1000)),
        migrations.AddField("appointment", "assignment_approved_by", models.UUIDField(blank=True, null=True)),
        migrations.AddField("appointment", "assignment_approved_at", models.DateTimeField(blank=True, null=True)),
    ]
