from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0033_appointment_service_bundle_and_details")]
    operations = [
        migrations.AddField("appointment", "cancellation_requester", models.CharField(blank=True, max_length=200)),
        migrations.AddField("appointment", "cancellation_outcome", models.CharField(blank=True, max_length=32)),
    ]
