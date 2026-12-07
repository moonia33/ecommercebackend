from __future__ import annotations

import logging

from .shared import *

logger = logging.getLogger(__name__)


class OpsWarehouseOut(Schema):
    id: int
    code: str
    name: str = ""
    kind: str = ""
    country_code: str = ""
    # Nustatyta reikšmė ("" = pagal kind) ir faktiškai taikoma.
    fulfillment_route: str = ""
    effective_fulfillment_route: str = ""
    supplier_search_url: str = ""


class OpsWarehouseUpdateIn(Schema):
    fulfillment_route: str | None = None
    supplier_search_url: str | None = None


def _serialize_warehouse(w) -> OpsWarehouseOut:
    return OpsWarehouseOut(
        id=int(w.id), code=w.code or "", name=w.name or "",
        kind=w.kind or "", country_code=w.country_code or "",
        fulfillment_route=w.fulfillment_route or "",
        effective_fulfillment_route=w.effective_fulfillment_route,
        supplier_search_url=w.supplier_search_url or "",
    )


@router.get("/warehouses", response=list[OpsWarehouseOut], auth=_auth)
def ops_list_warehouses(request):
    _ensure_shop_context_if_strict(request)
    _require_ops_user(request)
    return [
        _serialize_warehouse(w)
        for w in Warehouse.objects.filter(is_active=True)
        .order_by("sort_order", "code", "id")
    ]


@router.patch("/warehouses/{warehouse_id}", response=OpsWarehouseOut, auth=_auth)
def ops_update_warehouse(request, warehouse_id: int, payload: OpsWarehouseUpdateIn):
    """Sandėlio vykdymo nustatymai: kaip siunčiama ir tiekėjo paieškos URL."""
    _ensure_shop_context_if_strict(request)
    user = _require_ops_user(request)
    w = Warehouse.objects.filter(id=warehouse_id).first()
    if w is None:
        raise HttpError(404, "Warehouse not found")
    fields: list[str] = []
    if payload.fulfillment_route is not None:
        route = payload.fulfillment_route.strip()
        if route and route not in Warehouse.FulfillmentRoute.values:
            raise HttpError(400, f"Invalid fulfillment_route '{route}'")
        w.fulfillment_route = route
        fields.append("fulfillment_route")
    if payload.supplier_search_url is not None:
        url = payload.supplier_search_url.strip()
        if url and not url.lower().startswith(("https://", "http://")):
            raise HttpError(400, "supplier_search_url must start with http(s)://")
        if url and "{code}" not in url:
            raise HttpError(400, "supplier_search_url must contain {code}")
        w.supplier_search_url = url[:500]
        fields.append("supplier_search_url")
    if not fields:
        raise HttpError(400, "No fields to update")
    w.save(update_fields=fields)
    logger.info(
        "ops warehouse %s updated by %s: %s", w.code, getattr(user, "id", None), fields)
    return _serialize_warehouse(w)


@router.get("/inventory/alerts", response=OpsInventoryListOut, auth=_auth)
def ops_inventory_alerts(
    request,
    threshold: int = 0,
    page: int = 1,
    page_size: int = 50,
):
    _ensure_shop_context_if_strict(request)
    _require_ops_user(request)
    threshold = int(threshold or 0)
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 50), 100))
    offset = (page - 1) * page_size

    qs = InventoryItem.objects.select_related(
        "variant__product", "warehouse",
    ).prefetch_related("variant__product__images").filter(
        qty_on_hand__lte=threshold
    )
    total_count = qs.count()
    rows = list(qs.order_by("qty_on_hand", "id")[offset : offset + page_size])

    out = [
        OpsInventoryItemOut(
            id=int(i.id),
            sku=str(getattr(i.variant, "sku", "") or ""),
            product_id=(getattr(i.variant, "product_id", None)),
            product_name=str(getattr(getattr(i.variant, "product", None), "name", "") or ""),
            thumbnail_url=_product_thumbnail_url(getattr(i.variant, "product", None)),
            warehouse_code=str(getattr(i.warehouse, "code", "") or ""),
            warehouse_kind=str(getattr(i.warehouse, "kind", "") or ""),
            qty_on_hand=int(i.qty_on_hand),
            qty_reserved=int(i.qty_reserved),
            qty_available=int(i.qty_available),
            offer_visibility=(i.offer_visibility or ""),
        )
        for i in rows
    ]
    return OpsInventoryListOut(page=page, page_size=page_size, total_count=total_count, results=out)


@router.get("/inventory/items", response=OpsInventoryListOut, auth=_auth)
def ops_inventory_items(
    request,
    sku: str = "",
    product_q: str = "",
    warehouse_code: str = "",
    page: int = 1,
    page_size: int = 50,
):
    _ensure_shop_context_if_strict(request)
    _require_ops_user(request)
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 50), 100))
    offset = (page - 1) * page_size

    qs = InventoryItem.objects.select_related(
        "variant__product", "warehouse",
    ).prefetch_related("variant__product__images")
    if sku:
        qs = qs.filter(variant__sku__icontains=sku)
    if product_q:
        qs = qs.filter(
            Q(variant__product__name__icontains=product_q)
            | Q(variant__product__slug__icontains=product_q)
        )
    if warehouse_code:
        qs = qs.filter(warehouse__code__iexact=warehouse_code)

    total_count = qs.count()
    rows = list(qs.order_by("id")[offset : offset + page_size])
    out = [
        OpsInventoryItemOut(
            id=int(i.id),
            sku=str(getattr(i.variant, "sku", "") or ""),
            product_id=(getattr(i.variant, "product_id", None)),
            product_name=str(getattr(getattr(i.variant, "product", None), "name", "") or ""),
            thumbnail_url=_product_thumbnail_url(getattr(i.variant, "product", None)),
            warehouse_code=str(getattr(i.warehouse, "code", "") or ""),
            warehouse_kind=str(getattr(i.warehouse, "kind", "") or ""),
            qty_on_hand=int(i.qty_on_hand),
            qty_reserved=int(i.qty_reserved),
            qty_available=int(i.qty_available),
            offer_visibility=(i.offer_visibility or ""),
        )
        for i in rows
    ]
    return OpsInventoryListOut(page=page, page_size=page_size, total_count=total_count, results=out)


class OpsInventoryAdjustmentOut(Schema):
    id: int
    sku: str
    product_id: int | None = None
    product_name: str = ""
    warehouse_code: str = ""
    warehouse_kind: str = ""
    delta: int
    qty_before: int
    qty_after: int
    reason_code: str = ""
    comment: str = ""
    user_email: str = ""
    created_at: str = ""


class OpsInventoryAdjustmentListOut(Schema):
    page: int
    page_size: int
    total_count: int
    results: list[OpsInventoryAdjustmentOut]


@router.post("/inventory/items/{item_id}/adjust", response=OpsActionResultOut, auth=_auth)
def ops_inventory_adjust(request, item_id: int, payload: OpsInventoryAdjustIn):
    _ensure_shop_context_if_strict(request)
    user = _require_ops_user(request)
    item = InventoryItem.objects.select_related("variant__product", "warehouse").filter(id=item_id).first()
    if item is None:
        raise HttpError(404, "Inventory item not found")

    reason = (payload.reason_code or "").strip().lower()
    if not reason:
        raise HttpError(400, "reason_code is required")

    is_remote = (getattr(item.warehouse, "kind", "") or "") == Warehouse.Kind.REMOTE
    if is_remote and not payload.confirm_remote:
        raise HttpError(
            400,
            "Remote warehouse adjustment requires confirm_remote=true "
            "(manual remote stock edits can break supplier offers)",
        )
    # comment nebeprivalomas — priežastis reason_code pakanka
    next_qty = int(item.qty_on_hand) + int(payload.delta)
    if next_qty < 0:
        raise HttpError(400, "Adjustment would make qty_on_hand negative")
    if next_qty < int(item.qty_reserved):
        raise HttpError(400, "Adjustment would make qty_on_hand lower than qty_reserved")

    before = int(item.qty_on_hand)
    item.qty_on_hand = next_qty
    item.save(update_fields=["qty_on_hand", "updated_at"])

    InventoryAdjustment.objects.create(
        inventory_item=item,
        variant=item.variant,
        warehouse=item.warehouse,
        delta=int(payload.delta),
        qty_before=before,
        qty_after=next_qty,
        reason_code=reason if reason in InventoryAdjustment.ReasonCode.values else InventoryAdjustment.ReasonCode.OTHER,
        comment=(payload.comment or "").strip(),
        user=user,
    )
    return OpsActionResultOut(ok=True, message="Inventory adjusted", updated_ids=[item.id], failed_ids=[])


class OpsInventoryItemCreateIn(Schema):
    variant_id: int
    warehouse_id: int
    qty: int = 0
    offer_visibility: str = "NORMAL"


@router.post("/inventory/items", response=OpsInventoryItemOut, auth=_auth)
def ops_inventory_create_item(request, payload: OpsInventoryItemCreateIn):
    _ensure_shop_context_if_strict(request)
    _require_ops_user(request)
    variant = Variant.objects.filter(id=payload.variant_id).first()
    if variant is None:
        raise HttpError(404, "Variant not found")
    warehouse = Warehouse.objects.filter(id=payload.warehouse_id).first()
    if warehouse is None:
        raise HttpError(404, "Warehouse not found")
    item, created = InventoryItem.objects.get_or_create(
        variant=variant,
        warehouse=warehouse,
        defaults={"qty_on_hand": max(0, int(payload.qty or 0)),
                  "offer_visibility": payload.offer_visibility or "NORMAL"},
    )
    if not created:
        raise HttpError(400, "Šiame sandėlyje likutis jau yra — naudokite korekciją")
    return OpsInventoryItemOut(
        id=int(item.id),
        sku=variant.sku or "",
        product_id=int(variant.product_id) if variant.product_id else None,
        product_name=getattr(getattr(variant, "product", None), "name", "") or "",
        thumbnail_url="",
        warehouse_code=str(getattr(warehouse, "code", "") or ""),
        warehouse_kind=str(getattr(warehouse, "kind", "") or ""),
        qty_on_hand=int(item.qty_on_hand),
        qty_reserved=int(item.qty_reserved),
        qty_available=int(item.qty_on_hand) - int(item.qty_reserved),
        offer_visibility=item.offer_visibility or "",
    )


@router.get("/inventory/adjustments", response=OpsInventoryAdjustmentListOut, auth=_auth)
def ops_inventory_adjustments(
    request,
    sku: str = "",
    warehouse_code: str = "",
    page: int = 1,
    page_size: int = 50,
):
    """Rankinių likučių korekcijų audit'as (kas, kada, kiek, kodėl)."""
    _ensure_shop_context_if_strict(request)
    _require_ops_user(request)
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 50), 100))
    offset = (page - 1) * page_size

    qs = InventoryAdjustment.objects.select_related(
        "variant__product", "warehouse", "user",
    )
    if sku:
        qs = qs.filter(variant__sku__icontains=sku)
    if warehouse_code:
        qs = qs.filter(warehouse__code__iexact=warehouse_code)

    total_count = qs.count()
    rows = list(qs[offset : offset + page_size])
    out = [
        OpsInventoryAdjustmentOut(
            id=int(a.id),
            sku=str(getattr(a.variant, "sku", "") or ""),
            product_id=(getattr(a.variant, "product_id", None)),
            product_name=str(getattr(getattr(a.variant, "product", None), "name", "") or ""),
            warehouse_code=str(getattr(a.warehouse, "code", "") or ""),
            warehouse_kind=str(getattr(a.warehouse, "kind", "") or ""),
            delta=int(a.delta),
            qty_before=int(a.qty_before),
            qty_after=int(a.qty_after),
            reason_code=a.reason_code or "",
            comment=a.comment or "",
            user_email=str(getattr(a.user, "email", "") or ""),
            created_at=_to_iso(a.created_at),
        )
        for a in rows
    ]
    return OpsInventoryAdjustmentListOut(
        page=page, page_size=page_size, total_count=total_count, results=out
    )
