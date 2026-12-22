from __future__ import annotations

from django.db.models import Q, QuerySet
from ninja.errors import HttpError

from catalog.localization import resolve_brand_by_slug, resolve_category_by_slug
from catalog.models import (
    Category, FeatureValue, OptionValue, Product, ProductFeatureValue, ProductGroup,
    VariantFeatureValue, VariantOptionValue,
)
from .catalog_core import descendant_category_ids, parse_pairs, parse_range_pairs
from .value_groups import value_numeric_range

# Each pair is an `id IN (subquery)` semi-join: chaining joins per pair
# multiplies rows (product × variants × values per pair) and with several
# pairs one query ran for 30 min.
MAX_FILTER_PAIRS = 12


def _attribute_product_ids(*, code: str, value: str, features: bool = True) -> Q:
    """Products having `code:value` (value or group code) as a product
    feature, a variant feature or a variant option."""
    q = Q(id__in=VariantOptionValue.objects.filter(
        Q(option_value__code=value) | Q(option_value__groups__code=value),
        option_type__code=code,
    ).values("variant__product_id"))
    if features:
        q |= Q(id__in=ProductFeatureValue.objects.filter(
            Q(feature_value__value=value) | Q(feature_value__groups__code=value),
            feature__code=code,
        ).values("product_id"))
        q |= Q(id__in=VariantFeatureValue.objects.filter(
            Q(feature_value__value=value) | Q(feature_value__groups__code=value),
            feature__code=code,
        ).values("variant__product_id"))
    return q


def _range_value_ids(
    *, code: str, lo, hi
) -> tuple[list[int], list[int]]:
    """FeatureValue/OptionValue ids under `code` whose numeric range
    overlaps [lo, hi] (open bounds allowed — None = unbounded).

    Numeric bounds come from value_num/value_num_max when imported, else
    a clean numeric parse of the raw value/label.
    """
    def overlaps(rng) -> bool:
        if rng is None:
            return False
        v_lo, v_hi = rng
        if hi is not None and v_lo > hi:
            return False
        if lo is not None and v_hi < lo:
            return False
        return True

    fv_ids = [
        v.id
        for v in FeatureValue.objects.filter(
            feature__code=code, is_active=True, feature__is_active=True
        )
        if overlaps(value_numeric_range(v, v.value))
    ]
    ov_ids = [
        v.id
        for v in OptionValue.objects.filter(
            option_type__code=code, is_active=True, option_type__is_active=True
        )
        if overlaps(value_numeric_range(v, v.label, v.code))
    ]
    return fv_ids, ov_ids


def apply_catalog_filters(
    *,
    qs: QuerySet[Product],
    q: str | None = None,
    category_slug: str | None = None,
    brand_slug: str | None = None,
    language_code: str | None = None,
    group_code: str | None = None,
    feature: str | None = None,
    option: str | None = None,
    range_filter: str | None = None,
) -> tuple[QuerySet[Product], Category | None]:
    selected_category: Category | None = None

    if q:
        qv = q.strip()
        if qv:
            qs = qs.filter(Q(name__icontains=qv) | Q(slug__icontains=qv) | Q(sku__icontains=qv))

    if category_slug:
        selected_category = resolve_category_by_slug(
            slug=category_slug,
            language_code=language_code,
            is_active=True,
        )
        if not selected_category:
            raise HttpError(404, "Category not found")
        ids = descendant_category_ids(root_id=int(selected_category.id))
        qs = qs.filter(category_id__in=ids)

    if brand_slug:
        brand = resolve_brand_by_slug(
            slug=brand_slug,
            language_code=language_code,
            is_active=True,
        )
        if not brand:
            raise HttpError(404, "Brand not found")
        qs = qs.filter(brand_id=brand.id)

    if group_code:
        group = ProductGroup.objects.filter(code=group_code, is_active=True).first()
        if not group:
            raise HttpError(404, "Product group not found")
        qs = qs.filter(group_id=group.id)

    feature_pairs = parse_pairs(feature)
    option_pairs = parse_pairs(option)
    range_pairs = parse_range_pairs(range_filter)
    if len(feature_pairs) + len(option_pairs) + len(range_pairs) > MAX_FILTER_PAIRS:
        raise HttpError(400, f"Too many filters (max {MAX_FILTER_PAIRS})")

    # Facetai merge'inami pagal code: ta pati reikšmė gali gyventi
    # kaip option value su tuo pačiu tipu-kodu.
    for f_code, f_val in feature_pairs:
        qs = qs.filter(_attribute_product_ids(code=f_code, value=f_val))

    for o_type, o_val in option_pairs:
        qs = qs.filter(_attribute_product_ids(code=o_type, value=o_val, features=False))

    # `range=<code>:<min>-<max>` — overlap semantics: a product matches when
    # any of its feature/option numeric ranges under `code` intersects the
    # requested window (a '10-40 g' rod matches 'weight:20-50').
    for r_code, r_lo, r_hi in range_pairs:
        fv_ids, ov_ids = _range_value_ids(code=r_code, lo=r_lo, hi=r_hi)
        if not fv_ids and not ov_ids:
            qs = qs.none()
            continue
        qs = qs.filter(
            Q(id__in=ProductFeatureValue.objects.filter(
                feature_value_id__in=fv_ids).values("product_id"))
            | Q(id__in=VariantFeatureValue.objects.filter(
                feature_value_id__in=fv_ids).values("variant__product_id"))
            | Q(id__in=VariantOptionValue.objects.filter(
                option_value_id__in=ov_ids).values("variant__product_id"))
        )

    return qs, selected_category
