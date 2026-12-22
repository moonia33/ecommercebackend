from __future__ import annotations

from decimal import Decimal
import re

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, RegexValidator
from django.db import models, transaction

_UNSAFE_SVG_RE = re.compile(
    rb"<\s*(script|foreignobject|iframe|embed|object)\b|\bon[a-z]+\s*=|javascript\s*:",
    re.IGNORECASE,
)


_MAX_LOGO_SVG_BYTES = 512 * 1024


def validate_safe_logo_file(file_obj) -> None:
    """Reject oversized or active/scripted SVG payloads on uploaded shop logos."""
    name = (getattr(file_obj, "name", "") or "").lower()
    if not name.endswith(".svg"):
        return
    try:
        pos = file_obj.tell()
    except Exception:
        pos = None
    try:
        data = file_obj.read(_MAX_LOGO_SVG_BYTES + 1)
    finally:
        if pos is not None:
            try:
                file_obj.seek(pos)
            except Exception:
                pass
    if isinstance(data, str):
        data = data.encode("utf-8", errors="ignore")
    if len(data or b"") > _MAX_LOGO_SVG_BYTES:
        raise ValidationError("SVG logotipas negali viršyti 512 KB.")
    if _UNSAFE_SVG_RE.search(data or b""):
        raise ValidationError("SVG logotipe draudžiami skriptai arba įvykių atributai.")


def _normalized_language_codes() -> set[str]:
    out: set[str] = set()
    for code, _name in getattr(settings, "LANGUAGES", []):
        c = (code or "").split("-")[0].strip().lower()
        if c:
            out.add(c)
    if not out:
        fallback = (getattr(settings, "LANGUAGE_CODE", "lt") or "lt").split("-")[0].strip().lower()
        if fallback:
            out.add(fallback)
    return out


def _normalize_domain(v: str) -> str:
    return (v or "").strip().lower()


def _clean_domain(v: str) -> str:
    """Admin input: `https://Example.com/` → `example.com`."""
    d = _normalize_domain(v).split("://", 1)[-1]
    return d.split("/", 1)[0]


def _normalized_domain_list(csv_value: str) -> list[str]:
    out: list[str] = []
    for raw in (csv_value or "").split(","):
        d = _normalize_domain(raw)
        if d and d not in out:
            out.append(d)
    return out


class Shop(models.Model):
    code = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)

    primary_domain = models.CharField(max_length=255, unique=True)
    additional_domains = models.TextField(
        blank=True,
        default="",
        help_text="Comma-separated domains mapped to this shop.",
    )

    default_language_code = models.CharField(max_length=8, default="lt")
    default_country_code = models.CharField(max_length=2, default="LT")
    timezone = models.CharField(max_length=64, default="Europe/Vilnius")
    currency = models.CharField(max_length=3, default="EUR")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["code"]
        indexes = [
            models.Index(fields=["is_active", "code"]),
            models.Index(fields=["is_active", "primary_domain"]),
        ]

    def __str__(self) -> str:
        return f"{self.code} ({self.primary_domain})"

    @property
    def all_domains(self) -> list[str]:
        extra = _normalized_domain_list(self.additional_domains)
        primary = _normalize_domain(self.primary_domain)
        out = [primary] if primary else []
        for d in extra:
            if d not in out:
                out.append(d)
        return out

    def clean(self):
        supported = _normalized_language_codes()
        self.default_language_code = (self.default_language_code or "").split("-")[0].strip().lower()
        self.default_country_code = (self.default_country_code or "").strip().upper()
        self.primary_domain = _clean_domain(self.primary_domain)

        if not self.primary_domain:
            raise ValidationError({"primary_domain": "Primary domain is required."})
        if self.default_language_code not in supported:
            raise ValidationError({"default_language_code": f"Unsupported language code: {self.default_language_code}"})
        if len(self.default_country_code) != 2:
            raise ValidationError({"default_country_code": "Country code must be ISO-2."})
        if self.currency:
            self.currency = self.currency.strip().upper()
            if len(self.currency) != 3:
                raise ValidationError({"currency": "Currency must be ISO-3."})

        domains = self.all_domains
        if len(domains) != len(set(domains)):
            raise ValidationError({"additional_domains": "Duplicate domains are not allowed."})

        q = Shop.objects.exclude(id=self.id)
        conflict = q.filter(primary_domain=self.primary_domain).first()
        if conflict:
            raise ValidationError({"primary_domain": "Domain already used by another shop."})

        # Exact-match conflict check for additional domains (CSV list).
        if domains[1:]:
            for other in q.only("id", "primary_domain", "additional_domains"):
                other_domains = {_normalize_domain(other.primary_domain)}
                other_domains.update(_normalized_domain_list(other.additional_domains))
                for d in domains[1:]:
                    if d in other_domains:
                        raise ValidationError({"additional_domains": f"Domain already used: {d}"})

    def save(self, *args, **kwargs):
        self.full_clean()
        res = super().save(*args, **kwargs)
        if self.id:
            cache.delete(f"shop-currency:{int(self.id)}")
        return res

    @property
    def enabled_language_codes(self) -> list[str]:
        rows = list(
            self.languages.filter(is_active=True).order_by(
                "-is_default", "sort_order", "id"
            )
        )
        out: list[str] = []
        seen: set[str] = set()
        for row in rows:
            c = (row.language_code or "").strip().lower()
            if not c or c in seen:
                continue
            out.append(c)
            seen.add(c)
        if not out and self.default_language_code:
            out = [self.default_language_code]
        return out


class ShopLanguage(models.Model):
    shop = models.ForeignKey(
        Shop,
        on_delete=models.CASCADE,
        related_name="languages",
    )
    language_code = models.CharField(max_length=8)
    is_active = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False)
    sort_order = models.IntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["shop__code", "-is_default", "sort_order", "language_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "language_code"],
                name="uniq_shop_language",
            ),
            models.UniqueConstraint(
                fields=["shop"],
                condition=models.Q(is_default=True),
                name="uniq_shop_default_language",
            ),
        ]
        indexes = [
            models.Index(fields=["shop", "is_active", "sort_order"]),
        ]

    def __str__(self) -> str:
        return f"{self.shop.code}:{self.language_code}"

    def clean(self):
        supported = _normalized_language_codes()
        self.language_code = (self.language_code or "").split("-")[0].strip().lower()
        if self.language_code not in supported:
            raise ValidationError({"language_code": f"Unsupported language code: {self.language_code}"})
        if self.is_default and not self.is_active:
            raise ValidationError({"is_default": "Default language must be active."})

    def save(self, *args, **kwargs):
        self.full_clean()
        with transaction.atomic():
            super().save(*args, **kwargs)
            if self.is_default:
                ShopLanguage.objects.filter(shop=self.shop).exclude(id=self.id).update(is_default=False)
                if self.shop.default_language_code != self.language_code:
                    self.shop.default_language_code = self.language_code
                    self.shop.save(update_fields=["default_language_code", "updated_at"])


class ShopConfig(models.Model):
    shop = models.OneToOneField(Shop, on_delete=models.CASCADE, related_name="config")

    site_name = models.CharField(max_length=200, blank=True, default="")
    logo = models.FileField(
        upload_to="shops/%Y/%m/",
        null=True,
        blank=True,
        validators=[FileExtensionValidator(["svg", "png", "jpg", "jpeg", "webp"]), validate_safe_logo_file],
        help_text="Pagrindinis logotipas šviesiai temai (SVG arba PNG/WebP).",
    )
    logo_dark = models.FileField(
        upload_to="shops/%Y/%m/",
        null=True,
        blank=True,
        validators=[FileExtensionValidator(["svg", "png", "jpg", "jpeg", "webp"]), validate_safe_logo_file],
        help_text="Logotipo negatyvas tamsiai temai (SVG arba skaidrus PNG/WebP).",
    )
    favicon = models.ImageField(
        upload_to="shops/%Y/%m/", null=True, blank=True,
        help_text="Kvadratinis PNG (min. 512×512): naršyklės skirtukas ir apple-touch-icon.")
    default_title = models.CharField(max_length=255, blank=True, default="")
    default_description = models.TextField(blank=True, default="")

    terms_url = models.CharField(max_length=255, blank=True, default="")
    privacy_url = models.CharField(max_length=255, blank=True, default="")
    terms_version = models.CharField(max_length=50, blank=True, default="")
    privacy_version = models.CharField(max_length=50, blank=True, default="")

    enable_checkout = models.BooleanField(default=True)
    enable_catalog = models.BooleanField(default=True)
    metadata = models.JSONField(blank=True, default=dict)

    # Marketing tags, loaded by the storefront behind the cookie banner.
    gtm_container_id = models.CharField(
        max_length=32, blank=True, default="", help_text="GTM-XXXXXXX",
        validators=[RegexValidator(r"^GTM-[A-Z0-9]+$")])
    ga4_measurement_id = models.CharField(
        max_length=32, blank=True, default="", help_text="G-XXXXXXXXXX",
        validators=[RegexValidator(r"^G-[A-Z0-9]+$")])
    meta_pixel_id = models.CharField(
        max_length=32, blank=True, default="", validators=[RegexValidator(r"^[0-9]+$")])
    cookie_consent_version = models.PositiveIntegerField(
        default=1, help_text="Padidinus, visi lankytojai klausiami slapukų sutikimo iš naujo.")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["shop__code"]

    def __str__(self) -> str:
        return f"{self.shop.code} config"


class ShopEmailConfig(models.Model):
    shop = models.OneToOneField(Shop, on_delete=models.CASCADE, related_name="email_config")

    is_active = models.BooleanField(default=True)
    from_email = models.CharField(max_length=255, blank=True, default="")
    reply_to = models.CharField(max_length=255, blank=True, default="")
    smtp_host = models.CharField(max_length=255, blank=True, default="")
    smtp_port = models.PositiveIntegerField(default=587)
    smtp_user = models.CharField(max_length=255, blank=True, default="")
    smtp_password = models.CharField(max_length=255, blank=True, default="")
    smtp_use_tls = models.BooleanField(default=True)
    smtp_use_ssl = models.BooleanField(default=False)
    smtp_timeout = models.PositiveIntegerField(default=10)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["shop__code"]

    def __str__(self) -> str:
        return f"{self.shop.code} email"


class CurrencyRate(models.Model):
    class RoundingMode(models.TextChoices):
        EXACT = "exact", "Exact (0.01)"
        INTEGER = "integer", "Whole unit (.00)"
        PSYCH_99 = "psych_99", "Psychological (.99)"
        PSYCH_90 = "psych_90", "Psychological (.90)"

    currency = models.CharField(
        max_length=3,
        unique=True,
        help_text="ISO-3 currency code per 1 EUR (e.g. PLN).",
    )
    ecb_rate = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        null=True,
        blank=True,
        help_text="Latest ECB reference rate (1 EUR = X currency).",
    )
    ecb_rate_date = models.DateField(null=True, blank=True)
    buffer_percent = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Percentage buffer added to ECB rate (e.g. 1.50 = +1.5%).",
    )
    manual_rate = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        null=True,
        blank=True,
        help_text="Optional manual rate overriding ECB + buffer.",
    )
    rounding_mode = models.CharField(
        max_length=16,
        choices=RoundingMode.choices,
        default=RoundingMode.EXACT,
    )
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["currency"]

    def __str__(self) -> str:
        return f"EUR->{self.currency} ({self.effective_rate() or 'unset'})"

    def clean(self):
        self.currency = (self.currency or "").strip().upper()
        if len(self.currency) != 3:
            raise ValidationError({"currency": "Currency must be ISO-3."})
        if self.manual_rate is not None and self.manual_rate <= 0:
            raise ValidationError({"manual_rate": "Manual rate must be positive."})
        if self.ecb_rate is not None and self.ecb_rate <= 0:
            raise ValidationError({"ecb_rate": "ECB rate must be positive."})

    def effective_rate(self) -> Decimal | None:
        if self.currency == "EUR":
            return Decimal("1")
        if self.manual_rate is not None:
            return Decimal(self.manual_rate)
        if self.ecb_rate is None:
            return None
        from decimal import ROUND_HALF_UP

        buf = Decimal(self.buffer_percent or 0)
        return (Decimal(self.ecb_rate) * (Decimal("1") + buf / Decimal("100"))).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP
        )

    def _invalidate_cache(self):
        if self.currency:
            cache.delete(f"currency-rate:{self.currency.upper()}")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
        self._invalidate_cache()

    def delete(self, *args, **kwargs):
        code = self.currency
        res = super().delete(*args, **kwargs)
        if code:
            cache.delete(f"currency-rate:{code.upper()}")
        return res


class ShopPlunkConfig(models.Model):
    """Parduotuvės Plunk projektas: kiekviena parduotuvė (kalba/domenas) – atskiras projektas."""

    shop = models.OneToOneField(Shop, on_delete=models.CASCADE, related_name="plunk_config")

    is_active = models.BooleanField(default=True, help_text="Išjungus įvykiai šiai parduotuvei nesiunčiami.")
    api_url = models.CharField(max_length=255, blank=True, default="",
                               help_text="Tuščias – PLUNK_API_URL.")
    public_key = models.CharField(max_length=255, blank=True, default="", help_text="pk_…")
    secret_key = models.CharField(max_length=255, blank=True, default="",
                                  help_text="sk_…; tik DOI apsaugai.")
    double_optin = models.BooleanField(default=False)
    consent_source = models.CharField(max_length=64, blank=True, default="website_signup")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["shop__code"]

    def __str__(self) -> str:
        return f"{self.shop.code} plunk"


def get_default_shop() -> Shop | None:
    s = Shop.objects.filter(is_active=True, code="default").first()
    if s is not None:
        return s
    return Shop.objects.filter(is_active=True).order_by("code", "id").first()


def get_default_shop_id() -> int | None:
    s = get_default_shop()
    return int(s.id) if s else None
