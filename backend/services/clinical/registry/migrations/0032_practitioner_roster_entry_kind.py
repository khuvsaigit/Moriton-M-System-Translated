from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0031_membership_display_name")]
    operations = [migrations.AddField(
        model_name="practitionershift",
        name="kind",
        field=models.CharField(choices=[("CLINIC", "Clinic shift"), ("BREAK", "Break"), ("LEAVE", "Leave"), ("ON_CALL", "On-call"), ("FIELD_DUTY", "Field duty")], default="CLINIC", max_length=24),
    )]
