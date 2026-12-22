from django.db import migrations, models


def seed_locker_weight(apps, schema_editor):
    ShippingMethod = apps.get_model("shipping", "ShippingMethod")
    # DPD Pickup paštomato didžiausias skyrelis: 61 × 43 × 36 cm, iki 30 kg.
    ShippingMethod.objects.filter(code="dpd_locker", max_weight_g=0).update(
        max_weight_g=30000, max_length_cm=61, max_width_cm=43, max_height_cm=36)


class Migration(migrations.Migration):
    dependencies = [
        ("shipping", "0010_shippingmethodtranslation"),
    ]

    operations = [
        migrations.AddField(
            model_name="shippingmethod",
            name="max_weight_g",
            field=models.PositiveIntegerField(default=0, help_text="Maks. krepšelio svoris, g (0 = neribojama)"),
        ),
        migrations.AddField(
            model_name="shippingmethod",
            name="max_length_cm",
            field=models.PositiveIntegerField(default=0, help_text="Didžiausia talpa: ilgis, cm (0 = neribojama)"),
        ),
        migrations.AddField(
            model_name="shippingmethod",
            name="max_width_cm",
            field=models.PositiveIntegerField(default=0, help_text="Didžiausia talpa: plotis, cm"),
        ),
        migrations.AddField(
            model_name="shippingmethod",
            name="max_height_cm",
            field=models.PositiveIntegerField(default=0, help_text="Didžiausia talpa: aukštis, cm"),
        ),
        migrations.AddField(
            model_name="shippingmethod",
            name="allow_unknown_size",
            field=models.BooleanField(default=True, help_text="Leisti, kai prekės svoris ar matmenys nežinomi (0)"),
        ),
        migrations.AddField(
            model_name="shopshippingmethodpolicy",
            name="free_over_gross",
            field=models.DecimalField(
                blank=True, decimal_places=2, max_digits=12, null=True,
                help_text="Nemokamas pristatymas, kai prekių suma su PVM po nuolaidų (parduotuvės valiuta) "
                          "≥ šios. Tuščia – nemokamo pristatymo nėra.",
            ),
        ),
        migrations.RunPython(seed_locker_weight, migrations.RunPython.noop),
    ]
