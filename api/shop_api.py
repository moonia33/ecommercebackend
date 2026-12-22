from __future__ import annotations

from django.core.cache import cache
from ninja import Router, Schema

from .models import Shop, ShopConfig
from .shop_context import get_request_shop, is_single_country_shop

router = Router(tags=["shop"])

CACHE_TTL = 300


class ShopLocaleOut(Schema):
    language_code: str
    url: str
    current: bool = False


class ShopConfigOut(Schema):
    code: str = ""
    name: str = ""
    site_name: str = ""
    logo_url: str | None = None
    logo_dark_url: str | None = None
    favicon_url: str | None = None
    default_title: str = ""
    default_description: str = ""
    terms_url: str = ""
    privacy_url: str = ""
    enable_checkout: bool = True
    enable_catalog: bool = True
    gtm_container_id: str = ""
    ga4_measurement_id: str = ""
    meta_pixel_id: str = ""
    cookie_consent_version: int = 1
    default_country_code: str = "LT"
    default_language_code: str = "lt"
    currency: str = "EUR"
    allow_country_selection: bool = False
    # Kalbų perjungiklis: viena kalba = vienas aktyvus shop su savo domenu.
    locales: list[ShopLocaleOut] = []


def shop_locales(current: Shop | None) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for shop in Shop.objects.filter(is_active=True).only("id", "primary_domain", "default_language_code").order_by("id"):
        lang = (shop.default_language_code or "").lower()
        if not lang or lang in seen:
            continue
        if current is not None and lang == (current.default_language_code or "").lower() and shop.id != current.id:
            continue
        seen.add(lang)
        out.append({
            "language_code": lang,
            "url": f"https://{shop.primary_domain}/",
            "current": current is not None and shop.id == current.id,
        })
    return out if len(out) > 1 else []


def shop_config_cache_key(shop_id: int | None) -> str:
    return f"shop:config:{shop_id if shop_id is not None else 'null'}"


@router.get("/config", response=ShopConfigOut)
def shop_config(request):
    shop = get_request_shop(request)
    key = shop_config_cache_key(shop.id if shop else None)
    cached = cache.get(key)
    if cached is not None:
        return cached

    out: dict = {}
    if shop is not None:
        out = {
            "code": shop.code,
            "name": shop.name,
            "default_country_code": (shop.default_country_code or "LT").strip().upper(),
            "default_language_code": (shop.default_language_code or "lt").strip().lower(),
            "currency": (shop.currency or "EUR").strip().upper(),
            "allow_country_selection": not is_single_country_shop(shop),
            "locales": shop_locales(shop),
        }
        cfg = ShopConfig.objects.filter(shop=shop).first()
        if cfg is not None:
            out.update(
                site_name=cfg.site_name,
                logo_url=(cfg.logo.url if cfg.logo else None),
                logo_dark_url=(cfg.logo_dark.url if cfg.logo_dark else None),
                favicon_url=(cfg.favicon.url if cfg.favicon else None),
                default_title=cfg.default_title,
                default_description=cfg.default_description,
                terms_url=cfg.terms_url,
                privacy_url=cfg.privacy_url,
                enable_checkout=cfg.enable_checkout,
                enable_catalog=cfg.enable_catalog,
                gtm_container_id=cfg.gtm_container_id.strip(),
                ga4_measurement_id=cfg.ga4_measurement_id.strip(),
                meta_pixel_id=cfg.meta_pixel_id.strip(),
                cookie_consent_version=cfg.cookie_consent_version,
            )
    data = ShopConfigOut(**out).dict()
    cache.set(key, data, CACHE_TTL)
    return data
