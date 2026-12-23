from __future__ import annotations

from catalog.services.category_images import category_image_out, category_images as _category_images

from django.db.models import Count
from ninja.errors import HttpError

from .shared import (
    _shop_or_404_when_strict,
    apply_shop_product_scope,
    get_request_language_code,
    localize_brand,
    localize_category,
    localize_feature,
    localize_feature_value,
    localize_option_type,
    localize_option_value,
    resolve_brand_by_slug,
    resolve_category_by_slug,
    router,
)
from ..localization import slug_alternates
from ..models import Brand, Category, Feature, OptionType, Product, ProductGroup
from ..api_schemas import (
    BrandOut,
    CategoryDetailOut,
    CategoryOut,
    FeatureOut,
    OptionTypeOut,
    ProductGroupOut,
)


@router.get("/categories", response=list[CategoryOut])
def categories(request):
    language_code = get_request_language_code(request)
    shop = _shop_or_404_when_strict(request)

    # Kategorijų medis keičiasi retai, o skaitomas kiekviename layout
    # load'e — TTL cache pagal (shop, kalba).
    from django.conf import settings as dj_settings
    from django.core.cache import cache

    ver = cache.get("catalog:categories:ver")
    if ver is None:
        cache.set("catalog:categories:ver", 1)
        ver = 1
    cache_key = (
        f"catalog:categories:v{ver}:{shop.id if shop else 'x'}:{language_code}"
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    scoped_ids = apply_shop_product_scope(
        qs=Product.objects.filter(is_active=True),
        shop_id=(int(shop.id) if shop else None),
    )
    used_category_ids = set(
        scoped_ids.values_list("category_id", flat=True).distinct()
    )
    if used_category_ids:
        # Tėvai be tiesiogiai priskirtų prekių vis tiek turi likti
        # sąraše — kitaip jų vaikai FE'e tampa "dangling" root'ais
        # ir mega-meniu taksonomija sugenda.
        used_category_ids |= set(
            Category.objects.filter(id__in=used_category_ids)
            .get_ancestors()
            .values_list("id", flat=True)
        )
    # Fallback nuotraukos iš kategorijos prekių: iki 4 per kategoriją
    # (tėvams — iš palikuonių). Viena užklausa + medžio apėjimas.
    img_urls: dict[int, list[str]] = {}
    if used_category_ids:
        from django.core.files.storage import default_storage

        from ..models import ProductImage

        children_of: dict[int | None, list[int]] = {}
        for cid, pid in Category.objects.filter(is_active=True).values_list(
            "id", "parent_id"
        ):
            children_of.setdefault(pid, []).append(cid)

        seen_products: set[int] = set()
        for pid, cat_id, lwebp, webp, img, ext in (
            ProductImage.objects.filter(product_id__in=scoped_ids)
            .order_by("product__category_id", "product_id", "sort_order")
            .values_list(
                "product_id",
                "product__category_id",
                "listing_webp",
                "image_webp",
                "image",
                "image_url",
            )
        ):
            if (
                pid in seen_products
                or not cat_id
                or cat_id not in used_category_ids
            ):
                continue
            name = lwebp or webp or img
            url = default_storage.url(name) if name else (ext or "")
            if not url:
                continue
            seen_products.add(pid)
            bucket = img_urls.setdefault(int(cat_id), [])
            if len(bucket) < 4:
                bucket.append(url)

        def _gather(cid: int) -> list[str]:
            own = img_urls.get(cid)
            if own:
                return own
            merged: list[str] = []
            for kid in children_of.get(cid, []):
                merged.extend(_gather(kid))
                if len(merged) >= 4:
                    break
            if merged:
                img_urls[cid] = merged[:4]
            return img_urls.get(cid, [])

        for cid in children_of:
            if cid is not None:
                _gather(cid)

        # Prekių kiekis per kategoriją, agreguota per medį (su palikuonimis).
        prod_counts: dict[int, int] = {}
        for cid, n in (
            scoped_ids.values_list("category_id")
            .annotate(n=Count("id"))
            .values_list("category_id", "n")
        ):
            if cid:
                prod_counts[int(cid)] = n

        count_cache: dict[int, int] = {}

        def _count(cid: int) -> int:
            if cid in count_cache:
                return count_cache[cid]
            total = prod_counts.get(cid, 0)
            for kid in children_of.get(cid, []):
                total += _count(kid)
            count_cache[cid] = total
            return total

        for cid in children_of:
            if cid is not None:
                _count(cid)
    else:
        count_cache = {}

    # Medžio tvarka (tree_id, lft) — admin'e vilkimas DraggableMPTTAdmin
    # valdo mega-meniu rikiavimą; order_insertion_by=["name"] tik numatyta
    # naujų kategorijų padėtis kol jas perrikiuoja.
    qs = (
        Category.objects.filter(is_active=True)
        .prefetch_related("translations")
        .order_by("tree_id", "lft")
    )
    out = []
    for c in qs:
        if used_category_ids and c.id not in used_category_ids:
            continue
        loc = localize_category(c, language_code=language_code)
        out.append(
            {
                "id": c.id,
                "slug": loc["slug"],
                "name": loc["name"],
                "parent_id": c.parent_id,
                "list_template": c.list_template,
                "description": loc["description"],
                **_category_images(c),
                "menu_icon_url": (c.menu_icon_url_resolved or None),
                "image_urls": img_urls.get(c.id, []),
                "product_count": count_cache.get(c.id, 0),
                "seo_title": loc["seo_title"],
                "seo_description": loc["seo_description"],
                "seo_keywords": loc["seo_keywords"],
            }
        )
    cache.set(
        cache_key, out,
        int(getattr(dj_settings, "CATEGORIES_CACHE_SECONDS", 600)),
    )
    return out


@router.get("/categories/{slug}", response=CategoryDetailOut)
def category_detail(request, slug: str, language_code: str | None = None):
    if language_code is None:
        language_code = get_request_language_code(request)
    c = resolve_category_by_slug(slug=slug, language_code=language_code, is_active=True)
    if c:
        c = Category.objects.filter(id=c.id).select_related("parent").prefetch_related("translations").first()
    if not c:
        raise HttpError(404, "Category not found")
    loc = localize_category(c, language_code=language_code)
    return {
        "id": c.id,
        "slug": loc["slug"],
        "name": loc["name"],
        "parent_id": c.parent_id,
        "list_template": c.list_template,
        "description": loc["description"],
        **_category_images(c),
        "menu_icon_url": (c.menu_icon_url_resolved or None),
        "seo_title": loc["seo_title"],
        "seo_description": loc["seo_description"],
        "seo_keywords": loc["seo_keywords"],
        "alternates": slug_alternates(c, localize_category),
    }


@router.get("/brands", response=list[BrandOut])
def brands(request):
    language_code = get_request_language_code(request)
    shop = _shop_or_404_when_strict(request)
    products_qs = apply_shop_product_scope(
        qs=Product.objects.filter(is_active=True),
        shop_id=(int(shop.id) if shop else None),
    )
    qs = Brand.objects.filter(
        is_active=True, products__in=products_qs).prefetch_related("translations").distinct().order_by("name")
    out = []
    for b in qs:
        loc = localize_brand(b, language_code=language_code)
        out.append(
            {
                "id": b.id,
                "slug": loc["slug"],
                "name": loc["name"],
                "description": loc["description"],
                "logo_url": (b.logo_url_resolved or None),
                "logo_thumb_url": (b.logo_thumb_url_resolved or None),
                "logo_alt": b.logo_alt or "",
                "seo_title": loc["seo_title"],
                "seo_description": loc["seo_description"],
                "seo_keywords": loc["seo_keywords"],
            }
        )
    return out


@router.get("/brands/{slug}", response=BrandOut)
def brand_detail(request, slug: str, language_code: str | None = None):
    if language_code is None:
        language_code = get_request_language_code(request)
    b = resolve_brand_by_slug(slug=slug, language_code=language_code, is_active=True)
    if b:
        b = Brand.objects.filter(id=b.id).prefetch_related("translations").first()
    if not b:
        raise HttpError(404, "Brand not found")
    loc = localize_brand(b, language_code=language_code)

    # „Shelf": kategorijos, kuriose brand'as turi aktyviu prekiu
    # (pagal shop scope — kaip /brands sarase).
    shop = _shop_or_404_when_strict(request)
    products_qs = apply_shop_product_scope(
        qs=Product.objects.filter(is_active=True, brand_id=b.id),
        shop_id=(int(shop.id) if shop else None),
    )
    cat_counts = (
        products_qs.exclude(category__isnull=True)
        .values("category_id")
        .annotate(n=Count("id"))
    )
    count_by_cat = {r["category_id"]: r["n"] for r in cat_counts}
    cats = (
        Category.objects.filter(id__in=count_by_cat, is_active=True)
        .prefetch_related("translations")
        .order_by("name")
    )
    categories_out = [
        {
            "slug": localize_category(c, language_code=language_code)["slug"],
            "name": localize_category(c, language_code=language_code)["name"],
            "product_count": count_by_cat[c.id],
        }
        for c in cats
    ]

    return {
        "id": b.id,
        "slug": loc["slug"],
        "name": loc["name"],
        "description": loc["description"],
        "logo_url": (b.logo_url_resolved or None),
        "logo_thumb_url": (b.logo_thumb_url_resolved or None),
        "logo_alt": b.logo_alt or "",
        "seo_title": loc["seo_title"],
        "seo_description": loc["seo_description"],
        "seo_keywords": loc["seo_keywords"],
        "alternates": slug_alternates(b, localize_brand),
        "categories": categories_out,
    }


def _group_out(g: ProductGroup, language_code: str | None) -> dict:
    from catalog.localization import localize_product_group

    hero = category_image_out(g, "hero")
    return {
        "id": g.id,
        "code": g.code,
        **localize_product_group(g, language_code=language_code),
        "hero_image_url": hero["url"] if hero else None,
        "hero_image_alt": g.hero_image_alt or "",
        "hero_image": hero,
    }


@router.get("/product-groups", response=list[ProductGroupOut])
def product_groups(request):
    lang = get_request_language_code(request)
    qs = ProductGroup.objects.filter(is_active=True).prefetch_related("translations").order_by("name")
    return [_group_out(g, lang) for g in qs]


@router.get("/product-groups/{code}", response=ProductGroupOut)
def product_group_detail(request, code: str):
    lang = get_request_language_code(request)
    base = ProductGroup.objects.filter(is_active=True).prefetch_related("translations")
    g = None
    if lang:
        g = base.filter(translations__language_code__iexact=lang, translations__slug=code).first()
    if not g:
        g = base.filter(code=code).first()
    if not g:
        g = base.filter(translations__slug=code).first()
    if not g:
        raise HttpError(404, "Product group not found")
    out = _group_out(g, lang)
    canonical_slug = out["slug"] or g.code
    out["redirect_to_slug"] = canonical_slug if code != canonical_slug else None
    return out


@router.get("/features", response=list[FeatureOut])
def features(request):
    language_code = get_request_language_code(request)
    qs = (
        Feature.objects.filter(is_active=True, is_filterable=True)
        .prefetch_related("translations", "values", "values__translations")
        .order_by("sort_order", "code")
    )
    out: list[FeatureOut] = []
    for f in qs:
        vals = [v for v in f.values.all() if v.is_active]
        vals.sort(key=lambda v: (v.sort_order, v.value, v.id))
        out.append(
            {
                "id": f.id,
                "code": f.code,
                "name": localize_feature(f, language_code=language_code),
                "values": [
                    {
                        "id": v.id,
                        "value": v.value,
                        "label": localize_feature_value(v, language_code=language_code),
                    }
                    for v in vals
                ],
            }
        )
    return out


@router.get("/option-types", response=list[OptionTypeOut])
def option_types(request):
    language_code = get_request_language_code(request)
    qs = (
        OptionType.objects.filter(is_active=True)
        .prefetch_related("translations", "values", "values__translations")
        .order_by("sort_order", "code")
    )
    out: list[OptionTypeOut] = []
    for t in qs:
        vals = [v for v in t.values.all() if v.is_active]
        vals.sort(key=lambda v: (v.sort_order, v.label, v.id))
        out.append(
            {
                "id": t.id,
                "code": t.code,
                "name": localize_option_type(t, language_code=language_code),
                "display_type": t.display_type,
                "swatch_type": t.swatch_type,
                "values": [
                    {
                        "id": v.id,
                        "code": v.code,
                        "label": localize_option_value(v, language_code=language_code),
                        "value_num": v.value_num,
                        "value_num_max": v.value_num_max,
                        "unit": v.unit,
                    }
                    for v in vals
                ],
            }
        )
    return out
