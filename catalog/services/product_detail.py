from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.utils import timezone
from ninja.errors import HttpError

from api.i18n import translation_lookup_languages
from catalog.content_blocks import get_content_blocks_for_product
from catalog.localization import (
    slug_alternates,
    localize_brand,
    localize_category,
    localize_feature,
    localize_feature_value,
    localize_option_type,
    localize_option_value,
    localize_product,
)
from catalog.models import InventoryItem, Warehouse, WarehouseTranslation
from catalog.services.safety import product_safety_payload
from catalog.shop_pricing import resolve_shop_variant_price
from catalog.services.image_out import image_out
from catalog.services.money import effective_offer_unit_net, money_out, price_offer, shop_money_out
from catalog.services.price_history import omnibus_compare, variant_price_rows
from pricing.currency import get_shop_currency_by_id, get_variant_shop_overrides
from pricing.services import get_vat_rate
from promotions.services import apply_promo_to_unit_net, load_active_promo_rules
from shipping.services import estimate_delivery_window


def _badges(product_id: int, language_code: str | None) -> list[dict]:
    from catalog.badges import badges_for_products

    return badges_for_products([product_id], language_code=language_code).get(product_id, [])


def _product_alternates(product) -> list[dict]:
    """hreflang tik į tų kalbų shop'us, kurių asortimente prekė yra (kitaip 404)."""
    from api.models import Shop
    from catalog.models import Product
    from catalog.shop_scope import apply_shop_product_scope

    shop_by_lang: dict[str, int] = {}
    for s in Shop.objects.filter(is_active=True).only("id", "default_language_code").order_by("id"):
        shop_by_lang.setdefault((s.default_language_code or "").lower(), s.id)
    out = []
    for a in slug_alternates(product, localize_product):
        sid = shop_by_lang.get(a["language_code"])
        if sid and not apply_shop_product_scope(qs=Product.objects.filter(pk=product.pk), shop_id=sid).exists():
            continue
        out.append(a)
    return out


def build_product_detail_payload(
    *,
    product,
    shop_id: int | None,
    country_code: str,
    channel: str,
    language_code: str | None,
):
    product_loc = localize_product(product, language_code=language_code)
    brand_loc = localize_brand(product.brand, language_code=language_code) if product.brand else None
    category_loc = localize_category(product.category, language_code=language_code) if product.category else None

    if not product.tax_class_id:
        raise HttpError(400, "Product has no tax_class assigned")

    try:
        vat_rate = get_vat_rate(country_code=country_code, tax_class=product.tax_class)
    except LookupError:
        raise HttpError(400, "VAT rate not configured for country/tax_class")

    images = list(product.images.all())
    images.sort(key=lambda i: (i.sort_order, i.id))

    all_videos = list(product.videos.all())
    videos = [
        v for v in all_videos
        if not v.language_code or v.language_code == (language_code or "")
    ]
    # Jei nėra video prašoma kalba — geriau parodyti bet kurią kalbą
    # (video vis tiek informatyvu), nei visai nieko.
    if not videos:
        videos = all_videos

    variants_qs = [
        v
        for v in product.variants.prefetch_related(
            "variant_images",
            "feature_values__feature__translations",
            "feature_values__feature_value__translations",
        ).prefetch_related("inventory_items__warehouse").all()
        if v.is_active
    ]
    variants_qs.sort(key=lambda v: (v.sku, v.id))

    variants = []
    delivery_window_out = None
    best_delivery_min = None
    promo_rules = load_active_promo_rules(channel=channel, shop_id=shop_id)
    price_rows = variant_price_rows([v.id for v in variants_qs], shop_id=shop_id, channel=channel)
    shop_currency = get_shop_currency_by_id(shop_id)
    shop_overrides = get_variant_shop_overrides(variant_ids=[v.id for v in variants_qs], shop_id=shop_id)
    store_code_list = tuple(getattr(settings, "STORE_WAREHOUSE_CODES", ("default", "local"))) or ("default",)
    store_codes = set(store_code_list)
    # Visi naudojami vietiniai sandėliai rodomi kiekviename variante (ir su 0).
    shown_local = list(
        Warehouse.objects.filter(kind="local", is_active=True, inventory_items__isnull=False)
        .exclude(code__in=store_codes)
        .distinct()
        .order_by("sort_order", "code")
    )
    local_wh_ids = {int(w.id) for w in shown_local}
    for v in variants_qs:
        for ii in v.inventory_items.all():
            w = ii.warehouse
            if getattr(w, "kind", "local") == "local" and w.code not in store_codes and w.is_active:
                local_wh_ids.add(int(w.id))
    wh_localized_names: dict[int, str] = {}
    if local_wh_ids:
        langs = translation_lookup_languages(language_code)
        if langs:
            order_idx = {lang: i for i, lang in enumerate(langs)}
            best_wh: dict[int, tuple[int, str]] = {}
            for tr in WarehouseTranslation.objects.filter(
                warehouse_id__in=local_wh_ids,
                language_code__in=langs,
            ).only("warehouse_id", "language_code", "name"):
                tname = (tr.name or "").strip()
                if not tname:
                    continue
                idx = order_idx.get((tr.language_code or "").lower(), 10_000)
                wid = int(tr.warehouse_id)
                prev = best_wh.get(wid)
                if prev is None or idx < prev[0]:
                    best_wh[wid] = (idx, tname)
            wh_localized_names = {wid: val[1] for wid, val in best_wh.items()}
    for v in variants_qs:
        inv_all = list(v.inventory_items.all())
        visibility = InventoryItem.OfferVisibility.OUTLET if channel == "outlet" else InventoryItem.OfferVisibility.NORMAL
        inv = [ii for ii in inv_all if ii.offer_visibility == visibility]
        stock = sum([ii.qty_available for ii in inv]) if inv else 0

        best_offer = None
        inv_available = [ii for ii in inv if ii.qty_available > 0]
        if inv_available:
            inv_available.sort(
                key=lambda ii: (
                    -int(ii.offer_priority or 0),
                    effective_offer_unit_net(list_unit_net=Decimal(v.price_eur), offer=ii),
                    int(ii.id),
                )
            )
            best_offer = inv_available[0]

        if best_offer and product is not None:
            dw = estimate_delivery_window(
                now=timezone.now(),
                country_code=country_code,
                channel=channel,
                warehouse_id=int(best_offer.warehouse_id) if best_offer.warehouse_id else None,
                product_id=int(product.id),
                brand_id=int(product.brand_id) if product.brand_id else None,
                category_id=int(product.category_id) if product.category_id else None,
                product_group_id=int(product.group_id) if getattr(product, "group_id", None) else None,
            )
            if dw is not None and (best_delivery_min is None or dw.min_date < best_delivery_min):
                best_delivery_min = dw.min_date
                delivery_window_out = {
                    "min_date": dw.min_date.isoformat(),
                    "max_date": dw.max_date.isoformat(),
                    "kind": dw.kind,
                    "rule_code": dw.rule_code,
                    "source": dw.source,
                }

        # Sandėlių išskirstymas pagal Warehouse.kind: qty + ETA per
        # „geriausią" (priority) available offer'ą tame sandėlyje.
        def _stock_line(kind: str, items: list | None = None) -> dict:
            if items is None:
                items = [
                    ii
                    for ii in inv
                    if getattr(ii.warehouse, "kind", "local") == kind
                ]
            qty = sum(int(ii.qty_available) for ii in items)
            kind_offer = None
            avail = [ii for ii in items if ii.qty_available > 0]
            if avail:
                avail.sort(
                    key=lambda ii: (-int(ii.offer_priority or 0), int(ii.id))
                )
                kind_offer = avail[0]
            dw_out = None
            if kind_offer is not None:
                dw = estimate_delivery_window(
                    now=timezone.now(),
                    country_code=country_code,
                    channel=channel,
                    warehouse_id=int(kind_offer.warehouse_id),
                    product_id=int(product.id),
                    brand_id=int(product.brand_id) if product.brand_id else None,
                    category_id=int(product.category_id) if product.category_id else None,
                    product_group_id=int(product.group_id) if getattr(product, "group_id", None) else None,
                )
                if dw is not None:
                    dw_out = {
                        "min_date": dw.min_date.isoformat(),
                        "max_date": dw.max_date.isoformat(),
                        "kind": dw.kind,
                        "rule_code": dw.rule_code,
                        "source": dw.source,
                    }
            return {"qty": qty, "delivery_window": dw_out}

        # Vietiniai sandėliai: parduotuvė (STORE_WAREHOUSE_CODES) + kiti
        # pagal pavadinimą (pvz. „Centrinis sandėlis").
        def _local_stock_lines() -> list[dict]:
            store: list = []
            named: dict[int, tuple] = {w.id: (w, []) for w in shown_local}
            for ii in inv:
                w = ii.warehouse
                if getattr(w, "kind", "local") != "local":
                    continue
                if w.code in store_codes:
                    store.append(ii)
                elif w.is_active:
                    named.setdefault(w.id, (w, []))[1].append(ii)
            lines = [{"code": store_code_list[0], "name": "", "is_store": True, **_stock_line("local", store)}]
            for w, items in sorted(named.values(), key=lambda r: (r[0].sort_order, r[0].code)):
                lines.append({
                    "code": w.code,
                    "name": wh_localized_names.get(int(w.id), w.name),
                    "is_store": False,
                    **_stock_line("local", items),
                })
            return lines

        price_res = resolve_shop_variant_price(
            variant=v,
            shop_id=shop_id,
            channel_type="retail",
            customer_group_id=None,
        )
        list_unit_net = Decimal(price_res.unit_net)
        pricing_offer = best_offer or price_offer(inv, list_unit_net=Decimal(v.price_eur))
        base_unit_net = (
            effective_offer_unit_net(list_unit_net=list_unit_net, offer=pricing_offer)
            if pricing_offer
            else list_unit_net
        )

        is_discounted_offer = bool(
            pricing_offer
            and (not bool(getattr(pricing_offer, "never_discount", False)))
            and (pricing_offer.offer_price_override_eur is not None or pricing_offer.offer_discount_percent is not None)
        )

        sale_unit_net, _rule = apply_promo_to_unit_net(
            base_unit_net=base_unit_net,
            channel=channel,
            category_id=product.category_id,
            brand_id=product.brand_id,
            product_id=product.id,
            variant_id=v.id,
            customer_group_id=None,
            allow_additional_promotions=bool(getattr(pricing_offer, "allow_additional_promotions", False)) if pricing_offer else False,
            is_discounted_offer=is_discounted_offer,
            rules=promo_rules,
            is_gift_card=bool(product.is_gift_card),
        )

        prior_net = (price_rows.get(v.id) or (None, None))[1]
        compare_net, disc_pct = omnibus_compare(
            list_net=list_unit_net, sale_net=sale_unit_net, prior_net=prior_net
        )
        options = list(v.option_values.select_related("option_type", "option_value").all())
        options.sort(key=lambda r: (r.option_type.sort_order, r.option_type.code))

        vfeature_rows = list(v.feature_values.all())
        vfeature_rows.sort(
            key=lambda r: (
                r.feature.sort_order,
                r.feature.code,
                r.feature_value.sort_order,
                r.feature_value.value,
                r.id,
            )
        )
        vfeatures_out = [
            {
                "feature_id": r.feature_id,
                "feature_code": r.feature.code,
                "feature_name": localize_feature(r.feature, language_code=language_code),
                "value_id": r.feature_value_id,
                "value": r.feature_value.value,
                "value_label": localize_feature_value(r.feature_value, language_code=language_code),
                "value_num": r.feature_value.value_num,
                "value_num_max": r.feature_value.value_num_max,
                "unit": r.feature_value.unit,
                "datatype": r.feature.datatype,
            }
            for r in vfeature_rows
        ]

        variants.append(
            {
                "id": v.id,
                "sku": v.sku,
                "barcode": v.barcode,
                "product_group_code": v.product_group_code or "",
                "name": v.name,
                "is_active": bool(v.is_active),
                "stock_available": int(stock),
                "price": shop_money_out(
                    currency=shop_currency,
                    unit_net_eur=sale_unit_net,
                    vat_rate=Decimal(vat_rate),
                    override_unit_net=shop_overrides.get(v.id),
                ),
                "compare_at_price": (
                    shop_money_out(
                        currency=shop_currency,
                        unit_net_eur=compare_net,
                        vat_rate=Decimal(vat_rate),
                    )
                    if compare_net is not None and v.id not in shop_overrides
                    else None
                ),
                "prior_price": (
                    shop_money_out(
                        currency=shop_currency,
                        unit_net_eur=prior_net,
                        vat_rate=Decimal(vat_rate),
                    )
                    if prior_net is not None and v.id not in shop_overrides
                    else None
                ),
                "offer_id": (int(best_offer.id) if best_offer else None),
                "offer_label": (best_offer.offer_label if best_offer else ""),
                "condition_grade": (best_offer.condition_grade if best_offer else ""),
                "offer_visibility": (best_offer.offer_visibility if best_offer else ""),
                "discount_percent": disc_pct,
                "sold_as_pack": bool(v.sold_as_pack),
                "pack_quantity": int(v.pack_quantity or 0),
                "trade_pack_qty": int(v.trade_pack_qty or 0),
                "pack_unit": v.pack_unit or "",
                "pack_barcode": v.pack_barcode or "",
                "pack_price": (
                    shop_money_out(
                        currency=shop_currency,
                        unit_net_eur=Decimal(v.pack_price_eur),
                        vat_rate=Decimal(vat_rate),
                    )
                    if v.pack_price_eur is not None
                    else None
                ),
                "stock_local": _stock_line("local"),
                "stock_remote": _stock_line("remote"),
                "stock_lines": _local_stock_lines(),
                "options": [
                    {
                        "option_type_code": r.option_type.code,
                        "option_type_name": localize_option_type(r.option_type, language_code=language_code),
                        "option_value_code": r.option_value.code,
                        "option_value_label": localize_option_value(r.option_value, language_code=language_code),
                        "option_value_sort": int(getattr(r.option_value, "sort_order", 0) or 0),
                    }
                    for r in options
                ],
                "features": vfeatures_out,
                "images": [
                    o
                    for img in sorted(
                        v.variant_images.all(),
                        key=lambda i: (i.sort_order, i.id),
                    )
                    for o in [image_out(img, context="detail")]
                    if o
                ],
            }
        )

    feature_rows = list(product.feature_values.select_related("feature", "feature_value").all())
    feature_rows.sort(
        key=lambda r: (
            r.feature.sort_order,
            r.feature.code,
            r.feature_value.sort_order,
            r.feature_value.value,
            r.id,
        )
    )
    features_out = [
        {
            "feature_id": r.feature_id,
            "feature_code": r.feature.code,
            "feature_name": localize_feature(r.feature, language_code=language_code),
            "value_id": r.feature_value_id,
            "value": r.feature_value.value,
            "value_label": localize_feature_value(r.feature_value, language_code=language_code),
            "value_num": r.feature_value.value_num,
            "value_num_max": r.feature_value.value_num_max,
            "unit": r.feature_value.unit,
            "datatype": r.feature.datatype,
        }
        for r in feature_rows
    ]

    content_blocks = get_content_blocks_for_product(
        product_id=int(product.id),
        placement="product_detail",
        channel=channel,
        brand_id=int(product.brand_id) if product.brand_id else None,
        category_id=int(product.category_id) if product.category_id else None,
        product_group_id=int(product.group_id) if getattr(product, "group_id", None) else None,
        language_code=language_code,
        now=timezone.now().date(),
    )

    return {
        "id": product.id,
        "sku": product.sku,
        "slug": product_loc["slug"],
        "name": product_loc["name"],
        "description": product_loc["description"],
        "is_active": bool(product.is_active),
        "is_gift_card": bool(getattr(product, "is_gift_card", False)),
        "product_group_code": product.product_group_code or "",
        "seo_title": product_loc["seo_title"],
        "seo_description": product_loc["seo_description"],
        "seo_keywords": product_loc["seo_keywords"],
        "brand": {"id": product.brand.id, "slug": brand_loc["slug"], "name": brand_loc["name"], "logo_url": (product.brand.logo_url_resolved or None), "logo_thumb_url": (product.brand.logo_thumb_url_resolved or None)} if product.brand and brand_loc else None,
        "category": {"id": product.category.id, "slug": category_loc["slug"], "name": category_loc["name"]} if product.category and category_loc else None,
        "images": [
            o
            for img in images
            for o in [image_out(img, context="detail")]
            if o
        ],
        "videos": [
            {
                "url": v.url,
                "video_type": v.video_type,
                "language_code": v.language_code or "",
                "sort_order": v.sort_order,
            }
            for v in videos
        ],
        "features": features_out,
        "badges": _badges(product.id, language_code),
        "delivery_window": delivery_window_out,
        "content_blocks": [
            {
                "key": b.key,
                "title": b.title,
                "placement": b.placement,
                "type": b.type,
                "payload": b.payload,
            }
            for b in content_blocks
        ],
        "alternates": _product_alternates(product),
        "safety": product_safety_payload(product, language_code),
        "variants": variants,
    }
