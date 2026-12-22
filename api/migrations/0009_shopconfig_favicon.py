from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0008_shopplunkconfig"),
    ]

    operations = [
        migrations.AddField(
            model_name="shopconfig",
            name="favicon",
            field=models.ImageField(
                blank=True,
                help_text="Kvadratinis PNG (min. 512×512): naršyklės skirtukas ir apple-touch-icon.",
                null=True,
                upload_to="shops/%Y/%m/",
            ),
        ),
    ]
