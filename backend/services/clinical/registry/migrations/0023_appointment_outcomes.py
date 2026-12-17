from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0022_appointment_operations")]

    operations = [
        migrations.AddField("appointment", "completion_disposition", models.CharField(blank=True, max_length=24)),
        migrations.AddField("appointment", "completion_notes", models.TextField(blank=True)),
        migrations.AddField("appointment", "follow_up_due_at", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("appointment", "follow_up_owner", models.UUIDField(blank=True, null=True)),
    ]
