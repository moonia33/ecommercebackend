from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.db import migrations, models


def seed_pln_and_ecb_task(apps, schema_editor):
    CurrencyRate = apps.get_model("api", "CurrencyRate")
    CurrencyRate.objects.get_or_create(
        currency="PLN",
        defaults={
            "ecb_rate": Decimal("4.465500"),
            "ecb_rate_date": date(2026, 12, 15),
            "buffer_percent": Decimal("1.50"),
            "rounding_mode": "psych_99",
            "is_active": True,
        },
    )

    CrontabSchedule = apps.get_model("django_celery_beat", "CrontabSchedule")
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")

    daily, _ = CrontabSchedule.objects.get_or_create(
        minute="15", hour="17", timezone="Europe/Vilnius"
    )
    PeriodicTask.objects.get_or_create(
        name="api.sync_ecb_rates",
        defaults={
            "task": "api.tasks.sync_ecb_rates_task",
            "crontab": daily,
            "description": "Daily ECB EUR exchange rates sync (17:15 Europe/Vilnius)",
        },
    )


def unseed_pln_and_ecb_task(apps, schema_editor):
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    PeriodicTask.objects.filter(name="api.sync_ecb_rates").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0006_shopconfig_cookie_consent_version_and_more"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [
        migrations.CreateModel(
            name="CurrencyRate",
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
                    "currency",
                    models.CharField(
                        help_text="ISO-3 currency code per 1 EUR (e.g. PLN).",
                        max_length=3,
                        unique=True,
                    ),
                ),
                (
                    "ecb_rate",
                    models.DecimalField(
                        blank=True,
                        decimal_places=6,
                        help_text="Latest ECB reference rate (1 EUR = X currency).",
                        max_digits=12,
                        null=True,
                    ),
                ),
                ("ecb_rate_date", models.DateField(blank=True, null=True)),
                (
                    "buffer_percent",
                    models.DecimalField(
                        decimal_places=2,
                        default=Decimal("0.00"),
                        help_text="Percentage buffer added to ECB rate (e.g. 1.50 = +1.5%).",
                        max_digits=6,
                    ),
                ),
                (
                    "manual_rate",
                    models.DecimalField(
                        blank=True,
                        decimal_places=6,
                        help_text="Optional manual rate overriding ECB + buffer.",
                        max_digits=12,
                        null=True,
                    ),
                ),
                (
                    "rounding_mode",
                    models.CharField(
                        choices=[
                            ("exact", "Exact (0.01)"),
                            ("integer", "Whole unit (.00)"),
                            ("psych_99", "Psychological (.99)"),
                            ("psych_90", "Psychological (.90)"),
                        ],
                        default="exact",
                        max_length=16,
                    ),
                ),
                ("is_active", models.BooleanField(default=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["currency"],
            },
        ),
        migrations.RunPython(seed_pln_and_ecb_task, unseed_pln_and_ecb_task),
    ]
