from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0074_gpsr_manufacturer"),
    ]

    operations = [
        migrations.AddField(
            model_name="category",
            name="locker_excluded",
            field=models.BooleanField(default=False, help_text="Netelpa į paštomatą (ir subkategorijos)"),
        ),
    ]
