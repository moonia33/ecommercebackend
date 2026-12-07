"""Backfill FulfillmentPart rows for open orders.

Kept separate from the schema migration (0046): updating rows in the same
transaction as an indexed AddField fails on PostgreSQL with
"pending trigger events".
"""
from django.db import migrations

OPEN_ORDER_STATUSES = ("pending", "processing")
SHIPPED_DELIVERY = {
    "packing", "packed", "picked_up", "in_transit", "at_pickup_point",
    "delivered", "returning", "returned",
}


def _route(wh):
    if wh is None:
        return "via_local"
    if wh.fulfillment_route:
        return wh.fulfillment_route
    return "via_local" if wh.kind == "remote" else "own_stock"


def _part_status(route, order):
    if route == "own_stock":
        return "in_warehouse"
    if order.delivery_status in SHIPPED_DELIVERY:
        return "in_warehouse" if route == "via_local" else "shipped"
    return {
        "reserved": "ordered",
        "failed": "problem",
        "cancelled": "cancelled",
    }.get(order.supplier_reservation_status, "to_order")


def _aggregate(statuses):
    active = [s for s in statuses if s != "cancelled"]
    if not active:
        return ""
    if "problem" in active:
        return "problem"
    if "to_order" in active:
        return "to_order"
    if any(s in ("ordered", "partially_received") for s in active):
        return "awaiting_supplier"
    return "ready"


def forwards(apps, schema_editor):
    Order = apps.get_model("checkout", "Order")
    OrderLine = apps.get_model("checkout", "OrderLine")
    InventoryAllocation = apps.get_model("checkout", "InventoryAllocation")
    FulfillmentPart = apps.get_model("checkout", "FulfillmentPart")
    Warehouse = apps.get_model("catalog", "Warehouse")

    warehouses = {w.id: w for w in Warehouse.objects.all()}
    orders = Order.objects.filter(status__in=OPEN_ORDER_STATUSES).exclude(
        fulfillment_parts__isnull=False)
    for order in orders.iterator(chunk_size=200):
        lines = list(
            OrderLine.objects.filter(order_id=order.id)
            .exclude(variant__product__is_gift_card=True)
            .select_related("offer")
        )
        if not lines:
            continue
        alloc_wh: dict[int, list[int]] = {}
        for line_id, wh_id in (
            InventoryAllocation.objects.filter(order_line_id__in=[ln.id for ln in lines])
            .exclude(status="released")
            .values_list("order_line_id", "inventory_item__warehouse_id")
            .order_by("id")
        ):
            alloc_wh.setdefault(line_id, []).append(wh_id)

        groups: dict = {}
        for ln in lines:
            wh_ids = alloc_wh.get(ln.id, [])
            remote = [w for w in wh_ids if getattr(warehouses.get(w), "kind", "") == "remote"]
            if remote:
                key = remote[0]
            elif ln.offer_id and ln.offer.warehouse_id:
                key = ln.offer.warehouse_id
            elif wh_ids:
                key = wh_ids[0]
            else:
                key = None
            groups.setdefault(key, []).append(ln.id)

        statuses = []
        for key, line_ids in groups.items():
            wh = warehouses.get(key) if key is not None else None
            route = _route(wh)
            status = _part_status(route, order)
            part = FulfillmentPart.objects.create(
                order_id=order.id,
                warehouse_id=key,
                route=route,
                status=status,
                ordered_at=order.supplier_reserved_at if status == "ordered" else None,
            )
            OrderLine.objects.filter(id__in=line_ids).update(fulfillment_part_id=part.id)
            if status == "in_warehouse" and route == "via_local":
                for ln in lines:
                    if ln.id in line_ids:
                        OrderLine.objects.filter(id=ln.id).update(qty_received=ln.qty)
            statuses.append(status)
        Order.objects.filter(id=order.id).update(fulfillment_status=_aggregate(statuses))


class Migration(migrations.Migration):

    dependencies = [
        ("checkout", "0046_fulfillment_parts"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
