from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0032_practitioner_roster_entry_kind")]
    operations = [
        migrations.AddField("appointmentservice", "preparation_instructions", models.TextField(blank=True)),
        migrations.AddField("appointment", "service_codes", models.JSONField(blank=True, default=list)),
        migrations.AddField("appointment", "owner_name", models.CharField(blank=True, max_length=200)),
        migrations.AddField("appointment", "presenter_name", models.CharField(blank=True, max_length=200)),
        migrations.AddField("appointment", "referring_vet", models.CharField(blank=True, max_length=200)),
        migrations.AddField("appointment", "preparation_instructions", models.TextField(blank=True)),
        migrations.AddField("appointment", "supporting_staff_ids", models.JSONField(blank=True, default=list)),
    ]
