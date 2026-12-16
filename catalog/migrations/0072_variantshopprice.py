from __future__ import annotations

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0007_currencyrate_and_ecb_task"),
        ("catalog", "0071_purchase_orders"),
    ]

    operations = [
        migrations.CreateModel(
            name="VariantShopPrice",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "net_amount",
                    models.DecimalField(
                        decimal_places=2,
                        help_text="Override unit net price (excl. VAT) in the shop's currency.",
                        max_digits=12,
                    ),
                ),
                (
                    "source",
                    models.CharField(
                        choices=[("manual", "Manual"), ("supplier_rrp", "Supplier RRP")],
                        default="manual",
                        max_length=16,
                    ),
                ),
                ("price_locked", models.BooleanField(default=True)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "shop",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="variant_prices",
                        to="api.shop",
                    ),
                ),
                (
                    "variant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="shop_prices",
                        to="catalog.variant",
                    ),
                ),
            ],
            options={
                "ordering": ["shop_id", "variant_id"],
                "indexes": [
                    models.Index(
                        fields=["shop", "is_active", "variant"],
                        name="catalog_var_shop_id_eac8b7_idx",
                    ),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("shop", "variant"),
                        name="uniq_variant_shop_price",
                    ),
                ],
            },
        ),
    ]
