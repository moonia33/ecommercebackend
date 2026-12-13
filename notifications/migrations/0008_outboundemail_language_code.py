from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notifications", "0007_seed_en_pl_templates"),
    ]

    operations = [
        migrations.AddField(
            model_name="outboundemail",
            name="language_code",
            field=models.CharField(blank=True, default="", max_length=8),
        ),
    ]
