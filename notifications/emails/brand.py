"""Parduotuvės tapatybė laiškui: pavadinimas, logotipas, rekvizitai, kontaktai."""
from __future__ import annotations

from email.utils import parseaddr

from django.conf import settings

from .urls import storefront_url


def default_shop():
    from api.models import Shop

    return Shop.objects.filter(is_active=True).order_by("id").first()


def _config(shop):
    if shop is None or not getattr(shop, "pk", None):
        return None
    from api.models import ShopConfig

    return ShopConfig.objects.filter(shop=shop).first()


def _billing(shop):
    if shop is None or not getattr(shop, "pk", None):
        return None
    from billing.models import ShopBillingProfile

    return ShopBillingProfile.objects.filter(shop=shop).first()


def _logo_url(config) -> str:
    explicit = (getattr(settings, "EMAIL_LOGO_URL", "") or "").strip()
    if explicit:
        return explicit
    logo = getattr(config, "logo", None)
    if not logo:
        return ""
    try:
        url = logo.url
    except Exception:
        return ""
    return url if url.startswith("https://") else ""


def support_email(billing=None) -> str:
    for raw in (
        getattr(settings, "EMAIL_SUPPORT_ADDRESS", ""),
        getattr(settings, "EMAIL_REPLY_TO", ""),
        getattr(billing, "email", ""),
        getattr(settings, "DEFAULT_FROM_EMAIL", ""),
    ):
        addr = parseaddr(raw or "")[1]
        if addr:
            return addr
    return ""


def brand_context(shop, lang: str) -> dict:
    config = _config(shop)
    billing = _billing(shop)
    site_name = (
        (getattr(config, "site_name", "") or "").strip()
        or (getattr(settings, "SITE_NAME", "") or "").strip()
        or (getattr(shop, "name", "") or "").strip()
    )
    legal_lines: list[str] = []
    if billing is not None:
        ids = " · ".join(x for x in (
            billing.legal_name,
            billing.company_code and f"{billing.company_code}",
            billing.vat_code,
        ) if x)
        address = ", ".join(x for x in (
            billing.address_line1,
            " ".join(x for x in (billing.postal_code, billing.city) if x),
        ) if x)
        legal_lines = [x for x in (ids, address) if x]
    return {
        "site_name": site_name,
        "logo_url": _logo_url(config),
        "shop_url": storefront_url("/", lang, shop),
        "support_email": support_email(billing),
        "support_phone": getattr(billing, "phone", "") or "",
        "legal_lines": legal_lines,
    }
