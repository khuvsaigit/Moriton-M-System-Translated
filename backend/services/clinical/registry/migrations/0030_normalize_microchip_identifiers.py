import re

from django.db import migrations


def normalize_microchips(apps, schema_editor):
    HorseIdentifier = apps.get_model("registry", "HorseIdentifier")
    alias = schema_editor.connection.alias
    query = HorseIdentifier.objects.using(alias).filter(identifier_type__iexact="microchip")
    for row in query.only("id", "organization_id", "branch_id", "identifier_type", "issuer", "value").iterator(chunk_size=500):
        value = re.sub(r"[^A-Z0-9]", "", (row.value or "").upper())
        if value and value != row.value:
            collision = query.filter(organization_id=row.organization_id, branch_id=row.branch_id,
                identifier_type=row.identifier_type, issuer=row.issuer, value=value).exclude(pk=row.pk).exists()
            if collision:
                continue
            row.value = value
            row.save(update_fields=["value"])


class Migration(migrations.Migration):
    dependencies = [("registry", "0029_inpatient_priority_list")]
    operations = [migrations.RunPython(normalize_microchips, migrations.RunPython.noop)]
