from __future__ import annotations

from datetime import datetime

from django.db.models import F, Q
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from api.i18n import get_request_language_code, normalize_language_code
from api.shop_context import get_request_shop, shop_context_enabled, shop_context_strict

from .models import (
    CmsCategory, CmsCategoryTranslation, CmsPage, CmsPageTranslation,
    MegaMenuFeature, Menu, MenuItem, PromoMessage, StoreLocation,
)
from .schemas import (
    CmsCategoryOut, CmsPageListOut, CmsPageOut, MegaMenuFeatureOut,
    NavItemOut, NavigationOut, PromoMessageOut, StoreLocationOut,
)
from .services import translation_fallback_chain


router = Router(tags=["cms"])


def _pick_best_translation(
    *,
    page_id: int,
    language_code: str | None,
    shop=None,
    only_fields: tuple[str, ...],
):
    langs = translation_fallback_chain(language_code, shop=shop)
    translations = list(
        CmsPageTranslation.objects.filter(
            cms_page_id=page_id,
            language_code__in=langs,
        ).only(*only_fields)
    )
    order_index = {lang: i for i, lang in enumerate(langs)}
    best = None
    best_idx = 10_000
    for t in translations:
        idx = order_index.get((t.language_code or "").lower(), 10_000)
        if idx < best_idx:
            best = t
            best_idx = idx
    return best


class CmsSitemapEntryOut(Schema):
    slug: str
    updated_at: datetime


@router.get("/sitemap/pages", response=list[CmsSitemapEntryOut])
def cms_pages_sitemap(request):
    shop = get_request_shop(request)
    if shop_context_enabled() and shop_context_strict() and shop is None:
        raise HttpError(404, "Shop not resolved for host")
    scope = Q(shop__isnull=True) | Q(shop_id=shop.id) if shop is not None else Q(shop__isnull=True)
    # Shop puslapis nustelbia globalų (kaip cms_page_detail) – imamas jo laikas.
    served: dict[str, datetime] = {}
    rows = CmsPage.objects.filter(scope, is_active=True).order_by(F("shop_id").asc(nulls_first=True))
    for slug, updated_at in rows.values_list("slug", "updated_at"):
        served[slug] = updated_at
    return [{"slug": s, "updated_at": u} for s, u in sorted(served.items())]


@router.get("/pages/{slug}", response=CmsPageOut)
def cms_page_detail(
    request, slug: str, language_code: str | None = None, version: str | None = None,
):
    if language_code is None:
        language_code = get_request_language_code(request)

    shop = get_request_shop(request)
    if shop_context_enabled() and shop_context_strict() and shop is None:
        raise HttpError(404, "Shop not resolved for host")

    # Versioned legal documents (terms, privacy...) win over a plain page.
    from legal.services import page_payload

    try:
        legal = page_payload(shop, slug, language_code, version=version)
    except LookupError:
        raise HttpError(404, "Version not found")
    if legal is not None:
        return legal

    page_qs = CmsPage.objects.filter(slug=slug, is_active=True)
    if shop is not None:
        # Shop-specific page wins; global (shop=None) is the fallback so
        # every storefront gets the seeded info pages unless overridden.
        page_qs = page_qs.filter(
            Q(shop_id=shop.id) | Q(shop__isnull=True)
        ).order_by(F("shop_id").desc(nulls_last=True))
    else:
        page_qs = page_qs.filter(shop__isnull=True)

    page = page_qs.only("id", "slug", "updated_at").first()
    if page is None:
        raise HttpError(404, "Page not found")

    best = _pick_best_translation(
        page_id=int(page.id),
        language_code=language_code,
        shop=shop,
        only_fields=(
            "language_code",
            "title",
            "seo_title",
            "seo_description",
            "hero_image",
            "hero_image_alt",
            "body_markdown",
            "body_json",
        ),
    )

    title = getattr(best, "title", "") or ""
    seo_title = getattr(best, "seo_title", "") or ""
    seo_description = getattr(best, "seo_description", "") or ""
    body_markdown = getattr(best, "body_markdown", "") or ""
    hero_image = getattr(best, "hero_image", None)
    hero_image_alt = getattr(best, "hero_image_alt", "") or ""

    # Unify FE rendering: page content is delivered as content blocks.
    content_blocks = []

    if hero_image:
        src = getattr(hero_image, "url", "")
        if src:
            content_blocks.append(
                {
                    "type": "image",
                    "payload": {
                        "src": src,
                        "alt": hero_image_alt,
                    },
                }
            )

    body_json = getattr(best, "body_json", None)
    if body_json:
        from .content import rich_content_blocks

        content_blocks.extend(
            rich_content_blocks(body_json, shop=shop, language_code=language_code))
    elif body_markdown.strip():
        content_blocks.append({"type": "rich_text", "payload": {"markdown": body_markdown}})

    return {
        "slug": page.slug,
        "title": title,
        "seo_title": seo_title,
        "seo_description": seo_description,
        "updated_at": page.updated_at or timezone.now(),
        "content_blocks": content_blocks,
    }


def _shop_scoped(qs, request):
    shop = get_request_shop(request)
    if shop_context_enabled() and shop_context_strict() and shop is None:
        raise HttpError(404, "Shop not resolved for host")
    if shop is not None:
        return qs.filter(shop_id=shop.id)
    return qs.filter(shop__isnull=True)


def _best_category_translation(*, category_id: int, language_code: str | None, shop):
    langs = translation_fallback_chain(language_code, shop=shop)
    translations = list(
        CmsCategoryTranslation.objects.filter(
            category_id=category_id, language_code__in=langs)
        .only("language_code", "name", "description"))
    order_index = {lang: i for i, lang in enumerate(langs)}
    best, best_idx = None, 10_000
    for t in translations:
        idx = order_index.get((t.language_code or "").lower(), 10_000)
        if idx < best_idx:
            best, best_idx = t, idx
    return best


@router.get("/categories", response=list[CmsCategoryOut])
def cms_categories(request, language_code: str | None = None):
    if language_code is None:
        language_code = get_request_language_code(request)
    shop = get_request_shop(request)
    cats = _shop_scoped(
        CmsCategory.objects.filter(is_active=True), request)
    out = []
    for c in cats.prefetch_related("translations"):
        page_qs = c.pages.filter(is_active=True)
        if shop is not None:
            page_qs = page_qs.filter(shop_id=shop.id)
        else:
            page_qs = page_qs.filter(shop__isnull=True)
        best = _best_category_translation(
            category_id=int(c.id), language_code=language_code, shop=shop)
        out.append({
            "slug": c.slug,
            "name": getattr(best, "name", "") or "",
            "description": getattr(best, "description", "") or "",
            "icon": c.icon or "",
            "page_count": page_qs.count(),
        })
    return out


@router.get("/categories/{slug}/pages", response=list[CmsPageListOut])
def cms_category_pages(request, slug: str, language_code: str | None = None):
    if language_code is None:
        language_code = get_request_language_code(request)
    shop = get_request_shop(request)
    cat = _shop_scoped(
        CmsCategory.objects.filter(slug=slug, is_active=True), request
    ).first()
    if cat is None:
        raise HttpError(404, "Category not found")
    out = []
    for p in cat.pages.filter(is_active=True).order_by("sort_order", "slug"):
        if shop is not None:
            if p.shop_id != shop.id:
                continue
        elif p.shop_id is not None:
            continue
        best = _pick_best_translation(
            page_id=int(p.id), language_code=language_code, shop=shop,
            only_fields=("language_code", "title"))
        out.append({
            "slug": p.slug,
            "title": getattr(best, "title", "") or "",
            "updated_at": p.updated_at or timezone.now(),
        })
    return out


PRESET_URLS = {
    "discounted": "/katalogas?sort=discounted",
    "new": "/katalogas?sort=-created",
    "bestsellers": "/katalogas?sort=best_selling",
    "all_categories": "/kategorijos",
    "all_products": "/katalogas",
    "gift_cards": "/katalogas",
    "help": "/pagalba",
    "stores": "/parduotuves",
    "activities": "/veiklos",
    "favorites": "/megstamos",
    "account": "/paskyra",
    "cart": "/krepselis",
}


def _fresh_nav_version() -> int:
    # Pradinė reikšmė atsitiktinė: išnykus raktui versija nesikartoja,
    # todėl seni `cms:nav:v{N}` payload'ai nebegrįžta.
    import secrets
    return secrets.randbits(48)


def _nav_version() -> int:
    from django.core.cache import cache
    fresh = _fresh_nav_version()
    if cache.add("cms:nav:ver", fresh, timeout=None):
        return fresh
    return int(cache.get("cms:nav:ver") or fresh)


def bump_nav_version() -> None:
    """post_save/post_delete on Menu/MenuItem/MegaMenuFeature/PromoMessage family."""
    from django.core.cache import cache
    try:
        cache.incr("cms:nav:ver")
    except ValueError:
        cache.set("cms:nav:ver", _fresh_nav_version(), timeout=None)


def _best_item_translation(item, langs: list[str]):
    order_index = {lang: i for i, lang in enumerate(langs)}
    best, best_idx = None, 10_000
    for t in item.translations.all():
        idx = order_index.get((t.language_code or "").lower(), 10_000)
        if idx < best_idx:
            best, best_idx = t, idx
    return best


def _serialize_nav_item(item, *, language_code: str, langs: list[str], lang_rank: dict):
    from catalog.localization import localize_brand, localize_category

    tr = _best_item_translation(item, langs)
    kind = item.kind
    url = ""
    label = ""
    if kind == MenuItem.Kind.LINK:
        url = item.link_url or ""
    elif kind == MenuItem.Kind.PRESET:
        url = PRESET_URLS.get(item.preset or "", "") or item.link_url or ""
    elif kind == MenuItem.Kind.CATEGORY and item.category_id:
        loc = localize_category(item.category, language_code=language_code)
        url = f"/k/{loc['slug']}"
        label = loc["name"]
    elif kind == MenuItem.Kind.BRAND and item.brand_id:
        loc = localize_brand(item.brand, language_code=language_code)
        url = f"/g/{loc['slug']}"
        label = loc["name"]
    elif kind == MenuItem.Kind.CMS_PAGE and item.cms_page_id:
        best_page_tr = None
        best_idx = 10_000
        for t in item.cms_page.translations.all():
            idx = lang_rank.get((t.language_code or "").lower(), 10_000)
            if idx < best_idx:
                best_page_tr, best_idx = t, idx
        url = f"/info/{item.cms_page.slug}"
        label = (getattr(best_page_tr, "title", "") or item.cms_page.slug)

    if tr is not None and tr.title:
        label = tr.title

    return NavItemOut(
        id=int(item.id),
        kind=kind,
        label=label,
        url=url,
        icon=item.icon or "",
        badge=(tr.badge if tr and tr.badge else (item.badge or "")),
        highlight=bool(item.highlight),
        new_tab=bool(item.open_new_tab),
        show_in=item.show_in or "all",
        children=[],
    )


def _promo_messages(shop, language_code: str) -> tuple[list[PromoMessageOut], int]:
    """Aktyvūs promo juostos pranešimai tik prašoma kalba (be fallback'o į kitą
    kalbą) ir cache TTL iki artimiausios rodymo pradžios/pabaigos."""
    now = timezone.now()
    lang = normalize_language_code(language_code)
    qs = PromoMessage.objects.filter(is_active=True)
    if shop is not None:
        qs = qs.filter(Q(shop_id=shop.id) | Q(shop__isnull=True))
    else:
        qs = qs.filter(shop__isnull=True)
    ttl = 3600
    out: list[PromoMessageOut] = []
    for msg in qs.prefetch_related("translations").order_by("sort_order", "id"):
        for edge in (msg.starts_at, msg.ends_at):
            if edge is not None and edge > now:
                ttl = min(ttl, int((edge - now).total_seconds()) + 1)
        if (msg.starts_at and msg.starts_at > now) or (msg.ends_at and msg.ends_at <= now):
            continue
        text = next(
            (t.text.strip() for t in msg.translations.all()
             if t.language_code == lang and t.text.strip()), "")
        if text:
            out.append(PromoMessageOut(
                id=msg.id, text=text, url=msg.link_url, new_tab=msg.open_new_tab))
    return out, max(ttl, 1)


@router.get("/navigation", response=NavigationOut)
def cms_navigation(request, language_code: str | None = None):
    if language_code is None:
        language_code = get_request_language_code(request)
    shop = get_request_shop(request)
    shop_key = str(shop.id) if shop else "null"
    cache_key = f"cms:nav:v{_nav_version()}:{shop_key}:{language_code}"
    from django.core.cache import cache
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    langs = translation_fallback_chain(language_code, shop=shop)
    lang_rank = {lang: i for i, lang in enumerate(langs)}

    if shop_context_enabled() and shop_context_strict() and shop is None:
        raise HttpError(404, "Shop not resolved for host")

    def _menu(code: str):
        """Shop-specific menu wins; global (shop=None) is the fallback
        so a seeded default serves every storefront."""
        base = Menu.objects.filter(code=code, is_active=True)
        if shop is not None:
            mine = base.filter(shop_id=shop.id).first()
            if mine is not None:
                return mine
        return base.filter(shop__isnull=True).first()

    # Header/footer trees — one query per menu, recurse in memory.
    def _menu_tree(code: str) -> list[NavItemOut]:
        menu = _menu(code)
        if menu is None:
            return []
        all_items = list(
            menu.items.filter(is_active=True)
            .select_related("category", "brand", "cms_page")
            .prefetch_related(
                "translations", "category__translations",
                "brand__translations", "cms_page__translations",
            )
            .order_by("tree_id", "lft")
        )
        by_parent: dict[int | None, list] = {}
        for it in all_items:
            by_parent.setdefault(it.parent_id, []).append(it)

        def _build(item):
            out = _serialize_nav_item(
                item, language_code=language_code,
                langs=langs, lang_rank=lang_rank)
            out.children = [
                _build(ch) for ch in by_parent.get(item.id, [])]
            return out

        return [_build(r) for r in by_parent.get(None, [])]

    items_out = _menu_tree("header")
    footers_out = _menu_tree("footer")
    bottom_out = _menu_tree("footer_bottom")

    promo_messages, cache_ttl = _promo_messages(shop, language_code)
    promo_out = None
    if promo_messages:
        first = promo_messages[0]
        promo_out = NavItemOut(
            id=first.id, kind="link", label=first.text, url=first.url,
            new_tab=first.new_tab)

    # Mega-menu promo cards keyed by root category ("default" = fallback).
    # Shop-specific cards are merged over the global defaults.
    mega_features: dict[str, MegaMenuFeatureOut] = {}
    feats_qs = MegaMenuFeature.objects.filter(is_active=True)
    if shop is not None:
        feats_qs = feats_qs.filter(Q(shop_id=shop.id) | Q(shop__isnull=True))
        feats = sorted(
            feats_qs.prefetch_related("translations"),
            key=lambda f: (0 if f.shop_id else 1, f.sort_order, f.id))
    else:
        feats = feats_qs.filter(shop__isnull=True).prefetch_related(
            "translations").order_by("sort_order", "id")
    for f in feats:
        key = str(f.category_id) if f.category_id else "default"
        if key in mega_features:
            continue
        tr = _best_item_translation(f, langs)
        mega_features[key] = MegaMenuFeatureOut(
            title=(getattr(tr, "title", "") or ""),
            text=(getattr(tr, "text", "") or ""),
            image_url=f.image_resolved or "",
            url=f.link_url or "",
            cta_label=(getattr(tr, "cta_label", "") or ""),
        )

    out = NavigationOut(
        promo=promo_out, promo_messages=promo_messages,
        items=items_out, footers=footers_out,
        bottom_links=bottom_out, mega_features=mega_features)
    cache.set(cache_key, out, cache_ttl)
    return out


@router.get("/stores", response=list[StoreLocationOut])
def cms_stores(request):
    qs = _shop_scoped(StoreLocation.objects.filter(is_active=True), request)
    return [
        {
            "id": s.id,
            "name": s.name,
            "line1": s.line1,
            "city": s.city,
            "postal_code": s.postal_code or "",
            "country_code": s.country_code or "",
            "phone": s.phone or "",
            "email": s.email or "",
            "latitude": str(s.latitude) if s.latitude is not None else None,
            "longitude": str(s.longitude) if s.longitude is not None else None,
            "opening_hours": s.opening_hours or {},
            "services": s.services or [],
            "description": s.description or "",
            "is_pickup_point": bool(s.is_pickup_point),
        }
        for s in qs
    ]


from . import blog_api  # noqa: E402,F401  (registers /cms/blog/* on this router)
