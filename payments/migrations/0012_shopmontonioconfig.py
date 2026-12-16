from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0001_initial"),
        ("payments", "0011_seed_cod_inbank"),
    ]

    operations = [
        migrations.CreateModel(
            name="ShopMontonioConfig",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_active", models.BooleanField(default=True)),
                ("access_key", models.CharField(blank=True, default="", max_length=255)),
                ("secret_key", models.CharField(blank=True, default="", max_length=255)),
                (
                    "api_url",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Sandbox: https://sandbox-stargate.montonio.com/api | Prod: https://stargate.montonio.com/api",
                        max_length=255,
                    ),
                ),
                (
                    "return_url",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Optional per-shop storefront return URL (e.g. https://ifisher.pl/checkout/return).",
                        max_length=255,
                    ),
                ),
                (
                    "notification_url",
                    models.CharField(
                        blank=True,
                        default="",
                        help_text="Optional per-shop webhook URL (defaults to global MONTONIO_NOTIFICATION_URL).",
                        max_length=255,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "shop",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="montonio_config",
                        to="api.shop",
                    ),
                ),
            ],
            options={
                "ordering": ["shop__code"],
            },
        ),
    ]
