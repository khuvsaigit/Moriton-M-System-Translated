from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0021_cognitoidentitylink")]

    operations = [
        migrations.AddField("appointment", "care_setting", models.CharField(default="CLINIC_OUTPATIENT", max_length=32)),
        migrations.AddField("appointment", "arrival_type", models.CharField(default="SCHEDULED", max_length=24)),
        migrations.AddField("appointment", "service_code", models.CharField(blank=True, max_length=80)),
        migrations.AddField("appointment", "reason", models.TextField(blank=True)),
        migrations.AddField("appointment", "urgency", models.CharField(default="ROUTINE", max_length=24)),
        migrations.AddField("appointment", "appointment_contact", models.CharField(blank=True, max_length=200)),
        migrations.AddField("appointment", "notes", models.TextField(blank=True)),
        migrations.AddField("appointment", "cancellation_reason", models.CharField(blank=True, max_length=1000)),
        migrations.AddField("appointment", "cancelled_at", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("appointment", "cancelled_by", models.UUIDField(blank=True, null=True)),
        migrations.AddField("appointment", "no_show_at", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("appointment", "no_show_by", models.UUIDField(blank=True, null=True)),
        migrations.AddField("appointment", "calendly_reference", models.CharField(blank=True, max_length=200)),
        migrations.AddField("appointment", "sync_state", models.CharField(default="NOT_CONFIGURED", max_length=24)),
        migrations.AlterField("appointment", "status", models.CharField(choices=[("REQUESTED", "Requested"), ("CONFIRMED", "Confirmed"), ("ARRIVED", "Arrived"), ("IN_PROGRESS", "In progress"), ("CANCELLED", "Cancelled"), ("NO_SHOW", "No-show"), ("COMPLETED", "Completed")], default="REQUESTED", max_length=16)),
    ]
