from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("registry", "0030_normalize_microchip_identifiers")]
    operations = [migrations.AddField(
        model_name="servicemembership",
        name="display_name",
        field=models.CharField(blank=True, max_length=200),
    )]
