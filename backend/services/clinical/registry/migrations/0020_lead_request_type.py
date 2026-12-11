from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0019_lead_management")]

    operations = [
        migrations.AddField(
            model_name="lead",
            name="request_type",
            field=models.CharField(
                choices=[
                    ("UNCLASSIFIED", "Unclassified"),
                    ("GENERAL_ENQUIRY", "General enquiry"),
                    ("PRICE_ENQUIRY", "Price enquiry"),
                    ("ROUTINE_APPOINTMENT", "Routine appointment"),
                    ("WALK_IN", "Walk-in"),
                    ("EMERGENCY", "Emergency"),
                    ("FIELD_VISIT", "Field visit"),
                    ("INPATIENT", "Potential inpatient admission"),
                    ("SURGERY_SPECIALIST", "Surgery / specialist service enquiry"),
                ],
                default="UNCLASSIFIED",
                max_length=32,
            ),
        ),
    ]
