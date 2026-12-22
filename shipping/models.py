from __future__ import annotations

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models

from api.i18n import get_supported_language_codes, validate_supported_language_code


class ShippingCountry(models.Model):
    code = models.CharField(max_length=2, unique=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "code"]

    def __str__(self) -> str:
        return self.code


class ShippingCountryTranslation(models.Model):
    shipping_country = models.ForeignKey(
        ShippingCountry,
        on_delete=models.CASCADE,
        related_name="translations",
    )
    language_code = models.CharField(max_length=8)

    name = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        unique_together = ("shipping_country", "language_code")
        indexes = [
            models.Index(fields=["shipping_country", "language_code"]),
        ]

    def __str__(self) -> str:
        return f"{self.shipping_country.code} [{self.language_code}]"

    def clean(self):
        super().clean()
        try:
            self.language_code = validate_supported_language_code(self.language_code)
        except ValueError:
            code = (self.language_code or "").strip().lower()
            allowed = get_supported_language_codes()
            raise ValidationError(
                {"language_code": f"Neleistinas language_code '{code}'. Leidziami: {', '.join(sorted(allowed))}"}
            )


class Holiday(models.Model):
    date = models.DateField()
    country_code = models.CharField(max_length=2, default="LT")
    name = models.CharField(max_length=255, blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["country_code", "date"]
        constraints = [
            models.UniqueConstraint(fields=["country_code", "date"], name="uniq_holiday_country_date"),
        ]

    def __str__(self) -> str:
        return f"{self.country_code} {self.date}"


class ShippingMethod(models.Model):
    code = models.SlugField(max_length=50, unique=True)
    name = models.CharField(max_length=200)

    # e.g. "dpd", "lpexpress"
    carrier_code = models.CharField(max_length=32, blank=True, default="")

    requires_pickup_point = models.BooleanField(default=False)
    image = models.ImageField(upload_to="shipping_methods/%Y/%m/", null=True, blank=True)

    # Siuntos ribos visam krepšeliui (0 = neribojama). Netelpantis krepšelis
    # šio būdo nemato (checkout/shipping-methods) ir negali jo pasirinkti.
    max_weight_g = models.PositiveIntegerField(default=0, help_text="Maks. krepšelio svoris, g (0 = neribojama)")
    max_length_cm = models.PositiveIntegerField(default=0, help_text="Didžiausia talpa: ilgis, cm (0 = neribojama)")
    max_width_cm = models.PositiveIntegerField(default=0, help_text="Didžiausia talpa: plotis, cm")
    max_height_cm = models.PositiveIntegerField(default=0, help_text="Didžiausia talpa: aukštis, cm")
    allow_unknown_size = models.BooleanField(
        default=True,
        help_text="Leisti, kai prekės svoris ar matmenys nežinomi (0)",
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "code"]

    def __str__(self) -> str:
        return f"{self.code} - {self.name}"


class ShippingMethodTranslation(models.Model):
    shipping_method = models.ForeignKey(
        ShippingMethod,
        on_delete=models.CASCADE,
        related_name="translations",
    )
    language_code = models.CharField(max_length=8)
    name = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        unique_together = ("shipping_method", "language_code")
        indexes = [
            models.Index(fields=["shipping_method", "language_code"]),
        ]

    def __str__(self) -> str:
        return f"{self.shipping_method.code} [{self.language_code}]"

    def clean(self):
        super().clean()
        code = (self.language_code or "").strip().lower()
        if self.pk:
            prev = (
                ShippingMethodTranslation.objects.filter(pk=self.pk)
                .values_list("language_code", flat=True)
                .first()
            )
            if prev and prev.strip().lower() == code:
                self.language_code = code
                return
        try:
            self.language_code = validate_supported_language_code(self.language_code)
        except ValueError:
            allowed = get_supported_language_codes()
            raise ValidationError(
                {"language_code": f"Neleistinas language_code '{code}'. Leidziami: {', '.join(sorted(allowed))}"}
            )


class ShippingRate(models.Model):
    method = models.ForeignKey(
        ShippingMethod, on_delete=models.CASCADE, related_name="rates"
    )
    # ISO 3166-1 alpha-2
    country_code = models.CharField(max_length=2, default="LT")

    # MVP: EUR-only, net (excl VAT)
    net_eur = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal("0.00"))
    # Fizinių prekių suma (su PVM), nuo kurios viena siunta nemokama.
    free_over_gross_eur = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Nemokamas pristatymas, kai prekių suma su PVM ≥ ši riba. "
                  "Siunčiant atskirai – nemokama viena siunta. Tuščia = netaikoma.")

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["method__sort_order", "method__code", "country_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["method", "country_code"], name="uniq_shipping_rate_per_country"
            )
        ]

    def __str__(self) -> str:
        return f"{self.method.code} {self.country_code}: {self.net_eur} EUR net"


class DeliveryRule(models.Model):
    class Kind(models.TextChoices):
        LEAD_TIME = "lead_time", "Lead time"
        CYCLE = "cycle", "Cycle"

    code = models.SlugField(max_length=100, unique=True)
    name = models.CharField(max_length=255, blank=True, default="")
    is_active = models.BooleanField(default=True)
    priority = models.IntegerField(default=0)

    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.LEAD_TIME)

    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True)
    timezone = models.CharField(max_length=64, default="Europe/Vilnius")

    # Targeting
    channel = models.CharField(max_length=20, blank=True, default="")
    warehouse = models.ForeignKey(
        "catalog.Warehouse",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="delivery_rules",
    )
    brand = models.ForeignKey(
        "catalog.Brand",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="delivery_rules",
    )
    category = models.ForeignKey(
        "catalog.Category",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="delivery_rules",
    )
    product_group = models.ForeignKey(
        "catalog.ProductGroup",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="delivery_rules",
    )
    product = models.ForeignKey(
        "catalog.Product",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="delivery_rules",
    )

    # Variant A: lead-time
    processing_business_days_min = models.PositiveSmallIntegerField(default=0)
    processing_business_days_max = models.PositiveSmallIntegerField(default=0)
    shipping_business_days_min = models.PositiveSmallIntegerField(default=0)
    shipping_business_days_max = models.PositiveSmallIntegerField(default=0)
    cutoff_time = models.TimeField(null=True, blank=True)

    # Variant B2: cycle-based dropship
    order_window_start_weekday = models.PositiveSmallIntegerField(null=True, blank=True)
    order_window_start_time = models.TimeField(null=True, blank=True)
    order_window_end_weekday = models.PositiveSmallIntegerField(null=True, blank=True)
    order_window_end_time = models.TimeField(null=True, blank=True)

    supplier_inbound_business_days_min = models.PositiveSmallIntegerField(default=0)
    supplier_inbound_business_days_max = models.PositiveSmallIntegerField(default=0)
    warehouse_pack_business_days_min = models.PositiveSmallIntegerField(default=0)
    warehouse_pack_business_days_max = models.PositiveSmallIntegerField(default=0)
    carrier_business_days_min = models.PositiveSmallIntegerField(default=0)
    carrier_business_days_max = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["-priority", "code"]

    def __str__(self) -> str:
        return self.code


class ShopShippingMethodPolicy(models.Model):
    shop = models.ForeignKey("api.Shop", on_delete=models.CASCADE, related_name="shipping_policies")
    method = models.ForeignKey(ShippingMethod, on_delete=models.CASCADE, related_name="shop_policies")
    country_code = models.CharField(max_length=2, blank=True, default="")
    is_active = models.BooleanField(default=True)
    net_eur_override = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    sort_order_override = models.IntegerField(null=True, blank=True)
    free_over_gross = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Nemokamas pristatymas, kai prekių suma su PVM po nuolaidų (parduotuvės valiuta) "
                  "≥ šios. Tuščia – nemokamo pristatymo nėra.",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "method", "country_code"],
                name="uniq_shop_shipping_policy",
            )
        ]
        indexes = [
            models.Index(fields=["shop", "country_code", "is_active"]),
            models.Index(fields=["shop", "method", "is_active"]),
        ]

    def __str__(self) -> str:
        cc = self.country_code or "*"
        return f"{self.shop.code}:{self.method.code}:{cc}"
