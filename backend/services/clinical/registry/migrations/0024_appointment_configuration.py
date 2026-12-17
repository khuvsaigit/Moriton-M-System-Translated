from django.db import migrations, models
import uuid


def enable_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for raw_table in ("registry_appointmentservice", "registry_branchworkinghours"):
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
        for raw_table in ("registry_appointmentservice", "registry_branchworkinghours"):
            table = schema_editor.quote_name(raw_table)
            cursor.execute(f"DROP POLICY IF EXISTS moriton_branch_scope ON {table}")
            cursor.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
            cursor.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [("registry", "0023_appointment_outcomes")]

    operations = [
        migrations.CreateModel(
            name="AppointmentService",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("organization_id", models.UUIDField(db_index=True)),
                ("branch_id", models.UUIDField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.UUIDField()),
                ("version", models.PositiveIntegerField(default=1)),
                ("code", models.CharField(max_length=80)),
                ("display_name", models.CharField(max_length=160)),
                ("duration_minutes", models.PositiveSmallIntegerField(default=60)),
                ("preparation_minutes", models.PositiveSmallIntegerField(default=0)),
                ("recovery_minutes", models.PositiveSmallIntegerField(default=0)),
                ("qualification_codes", models.JSONField(blank=True, default=list)),
                ("required_resource_type", models.CharField(blank=True, max_length=40)),
                ("active", models.BooleanField(default=True)),
            ],
        ),
        migrations.AddConstraint("appointmentservice", models.UniqueConstraint(fields=("organization_id", "branch_id", "code"), name="appointment_service_scope_code_unique")),
        migrations.CreateModel(
            name="BranchWorkingHours",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("organization_id", models.UUIDField(db_index=True)),
                ("branch_id", models.UUIDField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.UUIDField()),
                ("version", models.PositiveIntegerField(default=1)),
                ("weekday", models.PositiveSmallIntegerField()),
                ("opens_at", models.TimeField(blank=True, null=True)),
                ("closes_at", models.TimeField(blank=True, null=True)),
                ("closed", models.BooleanField(default=False)),
                ("effective_from", models.DateField(blank=True, null=True)),
                ("effective_until", models.DateField(blank=True, null=True)),
            ],
        ),
        migrations.AddConstraint("branchworkinghours", models.CheckConstraint(condition=models.Q(weekday__gte=0, weekday__lte=6), name="branch_hours_weekday_range")),
        migrations.AddIndex("branchworkinghours", models.Index(fields=["organization_id", "branch_id", "weekday", "effective_from"], name="registry_branch_hours_idx")),
        migrations.RunPython(enable_scope, disable_scope),
    ]
