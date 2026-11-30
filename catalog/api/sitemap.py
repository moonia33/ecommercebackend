from __future__ import annotations

from datetime import datetime

from django.core.cache import cache
from ninja import Schema
from ninja.errors import HttpError

from api.i18n import (
    get_default_language_code,
    get_request_language_code,
    get_supported_language_codes,
    normalize_language_code,
    translation_fallback_chain,
)

from ..models import (
    Brand,
    BrandTranslation,
    Category,
    CategoryTranslation,
    Product,
    ProductTranslation,
)
from ..shop_scope import apply_shop_product_scope
from .shared import _shop_or_404_when_strict, router

SITEMAP_PAGE_SIZE = 10000
SITEMAP_CACHE_SECONDS = 3600
SITEMAP_KINDS = ("products", "categories", "brands")


class SitemapEntryOut(Schema):
    slug: str
    updated_at: datetime | None = None


class SitemapPageOut(Schema):
    kind: str
    language_code: str
    page: int
    pages: int
    count: int
    items: list[SitemapEntryOut]


def _localized_slugs(translation_model, fk: str, ids: list[int], langs: list[str]) -> dict[int, str]:
    if not langs or not ids:
        return {}
    rank = {code: i for i, code in enumerate(langs)}
    best: dict[int, tuple[int, str]] = {}
    rows = (
        translation_model.objects.filter(**{f"{fk}__in": ids}, language_code__in=langs)
        .exclude(slug="")
        .values_list(fk, "language_code", "slug")
    )
    for obj_id, code, slug in rows:
        r = rank[code]
        if obj_id not in best or r < best[obj_id][0]:
            best[obj_id] = (r, slug)
    return {k: v[1] for k, v in best.items()}


def _product_entries(scoped, langs, page):
    count = scoped.count()
    offset = (page - 1) * SITEMAP_PAGE_SIZE
    rows = list(
        scoped.order_by("id").values_list("id", "slug", "updated_at")[offset : offset + SITEMAP_PAGE_SIZE]
    )
    slugs = _localized_slugs(ProductTranslation, "product_id", [r[0] for r in rows], langs)
    items = [{"slug": slugs.get(pid) or slug, "updated_at": upd} for pid, slug, upd in rows]
    return count, items


def _category_entries(scoped, langs):
    used = set(scoped.values_list("category_id", flat=True).distinct()) - {None}
    if used:
        used |= set(
            Category.objects.filter(id__in=used).get_ancestors().values_list("id", flat=True)
        )
    rows = list(
        Category.objects.filter(id__in=used, is_active=True).order_by("tree_id", "lft").values_list("id", "slug")
    )
    slugs = _localized_slugs(CategoryTranslation, "category_id", [r[0] for r in rows], langs)
    return [{"slug": slugs.get(cid) or slug} for cid, slug in rows]


def _brand_entries(scoped, langs):
    rows = list(
        Brand.objects.filter(is_active=True, products__in=scoped)
        .distinct()
        .order_by("id")
        .values_list("id", "slug")
    )
    slugs = _localized_slugs(BrandTranslation, "brand_id", [r[0] for r in rows], langs)
    return [{"slug": slugs.get(bid) or slug} for bid, slug in rows]


@router.get("/sitemap/{kind}", response=SitemapPageOut)
def catalog_sitemap(request, kind: str, page: int = 1, language_code: str | None = None):
    """Indeksuojamų katalogo objektų slug'ai sitemap'ui (aktyvi kalba, shop scope)."""
    if kind not in SITEMAP_KINDS:
        raise HttpError(404, "Unknown sitemap kind")
    page = max(1, int(page or 1))
    language_code = normalize_language_code(language_code) or get_request_language_code(request)
    if language_code not in get_supported_language_codes():
        raise HttpError(404, "Unsupported language")
    shop = _shop_or_404_when_strict(request)
    shop_id = int(shop.id) if shop else None

    cache_key = f"catalog:sitemap:v1:{shop_id or 'x'}:{language_code}:{kind}:{page}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    # Kaip localize_*: bazinis slug'as stovi bazinės kalbos vietoje grandinėje,
    # todėl vertimas laimi tik būdamas prieš ją.
    chain = translation_fallback_chain(language_code)
    base = get_default_language_code()
    langs = chain[: chain.index(base)] if base in chain else chain
    scoped = apply_shop_product_scope(qs=Product.objects.filter(is_active=True), shop_id=shop_id)
    if kind == "products":
        count, items = _product_entries(scoped, langs, page)
    else:
        if page != 1:
            raise HttpError(404, "Page not found")
        items = _category_entries(scoped, langs) if kind == "categories" else _brand_entries(scoped, langs)
        count = len(items)
    pages = max(1, -(-count // SITEMAP_PAGE_SIZE)) if kind == "products" else 1
    if page > pages:
        raise HttpError(404, "Page not found")

    payload = {
        "kind": kind,
        "language_code": language_code,
        "page": page,
        "pages": pages,
        "count": count,
        "items": items,
    }
    cache.set(cache_key, payload, SITEMAP_CACHE_SECONDS)
    return payload
