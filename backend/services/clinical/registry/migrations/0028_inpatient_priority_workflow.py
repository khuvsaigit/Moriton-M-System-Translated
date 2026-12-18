import uuid

from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def enable_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for raw_table in ("registry_inpatientepisode", "registry_inpatientassessment", "registry_inpatientpriorityreview"):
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


def disable_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for raw_table in ("registry_inpatientepisode", "registry_inpatientassessment", "registry_inpatientpriorityreview"):
            table = schema_editor.quote_name(raw_table)
            cursor.execute(f"DROP POLICY IF EXISTS moriton_branch_scope ON {table}")
            cursor.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
            cursor.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [("registry", "0027_branch_timezone")]

    operations = [
        migrations.CreateModel(
            name="InpatientEpisode",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("organization_id", models.UUIDField(db_index=True)),
                ("branch_id", models.UUIDField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.UUIDField()),
                ("version", models.PositiveIntegerField(default=1)),
                ("status", models.CharField(choices=[("ACTIVE", "Active"), ("DISCHARGED", "Discharged")], default="ACTIVE", max_length=16)),
                ("admitted_at", models.DateTimeField()),
                ("discharged_at", models.DateTimeField(blank=True, null=True)),
                ("primary_practitioner_id", models.UUIDField(blank=True, null=True)),
                ("location", models.CharField(blank=True, max_length=120)),
                ("commercial_flags", models.JSONField(blank=True, default=list)),
                ("stable_since", models.DateTimeField(blank=True, null=True)),
                ("horse", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="inpatient_episodes", to="registry.horse")),
                ("visit", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="inpatient_episodes", to="registry.visit")),
            ],
        ),
        migrations.AddConstraint("inpatientepisode", models.UniqueConstraint(condition=models.Q(status="ACTIVE"), fields=("organization_id", "branch_id", "horse"), name="inpatient_active_horse_unique")),
        migrations.AddIndex("inpatientepisode", models.Index(fields=["organization_id", "branch_id", "status", "admitted_at"], name="registry_inpa_organi_3b2f8c_idx")),
        migrations.CreateModel(
            name="InpatientAssessment",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("organization_id", models.UUIDField(db_index=True)),
                ("branch_id", models.UUIDField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.UUIDField()),
                ("version", models.PositiveIntegerField(default=1)),
                ("assessed_at", models.DateTimeField()),
                ("assessment_date", models.DateField()),
                ("clinical_data", models.JSONField(default=dict)),
                ("recommended_priority", models.CharField(choices=[("P1", "Critical"), ("P2", "Urgent"), ("P3", "Scheduled"), ("P4", "Routine")], max_length=2)),
                ("recommendation_reasons", models.JSONField(blank=True, default=list)),
                ("review_required", models.BooleanField(default=True)),
                ("rule_version", models.CharField(default="moriton-priority-v1", max_length=32)),
                ("episode", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="assessments", to="registry.inpatientepisode")),
            ],
        ),
        migrations.AddIndex("inpatientassessment", models.Index(fields=["organization_id", "branch_id", "episode", "assessed_at"], name="registry_inpa_organi_b7233f_idx")),
        migrations.CreateModel(
            name="InpatientPriorityReview",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("organization_id", models.UUIDField(db_index=True)),
                ("branch_id", models.UUIDField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.UUIDField()),
                ("version", models.PositiveIntegerField(default=1)),
                ("priority", models.CharField(choices=[("P1", "Critical"), ("P2", "Urgent"), ("P3", "Scheduled"), ("P4", "Routine")], max_length=2)),
                ("reason", models.TextField(blank=True)),
                ("reviewed_at", models.DateTimeField()),
                ("reviewed_by", models.UUIDField()),
                ("assessment", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="reviews", to="registry.inpatientassessment")),
            ],
        ),
        migrations.AddIndex("inpatientpriorityreview", models.Index(fields=["organization_id", "branch_id", "assessment", "reviewed_at"], name="registry_inpa_organi_58b1d7_idx")),
        migrations.AddField("appointment", "conflict_warnings", models.JSONField(blank=True, default=list)),
        migrations.RunPython(enable_scope, disable_scope),
    ]
