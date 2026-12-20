from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models

from api.i18n import get_supported_language_codes, validate_supported_language_code


class PaymentMethod(models.Model):
    class Kind(models.TextChoices):
        OFFLINE = "offline", "Offline"
        GATEWAY = "gateway", "Gateway"
        COD = "cod", "Cash on delivery"

    code = models.SlugField(max_length=50, unique=True)
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.OFFLINE)
    provider = models.CharField(max_length=50, blank=True, default="")

    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=0)

    country_code = models.CharField(max_length=2, blank=True, default="")

    # When set, the method is offered only for these shipping methods
    # (blank = no restriction). E.g. COD only for LT courier/store pickup.
    allowed_shipping_methods = models.ManyToManyField(
        "shipping.ShippingMethod", blank=True,
        related_name="allowed_payment_methods")

    instructions = models.TextField(blank=True, default="")

    image = models.ImageField(upload_to="payment_methods/%Y/%m/", null=True, blank=True)

    bank_account_iban = models.CharField(max_length=64, blank=True, default="")
    bank_account_bic = models.CharField(max_length=32, blank=True, default="")
    bank_account_beneficiary = models.CharField(max_length=200, blank=True, default="")
    bank_account_bank_name = models.CharField(max_length=200, blank=True, default="")
    bank_account_purpose_template = models.CharField(max_length=255, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "code"]
        indexes = [
            models.Index(fields=["is_active", "country_code", "sort_order"]),
            models.Index(fields=["code", "is_active"]),
        ]

    def __str__(self) -> str:
        return self.code

    def instructions_for_order(
        self,
        *,
        order_id: int | None = None,
        language_code: str = "",
        shop=None,
    ) -> str:
        from api.i18n import normalize_language_code, translation_lookup_languages

        lang = normalize_language_code(language_code)
        if lang and self.pk:
            langs = translation_lookup_languages(lang, shop=shop)
            if langs:
                order_idx = {c: i for i, c in enumerate(langs)}
                best: tuple[int, str] | None = None
                for tr in PaymentMethodTranslation.objects.filter(
                    payment_method_id=self.pk,
                    language_code__in=langs,
                ).only("language_code", "instructions"):
                    txt = (tr.instructions or "").strip()
                    if not txt:
                        continue
                    idx = order_idx.get((tr.language_code or "").lower(), 10_000)
                    if best is None or idx < best[0]:
                        best = (idx, txt)
                if best is not None:
                    txt = best[1]
                    if order_id is not None:
                        txt = txt.replace("{order_id}", str(order_id))
                    return txt

        base = (self.instructions or "").strip()
        if base:
            if order_id is not None:
                base = base.replace("{order_id}", str(order_id))
            return base

        labels = {
            "lt": ("Gavėjas", "Bankas", "Paskirtis"),
            "pl": ("Odbiorca", "Bank", "Tytuł przelewu"),
            "en": ("Beneficiary", "Bank", "Payment reference"),
            "lv": ("Saņēmējs", "Banka", "Maksājuma mērķis"),
        }
        beneficiary_lbl, bank_lbl, purpose_lbl = labels.get(lang) or labels["lt"]

        parts: list[str] = []
        if (self.bank_account_beneficiary or "").strip():
            parts.append(f"{beneficiary_lbl}: {self.bank_account_beneficiary.strip()}")
        if (self.bank_account_iban or "").strip():
            parts.append(f"IBAN: {self.bank_account_iban.strip()}")
        if (self.bank_account_bic or "").strip():
            parts.append(f"BIC/SWIFT: {self.bank_account_bic.strip()}")
        if (self.bank_account_bank_name or "").strip():
            parts.append(f"{bank_lbl}: {self.bank_account_bank_name.strip()}")

        purpose = (self.bank_account_purpose_template or "").strip()
        if purpose and order_id is not None:
            purpose = purpose.replace("{order_id}", str(order_id))
        if purpose:
            parts.append(f"{purpose_lbl}: {purpose}")

        return "\n".join(parts).strip()


class PaymentMethodTranslation(models.Model):
    payment_method = models.ForeignKey(
        PaymentMethod,
        on_delete=models.CASCADE,
        related_name="translations",
    )
    language_code = models.CharField(max_length=8)
    name = models.CharField(max_length=200, blank=True, default="")
    instructions = models.TextField(blank=True, default="")

    class Meta:
        unique_together = ("payment_method", "language_code")
        indexes = [
            models.Index(fields=["payment_method", "language_code"]),
        ]

    def __str__(self) -> str:
        return f"{self.payment_method.code} [{self.language_code}]"

    def clean(self):
        super().clean()
        code = (self.language_code or "").strip().lower()
        if self.pk:
            prev = (
                PaymentMethodTranslation.objects.filter(pk=self.pk)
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


class ShopPaymentMethodPolicy(models.Model):
    shop = models.ForeignKey("api.Shop", on_delete=models.CASCADE, related_name="payment_policies")
    payment_method = models.ForeignKey(
        PaymentMethod,
        on_delete=models.CASCADE,
        related_name="shop_policies",
    )
    country_code = models.CharField(max_length=2, blank=True, default="")
    is_active = models.BooleanField(default=True)
    sort_order_override = models.IntegerField(null=True, blank=True)
    name_override = models.CharField(max_length=200, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "payment_method", "country_code"],
                name="uniq_shop_payment_policy",
            )
        ]
        indexes = [
            models.Index(fields=["shop", "country_code", "is_active"]),
            models.Index(fields=["shop", "payment_method", "is_active"]),
        ]

    def __str__(self) -> str:
        cc = self.country_code or "*"
        return f"{self.shop.code}:{self.payment_method.code}:{cc}"


class ShopMontonioConfig(models.Model):
    shop = models.OneToOneField(
        "api.Shop",
        on_delete=models.CASCADE,
        related_name="montonio_config",
    )
    is_active = models.BooleanField(default=True)
    access_key = models.CharField(max_length=255, blank=True, default="")
    secret_key = models.CharField(max_length=255, blank=True, default="")
    api_url = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Sandbox: https://sandbox-stargate.montonio.com/api | Prod: https://stargate.montonio.com/api",
    )
    return_url = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Optional per-shop storefront return URL (e.g. https://ifisher.pl/checkout/return).",
    )
    notification_url = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Optional per-shop webhook URL (defaults to global MONTONIO_NOTIFICATION_URL).",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["shop__code"]

    def __str__(self) -> str:
        return f"{self.shop.code} montonio"

    def clean(self):
        from django.core.exceptions import ValidationError
        from payments.montonio import ALLOWED_API_URLS

        url = (self.api_url or "").strip().rstrip("/")
        if url and url not in ALLOWED_API_URLS:
            raise ValidationError(
                {"api_url": f"Allowed Montonio API URLs: {', '.join(sorted(ALLOWED_API_URLS))}"}
            )

    def _invalidate_cache(self):
        from django.core.cache import cache

        if self.shop_id:
            cache.delete(f"montonio-cfg:{int(self.shop_id)}")

    def save(self, *args, **kwargs):
        res = super().save(*args, **kwargs)
        self._invalidate_cache()
        return res

    def delete(self, *args, **kwargs):
        sid = self.shop_id
        res = super().delete(*args, **kwargs)
        if sid:
            from django.core.cache import cache

            cache.delete(f"montonio-cfg:{int(sid)}")
        return res
