"""Nuorodos į parduotuvę: kalbos domenas + lokalizuotas kelias."""
from __future__ import annotations

from django.conf import settings

# Sinchronizuota su bz_sveltefront vite.config.ts ROUTE_ALIASES:
# LT domene keliai lietuviški, kitų kalbų domenuose – angliški.
LT_ROUTE_ALIASES = {
    "/akcijos": "/deals",
    "/gamintojai": "/brands",
    "/grazinimas": "/returns",
    "/ispardavimas": "/outlet",
    "/katalogas": "/catalog",
    "/kategorijos": "/categories",
    "/kolekcijos": "/collections",
    "/krepselis": "/cart",
    "/megstamos": "/favorites",
    "/naujienos": "/news",
    "/pagalba": "/help",
    "/patarimai": "/blog",
    "/parduotuves": "/stores",
    "/paskyra": "/account",
    "/prisijungti": "/login",
    "/uzsakymas": "/order",
    "/veiklos": "/activities",
}


def localize_path(path: str, lang: str) -> str:
    path = path if path.startswith("/") else f"/{path}"
    if lang == "lt":
        return path
    for lt_path, alias in LT_ROUTE_ALIASES.items():
        if path == lt_path or (
                path.startswith(lt_path) and path[len(lt_path)] in "/?#"):
            return alias + path[len(lt_path):]
    return path


def _absolute(domain: str) -> str:
    domain = (domain or "").strip().rstrip("/")
    if not domain:
        return ""
    return domain if "://" in domain else f"https://{domain}"


def storefront_base(lang: str, shop=None) -> tuple[str, str]:
    """(bazinis URL, to domeno kalba). Kalbos domenas iš STOREFRONT_URLS,
    kitaip – numatytasis parduotuvės domenas su jo kalba."""
    urls = {str(k).strip().lower(): str(v) for k, v in
            (getattr(settings, "STOREFRONT_URLS", None) or {}).items()}
    if urls.get(lang):
        return _absolute(urls[lang]), lang
    base_lang = (getattr(shop, "default_language_code", "") or "lt").lower()
    base = _absolute(getattr(settings, "STOREFRONT_URL", "") or "") \
        or _absolute(urls.get(base_lang, "")) \
        or _absolute(getattr(shop, "primary_domain", "") or "")
    return base, base_lang


def storefront_url(path: str, lang: str, shop=None) -> str:
    base, base_lang = storefront_base(lang, shop)
    return f"{base}{localize_path(path, base_lang)}" if base else ""
