"""GPSR (ES) 2023/988: gamintojo ir atsakingo asmens ES duomenys, saugos tekstų vertimai."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models

from .shared import _normalize_and_validate_translation_language_code

EU_COUNTRIES = frozenset({
    "AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR", "GR", "HR",
    "HU", "IE", "IT", "LT", "LU", "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK",
})


class ResponsiblePerson(models.Model):
    """Atsakingas ekonominės veiklos vykdytojas ES (GPSR 16 str.): importuotojas,
    įgaliotasis atstovas ar užsakymų įvykdymo paslaugų teikėjas. Vienas asmuo
    dažnai atstovauja kelis gamintojus, todėl atskiras įrašas."""

    name = models.CharField(max_length=255)
    address = models.TextField(help_text="Pašto adresas: gatvė, pašto kodas, miestas.")
    country_code = models.CharField(max_length=2, help_text="ISO 3166-1 alpha-2, pvz. LT.")
    email = models.EmailField(blank=True, default="")
    phone = models.CharField(max_length=50, blank=True, default="")
    website = models.URLField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "atsakingas asmuo ES"
        verbose_name_plural = "atsakingi asmenys ES"

    def __str__(self) -> str:
        return self.name

    def clean(self):
        super().clean()
        self.country_code = (self.country_code or "").strip().upper()
        errors = {}
        if self.country_code not in EU_COUNTRIES:
            errors["country_code"] = "Atsakingas asmuo turi būti įsisteigęs ES."
        if not (self.email or self.website):
            errors["email"] = "Reikia el. pašto arba svetainės."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.country_code = (self.country_code or "").strip().upper()
        super().save(*args, **kwargs)


class SafetyTextTranslation(models.Model):
    """Saugos įspėjimų / ingredientų (`Product.additional_info`) vertimai.

    Tiekėjų tekstai kartojasi (pvz. vienas „HOOK WARNING“ šimtams prekių),
    todėl verčiama pagal šaltinio teksto sha256, ne pagal prekę."""

    source_hash = models.CharField(max_length=64)
    language_code = models.CharField(max_length=10)
    text = models.TextField()
    # Ranka pataisytas vertimas – automatinis vertimas jo neperrašo.
    is_manual = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source_hash", "language_code"],
                name="uniq_safety_text_translation",
            ),
        ]
        verbose_name = "saugos teksto vertimas"
        verbose_name_plural = "saugos tekstų vertimai"

    def __str__(self) -> str:
        return f"{self.source_hash[:10]}:{self.language_code}"

    def clean(self):
        super().clean()
        self.language_code = _normalize_and_validate_translation_language_code(self.language_code)
