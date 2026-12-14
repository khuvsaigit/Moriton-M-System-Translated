from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("registry", "0019_branch_profile_rls"),
        ("registry", "0020_lead_request_type"),
    ]

    operations = [
        migrations.CreateModel(
            name="CognitoIdentityLink",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("issuer", models.CharField(max_length=255)),
                ("subject", models.CharField(max_length=128)),
                ("actor_id", models.UUIDField(db_index=True)),
                ("organization_id", models.UUIDField(db_index=True)),
                ("branch_id", models.UUIDField(db_index=True)),
                ("role", models.CharField(max_length=48)),
                ("active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("issuer", "subject"),
                        name="cognito_identity_issuer_subject_unique",
                    ),
                ],
            },
        ),
    ]
