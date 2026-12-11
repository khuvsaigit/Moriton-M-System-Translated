import uuid
from django.db import migrations, models
import django.db.models.deletion


def enable_lead_policies(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for raw_table in ("registry_lead", "registry_leadactivity"):
            table = schema_editor.quote_name(raw_table)
            cursor.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            cursor.execute(
                f"CREATE POLICY moriton_branch_scope ON {table} "
                "USING (organization_id = NULLIF(current_setting('moriton.organization_id', true), '')::uuid "
                "AND branch_id = NULLIF(current_setting('moriton.branch_id', true), '')::uuid) "
                "WITH CHECK (organization_id = NULLIF(current_setting('moriton.organization_id', true), '')::uuid "
                "AND branch_id = NULLIF(current_setting('moriton.branch_id', true), '')::uuid)"
            )
        cursor.execute("""
            CREATE OR REPLACE FUNCTION moriton_reject_lead_activity_mutation() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'lead timeline records are append-only'; END;
            $$ LANGUAGE plpgsql
        """)
        cursor.execute(
            "CREATE TRIGGER registry_leadactivity_append_only BEFORE UPDATE OR DELETE "
            "ON registry_leadactivity FOR EACH ROW EXECUTE FUNCTION moriton_reject_lead_activity_mutation()"
        )


def disable_lead_policies(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("DROP TRIGGER IF EXISTS registry_leadactivity_append_only ON registry_leadactivity")
        cursor.execute("DROP FUNCTION IF EXISTS moriton_reject_lead_activity_mutation()")
        for raw_table in ("registry_leadactivity", "registry_lead"):
            table = schema_editor.quote_name(raw_table)
            cursor.execute(f"DROP POLICY IF EXISTS moriton_branch_scope ON {table}")
            cursor.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
            cursor.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [("registry", "0018_branch_profile")]
    operations = [
        migrations.CreateModel(
            name="Lead",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("organization_id", models.UUIDField(db_index=True)),
                ("branch_id", models.UUIDField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.UUIDField()),
                ("version", models.PositiveIntegerField(default=1)),
                ("source", models.CharField(default="manual", max_length=32)),
                ("status", models.CharField(choices=[
                    ("NEW", "New"), ("UNDER_REVIEW", "Under review"),
                    ("CONTACT_ATTEMPTED", "Contact attempted"), ("CONTACTED", "Contacted"),
                    ("APPOINTMENT_REQUIRED", "Appointment required"), ("APPOINTMENT_BOOKED", "Appointment booked"),
                    ("ARRIVED", "Arrived / checked in"), ("VISIT_COMPLETED", "Visit completed"),
                    ("FOLLOW_UP_REQUIRED", "Follow-up required"), ("FOLLOW_UP_BOOKED", "Follow-up booked"),
                    ("CLOSED", "Closed"), ("ENQUIRY_ANSWERED", "Enquiry answered"),
                    ("UNABLE_TO_CONTACT", "Unable to contact"), ("NOT_PROCEEDING", "Customer not proceeding"),
                    ("REFERRED", "Referred elsewhere"), ("CANCELLED", "Appointment cancelled"),
                    ("NO_SHOW", "No-show"), ("EMERGENCY", "Emergency escalated"),
                    ("INPATIENT", "Admitted as inpatient"),
                ], default="NEW", max_length=32)),
                ("contact_name", models.CharField(blank=True, max_length=200)),
                ("phone", models.CharField(blank=True, db_index=True, max_length=32)),
                ("requested_service", models.CharField(blank=True, max_length=160)),
                ("summary", models.TextField(blank=True)),
                ("requested_at", models.DateTimeField(blank=True, null=True)),
                ("assigned_to", models.UUIDField(blank=True, null=True)),
                ("closure_reason", models.CharField(blank=True, max_length=240)),
                ("horse", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="leads", to="registry.horse")),
            ],
            options={"indexes": [models.Index(fields=["organization_id", "branch_id", "status", "created_at"], name="registry_lead_scope_status_idx")]},
        ),
        migrations.CreateModel(
            name="LeadActivity",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("organization_id", models.UUIDField(db_index=True)),
                ("branch_id", models.UUIDField(db_index=True)),
                ("actor_id", models.UUIDField(blank=True, null=True)),
                ("kind", models.CharField(max_length=32)),
                ("channel", models.CharField(blank=True, max_length=32)),
                ("outcome", models.CharField(blank=True, max_length=80)),
                ("notes", models.TextField(blank=True)),
                ("next_action", models.CharField(blank=True, max_length=240)),
                ("next_contact_at", models.DateTimeField(blank=True, null=True)),
                ("from_status", models.CharField(blank=True, max_length=32)),
                ("to_status", models.CharField(blank=True, max_length=32)),
                ("details", models.JSONField(blank=True, default=dict)),
                ("occurred_at", models.DateTimeField(auto_now_add=True)),
                ("lead", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="activities", to="registry.lead")),
            ],
            options={"ordering": ["-occurred_at", "-id"]},
        ),
        migrations.AddField(
            model_name="receptiontask", name="lead",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="reception_tasks", to="registry.lead"),
        ),
        migrations.AddField(
            model_name="receptiontask", name="intake_details",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="appointment", name="lead",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="appointments", to="registry.lead"),
        ),
        migrations.RunPython(enable_lead_policies, disable_lead_policies),
    ]
