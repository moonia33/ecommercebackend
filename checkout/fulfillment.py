"""Order fulfillment parts: grouping by source warehouse, status transitions
and order-level projections (fulfillment_status, delivery_status,
supplier_reservation_status).

Every FulfillmentPart status change goes through this module and is
recorded as an OrderEvent (kind=fulfillment).
"""
from __future__ import annotations

from datetime import date

from django.db import transaction
from django.utils import timezone

from catalog.models import Warehouse
from checkout.models import (
    FulfillmentPart,
    InventoryAllocation,
    Order,
    OrderEvent,
    OrderLine,
    Shipment,
    ShipmentLine,
    aggregate_delivery_status,
    live_outbound_shipments,
    unshipped_qty_by_line,
)

Route = Warehouse.FulfillmentRoute
Status = FulfillmentPart.Status

DIRECT_ROUTES = {Route.SUPPLIER_OUR_LABEL, Route.SUPPLIER_OWN_CARRIER}
SUPPLIER_ROUTES = {Route.VIA_LOCAL, *DIRECT_ROUTES}
OPEN_STATUSES = {Status.TO_ORDER, Status.ORDERED, Status.PARTIALLY_RECEIVED, Status.PROBLEM}

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    Status.TO_ORDER: {Status.ORDERED, Status.PARTIALLY_RECEIVED, Status.IN_WAREHOUSE,
                      Status.PROBLEM, Status.CANCELLED},
    Status.ORDERED: {Status.TO_ORDER, Status.PARTIALLY_RECEIVED, Status.IN_WAREHOUSE,
                     Status.SHIPPED, Status.PROBLEM, Status.CANCELLED},
    Status.PARTIALLY_RECEIVED: {Status.TO_ORDER, Status.IN_WAREHOUSE, Status.PROBLEM,
                                Status.CANCELLED},
    Status.IN_WAREHOUSE: {Status.TO_ORDER, Status.PARTIALLY_RECEIVED, Status.PROBLEM,
                          Status.CANCELLED},
    Status.SHIPPED: {Status.PROBLEM},
    Status.PROBLEM: {Status.TO_ORDER, Status.ORDERED, Status.PARTIALLY_RECEIVED,
                     Status.IN_WAREHOUSE, Status.SHIPPED, Status.CANCELLED},
    # Reopened when a cancelled order is revived (late payment).
    Status.CANCELLED: {Status.TO_ORDER, Status.ORDERED, Status.PARTIALLY_RECEIVED,
                       Status.IN_WAREHOUSE},
}


class FulfillmentError(ValueError):
    pass


# ---------------------------------------------------------------- helpers

def _is_gift_card_line(line: OrderLine) -> bool:
    product = getattr(getattr(line, "variant", None), "product", None)
    return bool(getattr(product, "is_gift_card", False))


def line_source_warehouse(line: OrderLine) -> Warehouse | None:
    """Source warehouse of a line: a remote allocation wins (it needs
    ordering), then the line's offer, then the first active allocation."""
    allocs = [
        a for a in line.inventory_allocations.all()
        if a.status != InventoryAllocation.Status.RELEASED
    ]
    for a in allocs:
        wh = a.inventory_item.warehouse
        if wh.kind == Warehouse.Kind.REMOTE:
            return wh
    offer = getattr(line, "offer", None)
    if offer is not None and offer.warehouse_id:
        return offer.warehouse
    if allocs:
        return allocs[0].inventory_item.warehouse
    return None


def route_for_warehouse(warehouse: Warehouse | None) -> str:
    if warehouse is None:
        # Nothing in stock anywhere — someone has to order it.
        return Route.VIA_LOCAL
    return warehouse.effective_fulfillment_route


def derive_status(part: FulfillmentPart, lines: list[OrderLine] | None = None) -> str:
    """Status implied by route, timestamps and received quantities."""
    if part.route == Route.OWN_STOCK:
        return Status.IN_WAREHOUSE
    if part.route in DIRECT_ROUTES:
        if part.shipped_at:
            return Status.SHIPPED
        return Status.ORDERED if part.ordered_at else Status.TO_ORDER
    lines = list(part.lines.all()) if lines is None else lines
    need = sum(int(ln.qty) for ln in lines)
    got = sum(min(int(ln.qty_received), int(ln.qty)) for ln in lines)
    if need > 0 and got >= need:
        return Status.IN_WAREHOUSE
    if not part.ordered_at:
        # Outstanding units are not ordered (e.g. after a supplier reset).
        return Status.TO_ORDER
    return Status.PARTIALLY_RECEIVED if got > 0 else Status.ORDERED


def is_overdue(part: FulfillmentPart, *, today: date | None = None) -> bool:
    today = today or timezone.localdate()
    return bool(
        part.expected_date
        and part.status in {Status.ORDERED, Status.PARTIALLY_RECEIVED}
        and part.expected_date < today
    )


def next_actions(part: FulfillmentPart, coverage=None) -> list[str]:
    """Primary action first — admin shows it as the "next step" button.
    Supplier goods are ordered only through the supplier cart (draft PO):
    add_to_cart while units are uncovered, open_cart once all are in it."""
    st = part.status
    actions: list[str] = []
    if st == Status.TO_ORDER:
        if coverage is None:
            from checkout.purchasing import part_coverage
            coverage = part_coverage(part)
        if coverage.cartable > 0:
            actions.append("add_to_cart")
        elif coverage.cart:
            actions.append("open_cart")
        else:
            # Nėra tiekėjo / varianto krepšeliui – užsakoma ranka.
            actions.append("mark_ordered")
    elif st in {Status.ORDERED, Status.PARTIALLY_RECEIVED}:
        actions.append("mark_shipped" if part.route in DIRECT_ROUTES else "receive")
    elif st == Status.PROBLEM:
        actions.append("resolve_problem")
    if st in OPEN_STATUSES and st != Status.PROBLEM:
        actions.append("report_problem")
    if st not in {Status.SHIPPED, Status.CANCELLED}:
        actions.append("set_route")
    return actions


def _record(order: Order, *, name: str, part: FulfillmentPart, user=None,
            payload: dict | None = None) -> None:
    data = {
        "part_id": part.id,
        "warehouse_code": getattr(part.warehouse, "code", "") if part.warehouse_id else "",
        "route": part.route,
        "status": part.status,
    }
    data.update(payload or {})
    OrderEvent.objects.create(
        order=order,
        kind=OrderEvent.Kind.FULFILLMENT,
        name=name,
        actor_user=user if user is not None and getattr(user, "is_authenticated", False) else None,
        actor_label=str(getattr(user, "email", "") or "") if user is not None else "system",
        payload=data,
    )


def _set_status(part: FulfillmentPart, new: str, *, user=None, event: str,
                payload: dict | None = None, extra_fields: list[str] | None = None) -> None:
    old = part.status
    if new != old and new not in ALLOWED_TRANSITIONS.get(old, set()):
        raise FulfillmentError(f"Transition {old} -> {new} is not allowed")
    part.status = new
    part.save(update_fields=["status", "updated_at", *(extra_fields or [])])
    _record(part.order, name=event, part=part, user=user,
            payload={"from": old, "to": new, **(payload or {})})


# ---------------------------------------------------------------- sync

def sync_fulfillment_parts(order: Order) -> None:
    """(Re)group the order's physical lines into one part per source
    warehouse, then refresh order-level projections. Idempotent."""
    if not Order.objects.filter(pk=order.pk).exists():
        return
    from rentals.models import RENTAL_SHIPPING_METHOD
    if order.shipping_method == RENTAL_SHIPPING_METHOD:
        return
    if order.status == Order.Status.COMPLETED:
        return
    if order.status == Order.Status.CANCELLED:
        cancel_open_parts(order)
        return
    lines = [
        ln for ln in OrderLine.objects.filter(order=order)
        .select_related("variant__product", "offer__warehouse", "fulfillment_part")
        .prefetch_related("inventory_allocations__inventory_item__warehouse")
        if not _is_gift_card_line(ln)
    ]
    parts = list(order.fulfillment_parts.select_related("warehouse"))

    groups: dict[int | None, list[OrderLine]] = {}
    warehouses: dict[int | None, Warehouse | None] = {}
    for ln in lines:
        wh = line_source_warehouse(ln)
        key = wh.id if wh is not None else None
        groups.setdefault(key, []).append(ln)
        warehouses[key] = wh

    with transaction.atomic():
        parts_by_id = {p.id: p for p in parts}
        assigned: dict[int, list[OrderLine]] = {}
        line_updates: list[OrderLine] = []
        for key, group in groups.items():
            for ln in group:
                # A line stays in its part while the source warehouse matches —
                # merged orders keep their own parts (route, PO ref, status).
                part = parts_by_id.get(ln.fulfillment_part_id)
                if part is None or part.warehouse_id != key:
                    part = _accepting_part(parts, key)
                if part is None:
                    wh = warehouses[key]
                    part = FulfillmentPart(order=order, warehouse=wh, route=route_for_warehouse(wh))
                    part.status = derive_status(part, [])
                    part.save()
                    parts.append(part)
                    parts_by_id[part.id] = part
                    _record(order, name="part_created", part=part)
                assigned.setdefault(part.id, []).append(ln)
                if ln.fulfillment_part_id != part.id:
                    ln.fulfillment_part_id = part.id
                    line_updates.append(ln)
        if line_updates:
            OrderLine.objects.bulk_update(line_updates, ["fulfillment_part"])

        for part_id, part_lines in assigned.items():
            part = parts_by_id[part_id]
            if part.status == Status.CANCELLED:
                # Order revived (e.g. late payment) — reopen the part.
                _set_status(part, derive_status(part, part_lines), event="part_reopened")
            if part.status in {Status.TO_ORDER, Status.PARTIALLY_RECEIVED, Status.IN_WAREHOUSE} \
                    and part.route == Route.VIA_LOCAL:
                derived = derive_status(part, part_lines)
                if derived != part.status:
                    _set_status(part, derived, event="part_quantities_changed")
            if part.route == Route.OWN_STOCK:
                _sync_stock_shortfall(part, part_lines)

        for part in parts:
            if part.id in assigned or part.status in {Status.CANCELLED, Status.SHIPPED}:
                continue
            if part.status in {Status.TO_ORDER, Status.IN_WAREHOUSE} and not part.supplier_reference:
                part.delete()
            else:
                _set_status(part, Status.CANCELLED, event="part_cancelled",
                            payload={"reason": "no_lines"})

        refresh_order_fulfillment(order)


def _accepting_part(parts: list[FulfillmentPart], warehouse_id: int | None) -> FulfillmentPart | None:
    """Part that can take new lines: not yet ordered at the supplier, or our
    own stock. Ordered / received / shipped parts get a fresh part instead."""
    for p in sorted(parts, key=lambda p: p.id):
        if p.warehouse_id != warehouse_id:
            continue
        if p.status == Status.TO_ORDER:
            return p
        if p.route == Route.OWN_STOCK and p.status in {Status.IN_WAREHOUSE, Status.PROBLEM}:
            return p
    return None


SHORTFALL_REASON = "Trūksta likučio"


def _allocated_qty(line: OrderLine) -> int:
    return sum(
        int(a.qty) for a in line.inventory_allocations.all()
        if a.status != InventoryAllocation.Status.RELEASED
    )


def _shortfall_skus(lines: list[OrderLine]) -> list[str]:
    return [ln.sku for ln in lines if _allocated_qty(ln) < int(ln.qty)]


def _sync_stock_shortfall(part: FulfillmentPart, lines: list[OrderLine]) -> None:
    """own_stock part is ready only if every unit is actually reserved."""
    short = _shortfall_skus(lines)
    if short and part.status == Status.IN_WAREHOUSE:
        part.problem_reason = f"{SHORTFALL_REASON}: {', '.join(short)}"[:255]
        _set_status(part, Status.PROBLEM, event="part_problem",
                    extra_fields=["problem_reason"], payload={"reason": part.problem_reason})
    elif not short and part.status == Status.PROBLEM \
            and part.problem_reason.startswith(SHORTFALL_REASON):
        part.problem_reason = ""
        _set_status(part, Status.IN_WAREHOUSE, event="part_problem_resolved",
                    extra_fields=["problem_reason"])


def cancel_open_parts(order: Order, *, user=None) -> None:
    for part in order.fulfillment_parts.exclude(status__in=[Status.CANCELLED, Status.SHIPPED]):
        _set_status(part, Status.CANCELLED, user=user, event="part_cancelled",
                    payload={"reason": "order_cancelled"})
    refresh_order_fulfillment(order)


# ---------------------------------------------------------------- projections

def aggregate_fulfillment_status(statuses: list[str]) -> str:
    active = [s for s in statuses if s != Status.CANCELLED]
    if not active:
        return Order.FulfillmentStatus.NONE
    if Status.PROBLEM in active:
        return Order.FulfillmentStatus.PROBLEM
    if Status.TO_ORDER in active:
        return Order.FulfillmentStatus.TO_ORDER
    if any(s in {Status.ORDERED, Status.PARTIALLY_RECEIVED} for s in active):
        return Order.FulfillmentStatus.AWAITING_SUPPLIER
    return Order.FulfillmentStatus.READY


def _legacy_supplier_status(parts: list[FulfillmentPart]) -> str:
    sup = [p for p in parts if p.route in SUPPLIER_ROUTES]
    if not sup:
        return Order.SupplierReservationStatus.NOT_NEEDED
    statuses = {p.status for p in sup}
    if statuses == {Status.CANCELLED}:
        return Order.SupplierReservationStatus.CANCELLED
    if Status.PROBLEM in statuses:
        return Order.SupplierReservationStatus.FAILED
    if Status.TO_ORDER in statuses:
        return Order.SupplierReservationStatus.PENDING
    return Order.SupplierReservationStatus.RESERVED


_PRE_SHIPMENT_DELIVERY = {Order.DeliveryStatus.PENDING, Order.DeliveryStatus.AWAITING_STOCK}


def refresh_order_fulfillment(order: Order) -> None:
    """Project parts onto Order.fulfillment_status, delivery_status
    (awaiting_stock while goods are missing) and the legacy
    supplier_reservation_status."""
    parts = list(order.fulfillment_parts.all())
    fields: list[str] = []

    fs = aggregate_fulfillment_status([p.status for p in parts])
    if order.fulfillment_status != fs:
        order.fulfillment_status = fs
        fields.append("fulfillment_status")

    has_outbound = order.shipments.filter(kind=Shipment.Kind.OUTBOUND).exists()
    split = order.shipments.filter(kind=Shipment.Kind.OUTBOUND, lines__isnull=False).exclude(
        status=Shipment.Status.CANCELLED).exists()
    if split:
        # Siuntos su eilutėmis (dalinis / tiekėjo siuntimas) – agregatas pagal siuntas.
        ds = aggregate_delivery_status(order)
        if order.delivery_status != ds:
            order.delivery_status = ds
            fields.append("delivery_status")
    elif not has_outbound and order.delivery_status in _PRE_SHIPMENT_DELIVERY:
        waiting = fs in {Order.FulfillmentStatus.TO_ORDER,
                         Order.FulfillmentStatus.AWAITING_SUPPLIER,
                         Order.FulfillmentStatus.PROBLEM}
        ds = Order.DeliveryStatus.AWAITING_STOCK if waiting else Order.DeliveryStatus.PENDING
        if order.delivery_status != ds:
            order.delivery_status = ds
            fields.append("delivery_status")

    sr = _legacy_supplier_status(parts)
    if order.supplier_reservation_status != sr:
        order.supplier_reservation_status = sr
        fields.append("supplier_reservation_status")
        if sr == Order.SupplierReservationStatus.RESERVED and order.supplier_reserved_at is None:
            order.supplier_reserved_at = timezone.now()
            fields.append("supplier_reserved_at")
        elif sr != Order.SupplierReservationStatus.RESERVED and order.supplier_reserved_at:
            order.supplier_reserved_at = None
            fields.append("supplier_reserved_at")

    if fields:
        order.save(update_fields=[*fields, "updated_at"])

    from checkout.customer_tracking import schedule_delay_check
    schedule_delay_check(order)


# ---------------------------------------------------------------- actions

def _require_supplier_route(part: FulfillmentPart) -> None:
    if part.route not in SUPPLIER_ROUTES:
        raise FulfillmentError("Part ships from our own stock — nothing to order")


def mark_ordered(part: FulfillmentPart, *, user=None, supplier_reference: str | None = None,
                 expected_date: date | None = None, note: str = "") -> FulfillmentPart:
    _require_supplier_route(part)
    if part.status not in {Status.TO_ORDER, Status.PROBLEM}:
        raise FulfillmentError(f"Cannot mark ordered from status {part.status}")
    fields = ["ordered_at", "problem_reason"]
    part.ordered_at = part.ordered_at or timezone.now()
    part.problem_reason = ""
    if supplier_reference is not None:
        part.supplier_reference = supplier_reference.strip()
        fields.append("supplier_reference")
    if expected_date is not None:
        part.expected_date = expected_date
        fields.append("expected_date")
    _set_status(part, Status.ORDERED, user=user, event="part_ordered", extra_fields=fields,
                payload={"supplier_reference": part.supplier_reference,
                         "expected_date": part.expected_date.isoformat() if part.expected_date else "",
                         "note": note})
    refresh_order_fulfillment(part.order)
    return part


def receive(part: FulfillmentPart, *, user=None, quantities: dict[int, int] | None = None,
            note: str = "") -> FulfillmentPart:
    """Record goods arrived at our warehouse. quantities = {line_id: qty
    arrived now}; None = everything outstanding arrived."""
    if part.route != Route.VIA_LOCAL:
        raise FulfillmentError("Only parts routed via our warehouse can be received")
    if part.status in {Status.IN_WAREHOUSE, Status.SHIPPED, Status.CANCELLED}:
        raise FulfillmentError(f"Cannot receive in status {part.status}")
    lines = {ln.id: ln for ln in part.lines.all()}
    if quantities is None:
        quantities = {lid: int(ln.qty) - int(ln.qty_received) for lid, ln in lines.items()}
    received: dict[int, int] = {}
    for lid, qty in quantities.items():
        ln = lines.get(int(lid))
        if ln is None:
            raise FulfillmentError(f"Line {lid} does not belong to this part")
        qty = int(qty)
        if qty < 0:
            raise FulfillmentError("qty must be >= 0")
        outstanding = int(ln.qty) - int(ln.qty_received)
        if qty > outstanding:
            raise FulfillmentError(
                f"Line {lid}: received {qty} > outstanding {outstanding}")
        if qty:
            ln.qty_received = int(ln.qty_received) + qty
            received[ln.id] = qty
    if not received:
        raise FulfillmentError("Nothing to receive")
    OrderLine.objects.bulk_update([lines[i] for i in received], ["qty_received"])

    if part.ordered_at is None:
        part.ordered_at = timezone.now()
    new = derive_status(part, list(lines.values()))
    fields = ["ordered_at", "problem_reason"]
    part.problem_reason = ""
    if new == Status.IN_WAREHOUSE:
        part.received_at = timezone.now()
        fields.append("received_at")
    _set_status(part, new, user=user, event="part_received", extra_fields=fields,
                payload={"lines": {str(k): v for k, v in received.items()}, "note": note})
    refresh_order_fulfillment(part.order)
    return part


def mark_shipped(part: FulfillmentPart, *, user=None, note: str = "",
                 tracking_number: str = "", carrier_code: str = "") -> FulfillmentPart:
    if part.route not in DIRECT_ROUTES:
        raise FulfillmentError("Only supplier-direct parts are shipped by the supplier")
    if part.status not in {Status.TO_ORDER, Status.ORDERED, Status.PROBLEM}:
        raise FulfillmentError(f"Cannot mark shipped from status {part.status}")
    now = timezone.now()
    part.ordered_at = part.ordered_at or now
    part.shipped_at = now
    part.problem_reason = ""
    if part.status == Status.TO_ORDER:
        _set_status(part, Status.ORDERED, user=user, event="part_ordered",
                    extra_fields=["ordered_at"])
    _set_status(part, Status.SHIPPED, user=user, event="part_shipped",
                extra_fields=["ordered_at", "shipped_at", "problem_reason"],
                payload={"note": note, "tracking_number": tracking_number})
    shipment = ensure_part_shipment(part, user=user)
    shipment.status = Shipment.Status.PICKED_UP
    if tracking_number.strip():
        shipment.tracking_number = tracking_number.strip()[:64]
    if carrier_code.strip():
        shipment.carrier_code = carrier_code.strip()[:32]
    shipment.save(update_fields=["status", "tracking_number", "carrier_code", "updated_at"])
    shipment.apply_to_order_projection()
    refresh_order_fulfillment(part.order)
    return part


# ---------------------------------------------------------------- shipments

def part_shipment(part: FulfillmentPart) -> Shipment | None:
    return (part.shipments.filter(kind=Shipment.Kind.OUTBOUND)
            .exclude(status=Shipment.Status.CANCELLED).order_by("-id").first())


def _add_shipment_lines(shipment: Shipment, quantities: dict[int, int]) -> None:
    ShipmentLine.objects.bulk_create([
        ShipmentLine(shipment=shipment, order_line_id=lid, qty=qty)
        for lid, qty in quantities.items() if qty > 0
    ])


def ensure_part_shipment(part: FulfillmentPart, *, user=None) -> Shipment:
    """Tiekėjo siunčiama dalis = atskira siunta su tos dalies eilutėmis."""
    if part.route not in DIRECT_ROUTES:
        raise FulfillmentError("Only supplier-direct parts have their own shipment")
    shipment = part_shipment(part)
    if shipment is not None:
        return shipment
    order = part.order
    own_label = part.route == Route.SUPPLIER_OUR_LABEL
    shipment = Shipment.objects.create(
        order=order, kind=Shipment.Kind.OUTBOUND, status=Shipment.Status.PENDING,
        fulfillment_part=part,
        shipping_method=(order.shipping_method or "") if own_label else "",
        pickup_locker=order.pickup_locker if own_label else None,
        pickup_point_id=(order.pickup_point_id or "") if own_label else "",
        pickup_point_name=(order.pickup_point_name or "") if own_label else "",
        created_by=user,
    )
    _add_shipment_lines(shipment, {ln.id: int(ln.qty) for ln in part.lines.all()})
    return shipment


def shippable_qty_by_line(order: Order) -> dict[int, int]:
    """Kiek kiekvienos eilutės vienetų jau turime sandėlyje ir dar neišsiuntėme."""
    live = live_outbound_shipments(order)
    unshipped = unshipped_qty_by_line(order, live)
    if unshipped is None:
        return {}
    out: dict[int, int] = {}
    parts = (order.fulfillment_parts.exclude(status__in=[Status.CANCELLED, Status.SHIPPED])
             .exclude(route__in=DIRECT_ROUTES)
             .prefetch_related("lines", "lines__inventory_allocations"))
    for part in parts:
        for ln in part.lines.all():
            got = _allocated_qty(ln) if part.route == Route.OWN_STOCK else int(ln.qty_received)
            have = min(got, int(ln.qty))
            shipped = int(ln.qty) - unshipped.get(ln.id, 0)
            left = min(have - shipped, unshipped.get(ln.id, 0))
            if left > 0:
                out[ln.id] = left
    return out


def remaining_lines_for_shipment(order: Order) -> dict[int, int]:
    """Jau turimi, dar neišsiųsti (ne tiekėjo siunčiami) vienetai – kitai mūsų siuntai."""
    return shippable_qty_by_line(order)


@transaction.atomic
def create_partial_shipment(order: Order, *, quantities: dict[int, int], user=None,
                            notes: str = "") -> Shipment:
    """„Išsiųsti dalį dabar“ – atskira siunta tik su jau turimomis prekėmis."""
    Order.objects.select_for_update().filter(id=order.id).first()
    for sh in live_outbound_shipments(order):
        if not sh.lines.all():
            raise FulfillmentError(
                f"Užsakymas jau turi bendrą siuntą S{sh.id} – dalinis išsiuntimas negalimas")
    available = shippable_qty_by_line(order)
    if not available:
        raise FulfillmentError("Nėra prekių, kurias galima išsiųsti dabar")
    wanted = {int(k): int(v) for k, v in quantities.items() if int(v) > 0}
    if not wanted:
        raise FulfillmentError("Pasirinkite bent vieną prekę")
    for lid, qty in wanted.items():
        if qty > available.get(lid, 0):
            raise FulfillmentError(
                f"Eilutė {lid}: galima išsiųsti {available.get(lid, 0)}, prašoma {qty}")
    shipment = Shipment.objects.create(
        order=order, kind=Shipment.Kind.OUTBOUND, status=Shipment.Status.PENDING,
        shipping_method=order.shipping_method or "",
        pickup_locker=order.pickup_locker,
        pickup_point_id=order.pickup_point_id or "",
        pickup_point_name=order.pickup_point_name or "",
        notes=notes or "", created_by=user,
    )
    _add_shipment_lines(shipment, wanted)
    OrderEvent.objects.create(
        order=order, kind=OrderEvent.Kind.DELIVERY, name="partial_shipment_created",
        actor_user=user if getattr(user, "is_authenticated", False) else None,
        payload={"shipment_id": shipment.id, "lines": {str(k): v for k, v in wanted.items()}})
    shipment.apply_to_order_projection()
    refresh_order_fulfillment(order)
    return shipment


def report_problem(part: FulfillmentPart, *, user=None, reason: str) -> FulfillmentPart:
    reason = (reason or "").strip()
    if not reason:
        raise FulfillmentError("reason is required")
    part.problem_reason = reason[:255]
    _set_status(part, Status.PROBLEM, user=user, event="part_problem",
                extra_fields=["problem_reason"], payload={"reason": part.problem_reason})
    refresh_order_fulfillment(part.order)
    return part


def resolve_problem(part: FulfillmentPart, *, user=None, note: str = "") -> FulfillmentPart:
    if part.status != Status.PROBLEM:
        raise FulfillmentError("Part has no open problem")
    if part.route == Route.OWN_STOCK:
        short = _shortfall_skus(list(part.lines.prefetch_related("inventory_allocations")))
        if short:
            raise FulfillmentError(f"{SHORTFALL_REASON}: {', '.join(short)}")
    part.problem_reason = ""
    _set_status(part, derive_status(part), user=user, event="part_problem_resolved",
                extra_fields=["problem_reason"], payload={"note": note})
    if part.status == Status.TO_ORDER:
        from checkout.purchasing import sync_part_from_sent_po
        sync_part_from_sent_po(part, user=user)
    refresh_order_fulfillment(part.order)
    return part


def set_route(part: FulfillmentPart, *, route: str, user=None) -> FulfillmentPart:
    if route not in Route.values:
        raise FulfillmentError(f"Invalid route '{route}'")
    if part.status in {Status.SHIPPED, Status.CANCELLED}:
        raise FulfillmentError(f"Cannot change route in status {part.status}")
    old = part.route
    if old == route:
        return part
    part.route = route
    part.route_overridden = route != route_for_warehouse(part.warehouse)
    part.save(update_fields=["route", "route_overridden", "updated_at"])
    _record(part.order, name="part_route_changed", part=part, user=user,
            payload={"from": old, "to": route})
    if part.status != Status.PROBLEM:
        new = derive_status(part)
        if new != part.status:
            _set_status(part, new, user=user, event="part_status_derived")
    refresh_order_fulfillment(part.order)
    return part


def update_details(part: FulfillmentPart, *, user=None, supplier_reference: str | None = None,
                   expected_date: date | None = None, clear_expected_date: bool = False,
                   notes: str | None = None) -> FulfillmentPart:
    fields: list[str] = []
    if supplier_reference is not None:
        part.supplier_reference = supplier_reference.strip()[:120]
        fields.append("supplier_reference")
    if clear_expected_date:
        part.expected_date = None
        fields.append("expected_date")
    elif expected_date is not None:
        part.expected_date = expected_date
        fields.append("expected_date")
    if notes is not None:
        part.notes = notes
        fields.append("notes")
    if not fields:
        raise FulfillmentError("No fields to update")
    part.save(update_fields=[*fields, "updated_at"])
    _record(part.order, name="part_updated", part=part, user=user, payload={"fields": fields})
    if "expected_date" in fields:
        from checkout.customer_tracking import schedule_delay_check
        schedule_delay_check(part.order)
    return part


def reset_to_order(part: FulfillmentPart, *, user=None, reason: str = "") -> FulfillmentPart:
    """Outstanding units are no longer on any supplier order (e.g. purchase
    order cancelled or only partly covered): back to the "to order" queue."""
    if part.status not in {Status.ORDERED, Status.PARTIALLY_RECEIVED, Status.PROBLEM}:
        raise FulfillmentError(f"Cannot reset to to_order from status {part.status}")
    part.ordered_at = None
    part.problem_reason = ""
    _set_status(part, Status.TO_ORDER, user=user, event="part_reset",
                extra_fields=["ordered_at", "problem_reason"], payload={"reason": reason})
    refresh_order_fulfillment(part.order)
    return part


def apply_legacy_supplier_status(order: Order, status: str, *, user=None) -> None:
    """Old order-level supplier_reservation_status writes (ops PATCH,
    Django admin bulk actions) mapped onto the order's supplier parts."""
    parts = [p for p in order.fulfillment_parts.all() if p.route in SUPPLIER_ROUTES]
    for part in parts:
        try:
            if status == Order.SupplierReservationStatus.RESERVED and part.status in {
                    Status.TO_ORDER, Status.PROBLEM}:
                # „Rezervuota pas tiekėją“ = prekės tiekėjo krepšelyje (PO juodraštyje);
                # „Užsakyta“ dalis tampa tik paleidus PO.
                from checkout import purchasing as pur
                if part.status == Status.PROBLEM:
                    resolve_problem(part, user=user)
                if part.status == Status.TO_ORDER and part.warehouse_id:
                    try:
                        pur.add_to_cart(warehouse=part.warehouse,
                                        order_line_ids=[ln.id for ln in part.lines.all()],
                                        user=user)
                    except pur.PurchasingError:
                        pass
            elif status == Order.SupplierReservationStatus.FAILED and part.status in OPEN_STATUSES:
                report_problem(part, user=user, reason="Supplier reservation failed")
            elif status == Order.SupplierReservationStatus.CANCELLED and part.status in OPEN_STATUSES:
                # Goods are still on the order — they must be sourced elsewhere.
                report_problem(part, user=user, reason="Supplier reservation cancelled")
            elif status == Order.SupplierReservationStatus.PENDING and part.status in {
                    Status.ORDERED, Status.PROBLEM, Status.CANCELLED}:
                part.ordered_at = None
                part.problem_reason = ""
                _set_status(part, Status.TO_ORDER, user=user, event="part_reset",
                            extra_fields=["ordered_at", "problem_reason"])
        except FulfillmentError:
            continue
    refresh_order_fulfillment(order)
