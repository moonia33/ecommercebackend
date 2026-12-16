from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.db.models import (
    Case, DecimalField, ExpressionWrapper, F, IntegerField, OuterRef, Q, Subquery, Sum, Value, When,
)
from django.utils import timezone
from django.db.models.functions import Coalesce, Least
from ninja.errors import HttpError

from catalog.localization import localize_brand, localize_category, localize_product
from catalog.api_schemas import ProductListOut
from catalog.models import Product, ProductFeatureValue, ProductVideo, Variant
from catalog.services.image_out import image_out
from catalog.services.money import listing_price_nets, money_out, shop_money_out
from catalog.services.price_history import omnibus_compare, product_prior_nets
from pricing.currency import get_shop_currency_by_id
from pricing.services import get_vat_rate
from promotions.services import _MISSING, apply_promo_to_unit_net, load_active_promo_rules


def _rules_need_feature_ctx(rules: list) -> bool:
    """Ar aktyviose promo taisyklėse yra feature_value sąlygų —
    tik tada verta bulk-fetch'inti ProductFeatureValue."""
    for r in rules or []:
        for g in list(getattr(r, "condition_groups", []).all()):
            for c in list(g.conditions.all()):
                if str(c.kind) == "feature_value":
                    return True
    return False


def _sold_out_offer_price(visibility: str):
    """Pigiausia pasiūlymo kaina be likučio filtro – išparduotų prekių rikiavimui pagal kainą."""
    from catalog.models import InventoryItem

    net = Case(
        When(never_discount=True, then=F("variant__price_eur")),
        When(offer_price_override_eur__isnull=False, then=F("offer_price_override_eur")),
        When(
            offer_discount_percent__isnull=False,
            then=ExpressionWrapper(
                F("variant__price_eur") * (Value(100) - F("offer_discount_percent")) / Value(100),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            ),
        ),
        default=F("variant__price_eur"),
        output_field=DecimalField(max_digits=12, decimal_places=2),
    )
    offer_net = Subquery(
        InventoryItem.objects.filter(
            variant__product_id=OuterRef("pk"), variant__is_active=True, offer_visibility=visibility
        )
        .annotate(_net=net)
        .order_by("_net")
        .values("_net")[:1]
    )
    # Variantas be kanalo pasiūlymo – kaip sąraše, jo list kaina (Postgres LEAST praleidžia NULL).
    no_offer_net = Subquery(
        Variant.objects.filter(product_id=OuterRef("pk"), is_active=True, price_eur__isnull=False)
        .exclude(inventory_items__offer_visibility=visibility)
        .order_by("price_eur")
        .values("price_eur")[:1]
    )
    return Least(offer_net, no_offer_net)


def apply_products_sorting(*, qs, sort: str | None, visibility: str = "NORMAL"):
    sort_v = (sort or "").strip().lower()
    if sort_v in {"price", "-price"}:
        qs = qs.annotate(
            _sort_price=Coalesce("_min_offer_price", _sold_out_offer_price(visibility), "_min_variant_price")
        )
        return (
            qs.order_by("-_has_stock", "_sort_price", "name", "id")
            if sort_v == "price"
            else qs.order_by("-_has_stock", "-_sort_price", "name", "id")
        )

    if sort_v in {"created", "created_at", "-created", "-created_at"}:
        if sort_v.startswith("-"):
            return qs.order_by("-_has_stock", "-created_at", "-id")
        return qs.order_by("-_has_stock", "created_at", "id")

    if sort_v in {"discounted", "-discounted"}:
        qs = qs.annotate(
            _is_discounted=Case(
                When(_min_offer_price__isnull=False, _min_offer_price__lt=F("_min_variant_price"), then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        return (
            qs.order_by("-_has_stock", "-_is_discounted", "name", "id")
            if sort_v == "discounted"
            else qs.order_by("-_has_stock", "_is_discounted", "name", "id")
        )

    if sort_v in {"best_selling", "-best_selling"}:
        from checkout.models import Order

        qs = qs.annotate(
            _sold_qty=Coalesce(
                Sum(
                    "variants__order_lines__qty",
                    filter=Q(variants__order_lines__order__payment_status__in=Order.PAID_PAYMENT_STATUSES),
                    output_field=IntegerField(),
                ),
                Value(0),
            )
        )
        return (
            qs.order_by("-_has_stock", "-_sold_qty", "name", "id")
            if sort_v == "best_selling"
            else qs.order_by("-_has_stock", "_sold_qty", "name", "id")
        )

    return qs.order_by("-_has_stock", "name", "id")


def serialize_products_listing(
    *,
    qs,
    country_code: str,
    channel: str,
    shop_id: int | None = None,
    language_code: str | None = None,
) -> list[ProductListOut]:
    products = list(qs)
    video_product_ids = (
        set(
            ProductVideo.objects.filter(product_id__in=[p.id for p in products]).values_list(
                "product_id", flat=True
            )
        )
        if products
        else set()
    )

    new_cutoff = timezone.now() - timedelta(days=30)
    from catalog.badges import badges_for_products

    badges_by_pid = badges_for_products(
        [p.id for p in products], language_code=language_code
    )

    def labels_for(product: Product) -> list[str]:
        labels: list[str] = []
        if product.created_at and product.created_at >= new_cutoff:
            labels.append("new")
        return labels

    vat_cache: dict[int, Decimal] = {}

    def vat_rate_for(product: Product) -> Decimal:
        if not product.tax_class_id:
            raise HttpError(400, "Product has no tax_class assigned")
        key = int(product.tax_class_id)
        if key in vat_cache:
            return vat_cache[key]
        try:
            rate = get_vat_rate(country_code=country_code, tax_class=product.tax_class)
        except LookupError:
            raise HttpError(400, "VAT rate not configured for country/tax_class")
        vat_cache[key] = Decimal(rate)
        return vat_cache[key]

    promo_rules: list = []
    promo_ctx: dict = {"cat_tree": {}}
    if products:
        promo_rules = load_active_promo_rules(channel=channel, shop_id=shop_id)
        # Bulk prefetch promo ctx visam batch'ui — vietoj per-product N+1.
        if _rules_need_feature_ctx(promo_rules):
            fv_map: dict[int, set[int]] = {}
            for pid, fvid in ProductFeatureValue.objects.filter(
                product_id__in=[p.id for p in products]
            ).values_list("product_id", "feature_value_id"):
                fv_map.setdefault(int(pid), set()).add(int(fvid))
            promo_ctx["feature_value_ids"] = fv_map

    priors = product_prior_nets([p.id for p in products], shop_id=shop_id, channel=channel)
    price_nets = listing_price_nets(products, channel=channel)
    shop_currency = get_shop_currency_by_id(shop_id)

    override_by_product: dict[int, tuple[Decimal, Decimal, int]] = {}
    active_variant_counts: dict[int, int] = {}
    if shop_id and products:
        from django.db.models import Count
        from catalog.models import VariantShopPrice

        pids = [p.id for p in products]
        for pid, net_amt in VariantShopPrice.objects.filter(
            shop_id=int(shop_id),
            is_active=True,
            variant__product_id__in=pids,
            variant__is_active=True,
        ).values_list("variant__product_id", "net_amount"):
            d = Decimal(net_amt)
            cur = override_by_product.get(int(pid))
            if cur is None:
                override_by_product[int(pid)] = (d, d, 1)
            else:
                override_by_product[int(pid)] = (min(cur[0], d), max(cur[1], d), cur[2] + 1)

        if override_by_product:
            for row in (
                Variant.objects.filter(product_id__in=list(override_by_product.keys()), is_active=True)
                .values("product_id")
                .annotate(c=Count("id"))
            ):
                active_variant_counts[int(row["product_id"])] = int(row["c"])

    out: list[ProductListOut] = []
    for p in products:
        product_loc = localize_product(p, language_code=language_code)
        brand_loc = localize_brand(p.brand, language_code=language_code) if p.brand else None
        category_loc = localize_category(p.category, language_code=language_code) if p.category else None

        list_net = Decimal(p._min_variant_price if getattr(p, "_min_variant_price", None) is not None else 0)
        base_net, to_net = price_nets.get(int(p.id), (list_net, list_net))
        rate = vat_rate_for(p)

        is_discounted_offer = bool(base_net and list_net and base_net < list_net)
        allow_additional_promotions = not is_discounted_offer

        sale_net, _rule = apply_promo_to_unit_net(
            base_unit_net=base_net,
            channel=channel,
            category_id=p.category_id,
            brand_id=p.brand_id,
            product_id=p.id,
            variant_id=None,
            customer_group_id=None,
            allow_additional_promotions=allow_additional_promotions,
            is_discounted_offer=is_discounted_offer,
            rules=promo_rules,
            product_group_id=p.group_id,
            feature_value_ids=(promo_ctx["feature_value_ids"].get(p.id) or set())
            if "feature_value_ids" in promo_ctx
            else _MISSING,
            cat_tree=promo_ctx["cat_tree"],
            is_gift_card=bool(p.is_gift_card),
        )

        ov_info = override_by_product.get(int(p.id))
        prior_net = priors.get(p.id)
        if ov_info is not None:
            ov_min, ov_max, ov_cnt = ov_info
            total_active_variants = active_variant_counts.get(int(p.id), 1)
            if ov_cnt >= total_active_variants:
                final_price = money_out(currency=shop_currency, unit_net=ov_min, vat_rate=rate)
                price_to = (
                    money_out(currency=shop_currency, unit_net=ov_max, vat_rate=rate)
                    if ov_max > ov_min
                    else None
                )
                compare_at_price = None
                disc_pct = None
                prior_price_out = None
            else:
                auto_min_m = shop_money_out(currency=shop_currency, unit_net_eur=Decimal(sale_net), vat_rate=rate)
                auto_max_m = shop_money_out(currency=shop_currency, unit_net_eur=Decimal(to_net), vat_rate=rate)
                auto_min_net = Decimal(auto_min_m["net"])
                auto_max_net = Decimal(auto_max_m["net"])
                final_min_net = min(auto_min_net, ov_min)
                final_max_net = max(auto_max_net, ov_max)
                final_price = money_out(currency=shop_currency, unit_net=final_min_net, vat_rate=rate)
                price_to = (
                    money_out(currency=shop_currency, unit_net=final_max_net, vat_rate=rate)
                    if final_max_net > final_min_net
                    else None
                )
                if ov_min < auto_min_net:
                    compare_at_price = None
                    disc_pct = None
                    prior_price_out = None
                else:
                    compare_net, disc_pct = omnibus_compare(
                        list_net=list_net, sale_net=sale_net, prior_net=prior_net
                    )
                    compare_at_price = (
                        shop_money_out(currency=shop_currency, unit_net_eur=compare_net, vat_rate=rate)
                        if compare_net is not None
                        else None
                    )
                    prior_price_out = (
                        shop_money_out(currency=shop_currency, unit_net_eur=prior_net, vat_rate=rate)
                        if prior_net is not None
                        else None
                    )
        else:
            final_price = shop_money_out(currency=shop_currency, unit_net_eur=Decimal(sale_net), vat_rate=rate)
            compare_net, disc_pct = omnibus_compare(list_net=list_net, sale_net=sale_net, prior_net=prior_net)
            compare_at_price = (
                shop_money_out(currency=shop_currency, unit_net_eur=compare_net, vat_rate=rate)
                if compare_net is not None
                else None
            )
            price_to = (
                shop_money_out(currency=shop_currency, unit_net_eur=to_net, vat_rate=rate)
                if to_net > base_net
                else None
            )
            prior_price_out = (
                shop_money_out(currency=shop_currency, unit_net_eur=prior_net, vat_rate=rate)
                if prior_net is not None
                else None
            )

        imgs = list(p.images.all())
        imgs.sort(key=lambda i: (i.sort_order, i.id))
        images_out = []
        for img in imgs:
            o = image_out(img, context="listing")
            if not o:
                continue
            images_out.append(o)
            if len(images_out) >= 2:
                break

        out.append(
            {
                "id": p.id,
                "sku": p.sku,
                "slug": product_loc["slug"],
                "name": product_loc["name"],
                "is_active": bool(p.is_active),
                "is_part": bool(p.is_part),
                "product_group_code": p.product_group_code or "",
                "brand": {"id": p.brand.id, "slug": brand_loc["slug"], "name": brand_loc["name"]} if p.brand and brand_loc else None,
                "category": {"id": p.category.id, "slug": category_loc["slug"], "name": category_loc["name"]} if p.category and category_loc else None,
                "images": images_out,
                "price": final_price,
                "price_to": price_to,
                "compare_at_price": compare_at_price,
                "prior_price": prior_price_out,
                "discount_percent": disc_pct,
                "has_video": p.id in video_product_ids,
                "labels": labels_for(p),
                "badges": badges_by_pid.get(p.id, []),
            }
        )
    return out
