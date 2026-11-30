"""Senų (PrestaShop) URL peradresavimas į naujus FE adresus.

Paieškos tvarka: tikslus kelias -> PS ID iš kelio formato -> PS ID iš query
(`id_product`, `id_category`, `id_manufacturer`). Grąžinamas galutinis adresas
(vienas hop'as): santykinis kelias tame pačiame domene arba absoliutus URL,
jei kalbai yra atskiras aktyvus shop domenas.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote

from django.db.models import F, Q
from django.utils import timezone

from api.i18n import get_default_language_code
from api.models import Shop

from .localization import localize_brand, localize_category, localize_product
from .models import Category, LegacyRedirect, Product
from .shop_scope import apply_shop_product_scope

LEGACY_LANGS = frozenset({"lt", "en", "pl", "lv", "et", "ru", "de"})
MAX_PATH_LEN = 500

_LANG_PREFIX = re.compile(r"^/([a-z]{2})(?=/|$)")
# Dabartinis PS formatas: /{id}/{slug}; PS numatytieji: /{kat}/{id}-{slug}.html, /{id}-{slug}.html
_PRODUCT_PATTERNS = (
    re.compile(r"^/(\d+)(?:/[^/]*)?$"),
    re.compile(r"^(?:/[^/]+)?/(\d+)-[^/]*\.html$"),
)
_CATEGORY_PATTERN = re.compile(r"^/(\d+)-[^/.]+$")
_QUERY_KINDS = (("id_product", "product"), ("id_category", "category"), ("id_manufacturer", "brand"))


@dataclass(frozen=True)
class RedirectTarget:
    location: str
    external: bool
    target_type: str


def normalize_path(raw: str) -> str:
    path = unquote((raw or "").split("?", 1)[0].split("#", 1)[0]).strip().lower()
    path = re.sub(r"/{2,}", "/", path)
    if not path.startswith("/"):
        path = "/" + path
    if len(path) > 1:
        path = path.rstrip("/")
    return path[:MAX_PATH_LEN]


def split_language(path: str) -> tuple[str, str]:
    m = _LANG_PREFIX.match(path)
    if m and m.group(1) in LEGACY_LANGS:
        rest = path[m.end():] or "/"
        return m.group(1), rest
    return "", path


def _shop_filter(shop: Shop | None) -> Q:
    if shop is None:
        return Q(shop__isnull=True)
    return Q(shop__isnull=True) | Q(shop_id=shop.id)


def _pick(qs, shop: Shop | None, language: str):
    rows = list(qs.select_related("product", "category", "brand")[:20])
    if not rows:
        return None

    def rank(r: LegacyRedirect):
        return (0 if shop is not None and r.shop_id == shop.id else 1, 0 if r.language_code == language else 1, r.id)

    return min(rows, key=rank)


def find_redirect(path: str, query: str, shop: Shop | None) -> tuple[LegacyRedirect | Category | None, str]:
    """Grąžina (LegacyRedirect arba Category pagal import_code, senos nuorodos kalba)."""
    key = normalize_path(path)
    language, rest = split_language(key)
    scope = _shop_filter(shop)

    row = _pick(LegacyRedirect.objects.filter(scope, old_path=key), shop, language)
    if row is not None:
        return row, row.language_code or language

    candidates: list[tuple[str, str]] = []
    for pattern in _PRODUCT_PATTERNS:
        m = pattern.match(rest)
        if m:
            candidates.append(("product", m.group(1)))
            break
    m = _CATEGORY_PATTERN.match(rest)
    if m and not candidates:
        candidates.append(("category", m.group(1)))
    params = parse_qs(query or "")
    for param, kind in _QUERY_KINDS:
        value = (params.get(param) or [""])[0]
        if value.isdigit():
            candidates.append((kind, value))

    for kind, legacy_id in candidates:
        row = _pick(
            LegacyRedirect.objects.filter(scope, legacy_kind=kind, legacy_id=legacy_id), shop, language
        )
        if row is not None:
            # Pagal ID rasta eilutė gali būti kitos kalbos; be prefikso – numatytoji kalba.
            return row, language
        if kind == "category":
            cat = Category.objects.filter(import_code=legacy_id, is_active=True).first()
            if cat is not None:
                return cat, language
    return None, language


# PS kalba → nauja kalba: lt/pl/lv lieka savo domene, visos kitos (de, ru, et...) → en.
OWN_DOMAIN_LANGS = frozenset({"lt", "pl", "lv"})
FALLBACK_LANG = "en"


def target_language(language: str) -> str:
    if not language or language in OWN_DOMAIN_LANGS:
        return language
    return FALLBACK_LANG


def _target_shop(language: str, current: Shop | None) -> tuple[Shop | None, str]:
    """Shop, kurio domene rodoma ta kalba; jei tokio nėra – dabartinis shop ir jo kalba."""
    language = target_language(language)
    if language and current is not None and current.default_language_code == language:
        return current, language
    if language:
        other = Shop.objects.filter(is_active=True, default_language_code=language).order_by("id").first()
        if other is not None:
            return other, language
    fallback = current.default_language_code if current is not None else get_default_language_code()
    return current, fallback


def _category_path(category: Category | None, language: str) -> str | None:
    while category is not None and not category.is_active:
        category = category.parent
    if category is None:
        return None
    return f"/k/{localize_category(category, language_code=language)['slug']}"


def _product_path(product: Product | None, shop: Shop | None, language: str) -> str | None:
    if product is None:
        return None
    if product.is_active:
        scoped = apply_shop_product_scope(
            qs=Product.objects.filter(pk=product.pk, is_active=True), shop_id=(shop.id if shop else None)
        )
        if scoped.exists():
            return f"/p/{localize_product(product, language_code=language)['slug']}"
    return _category_path(product.category, language)


def _cms_page_exists(shop: Shop, slug: str) -> bool:
    """CMS puslapis gali būti tik vieno shop'o – kitame domene jis būtų 404.
    `/info/{slug}` rodo ir teisinius dokumentus (cms.api.cms_page_detail)."""
    from cms.models import CmsPage
    from legal.services import document_by_slug, history

    doc = document_by_slug(shop, slug)
    if doc is not None and history(doc):
        return True
    return CmsPage.objects.filter(
        Q(shop_id=shop.id) | Q(shop__isnull=True), slug=slug, is_active=True
    ).exists()


def build_target(obj, language: str, current: Shop | None) -> RedirectTarget | None:
    shop, lang = _target_shop(language, current)
    if isinstance(obj, Category):
        path, target_type = _category_path(obj, lang), "category"
    else:
        target_type = obj.target_type
        T = LegacyRedirect.TargetType
        if target_type == T.PRODUCT:
            path = _product_path(obj.product, shop, lang)
        elif target_type == T.CATEGORY:
            path = _category_path(obj.category, lang)
        elif target_type == T.BRAND:
            brand = obj.brand
            path = f"/g/{localize_brand(brand, language_code=lang)['slug']}" if brand and brand.is_active else None
        elif target_type == T.CMS:
            path = f"/info/{obj.target_slug}" if obj.target_slug else None
            if path and shop is not None and current is not None and shop.id != current.id:
                if not _cms_page_exists(shop, obj.target_slug):
                    shop = current
        else:
            # Laisvas kelias lieka dabartiniame domene (FE lokalizuoja maršrutą).
            shop = current
            path = obj.target_path or None
    if not path:
        path, target_type = "/", "home"
    if shop is not None and current is not None and shop.id != current.id:
        return RedirectTarget(location=f"https://{shop.primary_domain}{path}", external=True, target_type=target_type)
    return RedirectTarget(location=path, external=False, target_type=target_type)


def resolve_legacy_url(path: str, query: str, shop: Shop | None) -> RedirectTarget | None:
    if not path or len(path) > 2 * MAX_PATH_LEN:
        return None
    obj, language = find_redirect(path, query, shop)
    if obj is None:
        return None
    target = build_target(obj, language, shop)
    if isinstance(obj, LegacyRedirect):
        LegacyRedirect.objects.filter(pk=obj.pk).update(hits=F("hits") + 1, last_hit_at=timezone.now())
    if target is not None and not target.external and normalize_path(target.location) == normalize_path(path):
        return None  # niekada neperadresuoti į save
    return target
