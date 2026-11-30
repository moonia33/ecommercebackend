from __future__ import annotations

from django.db import models
from django.db.models import Q


class LegacyRedirect(models.Model):
    """Senos svetainės (PrestaShop) URL -> naujas objektas; frontas daro vieno hop'o 301.

    Taikinys saugomas kaip objektas (ne galutinis URL), todėl pasikeitus slug'ui
    peradresavimas vis tiek veda tiesiai į dabartinį adresą.
    """

    class TargetType(models.TextChoices):
        PRODUCT = "product", "Product"
        CATEGORY = "category", "Category"
        BRAND = "brand", "Brand"
        CMS = "cms", "CMS page"
        PATH = "path", "Path"

    shop = models.ForeignKey(
        "api.Shop", on_delete=models.CASCADE, null=True, blank=True, related_name="legacy_redirects"
    )
    source = models.CharField(max_length=32, default="prestashop")
    old_path = models.CharField(max_length=500, help_text="Normalizuotas kelias: be query, mažosiomis, be galinio /.")
    legacy_kind = models.CharField(max_length=16, blank=True, default="")
    legacy_id = models.CharField(max_length=32, blank=True, default="")
    language_code = models.CharField(max_length=10, blank=True, default="")
    target_type = models.CharField(max_length=16, choices=TargetType.choices)
    product = models.ForeignKey(
        "catalog.Product", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    category = models.ForeignKey(
        "catalog.Category", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    brand = models.ForeignKey(
        "catalog.Brand", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    target_slug = models.CharField(max_length=255, blank=True, default="")
    target_path = models.CharField(max_length=500, blank=True, default="")
    hits = models.PositiveIntegerField(default=0)
    last_hit_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["old_path"], condition=Q(shop__isnull=True), name="uniq_legacy_redirect_global_path"
            ),
            models.UniqueConstraint(
                fields=["shop", "old_path"], condition=Q(shop__isnull=False), name="uniq_legacy_redirect_shop_path"
            ),
        ]
        indexes = [models.Index(fields=["legacy_kind", "legacy_id"])]

    def __str__(self) -> str:
        return f"{self.old_path} -> {self.target_type}"
