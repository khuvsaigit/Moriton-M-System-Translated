import uuid

from django.db import migrations, models


def enable_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    table = schema_editor.quote_name("registry_inpatientprioritylist")
    with schema_editor.connection.cursor() as cursor:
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
    table = schema_editor.quote_name("registry_inpatientprioritylist")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"DROP POLICY IF EXISTS moriton_branch_scope ON {table}")
        cursor.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        cursor.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [("registry", "0028_inpatient_priority_workflow")]

    operations = [
        migrations.CreateModel(
            name="InpatientPriorityList",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("organization_id", models.UUIDField(db_index=True)),
                ("branch_id", models.UUIDField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.UUIDField()),
                ("version", models.PositiveIntegerField(default=1)),
                ("service_date", models.DateField()),
                ("assessment_date", models.DateField()),
                ("revision", models.PositiveIntegerField(default=1)),
                ("status", models.CharField(choices=[("LOCKED", "Locked: incomplete"), ("PENDING_REVIEW", "Pending review"), ("APPROVED", "Approved"), ("PUBLISHED", "Published")], default="LOCKED", max_length=20)),
                ("items", models.JSONField(blank=True, default=list)),
                ("blockers", models.JSONField(blank=True, default=list)),
                ("generated_at", models.DateTimeField()),
                ("generated_by", models.UUIDField()),
                ("approved_at", models.DateTimeField(blank=True, null=True)),
                ("approved_by", models.UUIDField(blank=True, null=True)),
                ("published_at", models.DateTimeField(blank=True, null=True)),
            ],
        ),
        migrations.AddConstraint("inpatientprioritylist", models.UniqueConstraint(fields=("organization_id", "branch_id", "service_date", "revision"), name="inpatient_priority_list_revision_unique")),
        migrations.AddIndex("inpatientprioritylist", models.Index(fields=["organization_id", "branch_id", "service_date", "revision"], name="registry_inpa_organi_0c9e21_idx")),
        migrations.RunPython(enable_scope, disable_scope),
    ]
