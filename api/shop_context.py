from __future__ import annotations

from django.conf import settings

from .models import Shop, get_default_shop


def shop_context_enabled() -> bool:
    return bool(getattr(settings, "SHOP_CONTEXT_ENABLED", True))


def shop_context_strict() -> bool:
    return bool(getattr(settings, "SHOP_CONTEXT_STRICT", False))


def get_request_shop(request) -> Shop | None:
    if not shop_context_enabled():
        return None
    s = getattr(request, "shop", None)
    if isinstance(s, Shop):
        return s
    if shop_context_strict():
        return None
    return get_default_shop()


SINGLE_COUNTRY_SHOP_LANGS = frozenset({"lt", "lv", "pl"})


def is_single_country_shop(shop: Shop | None) -> bool:
    if shop is None:
        return False
    return (shop.default_language_code or "").strip().lower() in SINGLE_COUNTRY_SHOP_LANGS


def get_request_country_code(request, country_code: str | None = None) -> str:
    """Resolve effective country_code: explicit param if given, else shop.default_country_code (fallback 'LT')."""
    explicit = (country_code or "").strip().upper()
    if explicit:
        return explicit
    shop = get_request_shop(request)
    return (getattr(shop, "default_country_code", "") or "").strip().upper() or "LT"
