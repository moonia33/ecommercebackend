"""Kliento užsakymo sekimas: etapas, progresas, siuntos ir laiškai esminiais
momentais (išsiųsta, atvyko / laukia paštomate, vėluoja).

Tiekėjų pavadinimai klientui nerodomi – tik „Iš mūsų sandėlio“ /
„Iš partnerio sandėlio“.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from catalog.models import Warehouse
from checkout.models import FulfillmentPart, InventoryAllocation, Order, OrderEvent, Shipment
from checkout.statuses import get_status_label

log = logging.getLogger(__name__)

Route = Warehouse.FulfillmentRoute
PartStatus = FulfillmentPart.Status

DISPATCHED = {Shipment.Status.PICKED_UP, Shipment.Status.IN_TRANSIT,
              Shipment.Status.AT_PICKUP_POINT, Shipment.Status.DELIVERED}
ARRIVED = {Shipment.Status.AT_PICKUP_POINT, Shipment.Status.DELIVERED}
VISIBLE_SHIPMENT = DISPATCHED | {Shipment.Status.PACKED, Shipment.Status.RETURNING,
                                 Shipment.Status.RETURNED}
WAITING_PART = {PartStatus.TO_ORDER, PartStatus.ORDERED, PartStatus.PARTIALLY_RECEIVED,
                PartStatus.PROBLEM}
DIRECT_ROUTES = {Route.SUPPLIER_OUR_LABEL, Route.SUPPLIER_OWN_CARRIER}
CARRIER_NAMES = {"dpd": "DPD", "unisend": "Unisend", "lp_express": "LP Express",
                 "omniva": "Omniva", "venipak": "Venipak", "gls": "GLS"}


def _shipping_days() -> int:
    return int(getattr(settings, "CUSTOMER_DELAY_SHIPPING_DAYS", 2))


def _is_physical(line) -> bool:
    v = getattr(line, "variant", None)
    p = getattr(v, "product", None) if v is not None else None
    return not (p is not None and getattr(p, "is_gift_card", False))


class _Snapshot:
    """Viena užklausų porcija – tinka ir sąrašui (prefetch), ir detalei."""

    def __init__(self, order: Order):
        self.order = order
        self.lines = [ln for ln in order.lines.all() if _is_physical(ln)]
        self.parts = [p for p in order.fulfillment_parts.all() if p.status != PartStatus.CANCELLED]
        self.shipments = [
            s for s in order.shipments.all()
            if s.kind == Shipment.Kind.OUTBOUND and s.status != Shipment.Status.CANCELLED
        ]
        self.part_by_id = {p.id: p for p in self.parts}
        far = timezone.now() + timedelta(days=36500)
        lineless = sorted((x for x in self.shipments if not list(x.lines.all())),
                          key=lambda x: (x.status not in DISPATCHED, x.dispatched_at or far, x.id))
        self.primary_lineless_id = lineless[0].id if lineless else None

    def carried_qty(self, shipment: Shipment) -> dict[int, int]:
        """Kiek kiekvienos eilutės vienetų veža siunta. Siuntos be eilučių
        (papildomos pakuotės) kartu veža viską, ko neveža siuntos su eilutėmis –
        likutis priskiriamas vienai iš jų (pirmai išvykusiai)."""
        own = list(shipment.lines.all())
        if own:
            return {sl.order_line_id: int(sl.qty) for sl in own}
        if shipment.id != self.primary_lineless_id:
            return {}
        others: dict[int, int] = {}
        for s in self.shipments:
            if s.id == shipment.id:
                continue
            for sl in s.lines.all():
                others[sl.order_line_id] = others.get(sl.order_line_id, 0) + int(sl.qty)
        return {
            ln.id: int(ln.qty) - others.get(ln.id, 0)
            for ln in self.lines if int(ln.qty) - others.get(ln.id, 0) > 0
        }

    def shipped_by_line(self) -> dict[int, int]:
        out: dict[int, int] = {}
        for s in self.shipments:
            if s.status not in DISPATCHED:
                continue
            for lid, qty in self.carried_qty(s).items():
                out[lid] = out.get(lid, 0) + qty
        return out

    def ready_by_line(self) -> dict[int, int]:
        """Vienetai, kurie jau mūsų sandėlyje arba jau išsiųsti."""
        shipped = self.shipped_by_line()
        out: dict[int, int] = {}
        for ln in self.lines:
            part = self.part_by_id.get(ln.fulfillment_part_id)
            if part is None:
                have = int(ln.qty) if self.order.fulfillment_status in {
                    Order.FulfillmentStatus.NONE, Order.FulfillmentStatus.READY} else 0
            elif part.route == Route.OWN_STOCK:
                have = sum(int(a.qty) for a in ln.inventory_allocations.all()
                           if a.status != InventoryAllocation.Status.RELEASED)
            elif part.route == Route.VIA_LOCAL:
                have = int(ln.qty_received)
            else:
                have = 0
            out[ln.id] = min(int(ln.qty), max(have, shipped.get(ln.id, 0)))
        return out

    def waiting_parts(self) -> list[FulfillmentPart]:
        return [p for p in self.parts if p.status in WAITING_PART]

    def fully_dispatched(self) -> bool:
        if not self.lines:
            return False
        shipped = self.shipped_by_line()
        return all(shipped.get(ln.id, 0) >= int(ln.qty) for ln in self.lines)


def customer_stage(snap: _Snapshot) -> str:
    o = snap.order
    if o.status == Order.Status.CANCELLED:
        return "cancelled"
    if o.delivery_status == Order.DeliveryStatus.DELIVERED or o.status == Order.Status.COMPLETED:
        return "delivered"
    if o.delivery_status == Order.DeliveryStatus.AT_PICKUP_POINT:
        return "at_pickup_point"
    if o.status == Order.Status.PENDING and o.payment_status == Order.PaymentStatus.UNPAID:
        return "accepted"
    if any(s.status in DISPATCHED for s in snap.shipments):
        return "shipped" if snap.fully_dispatched() else "partially_shipped"
    if snap.waiting_parts():
        return "ordered_from_partner"
    if any(p.route == Route.VIA_LOCAL for p in snap.parts):
        return "in_warehouse"
    return "preparing"


def delay_info(snap: _Snapshot, *, today: date | None = None) -> tuple[bool, date | None]:
    """(vėluoja?, nauja numatoma data). Vėluoja, kai prekės iš partnerio
    neatvyks laiku arba pažadėta data jau beveik praėjo, o prekių vis dar nėra."""
    o = snap.order
    today = today or timezone.localdate()
    promised = o.delivery_max_date
    if (promised is None or o.status != Order.Status.PROCESSING
            or snap.fully_dispatched()):
        return False, None
    waiting = snap.waiting_parts()
    if not waiting:
        return False, None
    days = _shipping_days()
    expected = [p.expected_date for p in waiting if p.expected_date]
    latest = max(expected) if expected else None
    eta = latest + timedelta(days=days) if latest else None
    if eta and eta < today + timedelta(days=days):
        eta = today + timedelta(days=days)
    if eta and eta > promised:
        return True, eta
    if today + timedelta(days=days) > promised:
        return True, eta
    return False, None


def _carrier_name(code: str) -> str:
    code = (code or "").strip()
    return CARRIER_NAMES.get(code.lower(), code.upper() if len(code) <= 4 else code)


def _iso(dt) -> str:
    return dt.isoformat() if dt else ""


def build_customer_tracking(order: Order, language_code: str) -> dict:
    snap = _Snapshot(order)
    lang = language_code
    stage = customer_stage(snap)
    delayed, eta = delay_info(snap)

    ready = snap.ready_by_line()
    shipped = snap.shipped_by_line()
    total = sum(int(ln.qty) for ln in snap.lines)

    line_names = {ln.id: ln.name for ln in snap.lines}
    shipments_out = []
    for s in sorted(snap.shipments, key=lambda x: x.id):
        if s.status not in VISIBLE_SHIPMENT:
            continue
        part = snap.part_by_id.get(s.fulfillment_part_id) if s.fulfillment_part_id else None
        source = "partner" if part is not None and part.route in DIRECT_ROUTES else "own"
        shipments_out.append({
            "id": s.id,
            "status": s.status,
            "status_label": get_status_label("delivery_status", s.status, lang),
            "source": source,
            "source_label": get_status_label("shipment_source", source, lang),
            "carrier": _carrier_name(s.carrier_code),
            "tracking_number": s.tracking_number or "",
            "pickup_point_name": s.pickup_point_name or "",
            "dispatched_at": _iso(s.dispatched_at),
            "items": [
                {"name": line_names.get(lid, ""), "qty": qty}
                for lid, qty in snap.carried_qty(s).items() if lid in line_names
            ],
        })

    steps = _timeline(snap, stage)
    return {
        "customer_stage": stage,
        "customer_stage_label": get_status_label("customer_stage", stage, lang),
        "progress": {
            "items_total": total,
            "items_ready": sum(ready.values()),
            "items_shipped": sum(shipped.values()),
        },
        "timeline": [
            {**st, "label": get_status_label("customer_stage", st["code"], lang)}
            for st in steps
        ],
        "shipments": shipments_out,
        "delayed": delayed,
        "eta_date": eta.isoformat() if eta else "",
    }


def _timeline(snap: _Snapshot, stage: str) -> list[dict]:
    o = snap.order
    steps: list[dict] = [{"code": "accepted", "done": True, "at": _iso(o.created_at)}]
    if stage == "cancelled":
        return steps + [{"code": "cancelled", "done": True, "at": _iso(o.updated_at)}]
    if o.payment_status != Order.PaymentStatus.COD:
        steps.append({"code": "paid", "done": bool(o.paid_at) or o.payment_status in
                      Order.PAID_PAYMENT_STATUSES, "at": _iso(o.paid_at)})
    supplier_parts = [p for p in snap.parts if p.route != Route.OWN_STOCK]
    if supplier_parts:
        ordered = [p for p in supplier_parts if p.ordered_at or p.status not in
                   {PartStatus.TO_ORDER, PartStatus.PROBLEM}]
        steps.append({
            "code": "ordered_from_partner",
            "done": len(ordered) == len(supplier_parts),
            "at": _iso(max((p.ordered_at for p in ordered if p.ordered_at), default=None)),
        })
    local_parts = [p for p in snap.parts if p.route == Route.VIA_LOCAL]
    if local_parts:
        got = [p for p in local_parts if p.status in {PartStatus.IN_WAREHOUSE, PartStatus.SHIPPED}]
        steps.append({
            "code": "in_warehouse",
            "done": len(got) == len(local_parts),
            "at": _iso(max((p.received_at for p in got if p.received_at), default=None)),
        })
    dispatched = [s for s in snap.shipments if s.status in DISPATCHED]
    full = snap.fully_dispatched() or stage in {"delivered", "at_pickup_point"}
    steps.append({
        "code": "shipped" if full or not dispatched else "partially_shipped",
        "done": full,
        "at": _iso(max((s.dispatched_at for s in dispatched if s.dispatched_at), default=None)),
    })
    steps.append({"code": "delivered", "done": stage == "delivered", "at": _iso(o.delivered_at)})
    return steps


# ---------------------------------------------------------------- laiškai

def _order_url(order: Order) -> str:
    from notifications.emails.urls import storefront_url

    return storefront_url(f"/paskyra/uzsakymai/{order.id}", order.customer_language,
                          getattr(order, "shop", None))


def _send(order: Order, template_key: str, context: dict) -> None:
    to_email = (getattr(order.user, "email", "") or "").strip()
    if not to_email:
        return
    from notifications.services import send_templated_email

    try:
        res = send_templated_email(
            template_key=template_key,
            to_email=to_email,
            language_code=order.customer_language,
            shop=getattr(order, "shop", None),
            context={"order": order, "summary": None, "order_url": _order_url(order),
                     **context},
        )
        OrderEvent.objects.create(
            order=order, kind=OrderEvent.Kind.NOTE, name="customer_email",
            actor_label="system",
            payload={"template": template_key, "ok": res.ok, "outbound_id": res.outbound_id,
                     **{k: v for k, v in context.items() if k in {"shipment_id", "eta_date"}}},
        )
    except Exception:
        log.exception("customer email %s failed for order %s", template_key, order.id)


def schedule_shipment_notifications(shipment: Shipment) -> None:
    if shipment.kind != Shipment.Kind.OUTBOUND or shipment.status not in DISPATCHED:
        return
    sid = shipment.id
    transaction.on_commit(lambda: notify_shipment(sid))


def notify_shipment(shipment_id: int) -> None:
    """Pirmą kartą išvykus – „išsiųsta“, atvykus – „atvyko / laukia paštomate“.
    Kiekvienas laiškas siunčiamas vieną kartą (atominis žymos užėmimas)."""
    s = Shipment.objects.select_related("order", "order__user", "order__shop").filter(
        id=shipment_id).first()
    if s is None or s.status not in DISPATCHED:
        return
    order = s.order
    now = timezone.now()
    arrived = s.status in ARRIVED
    first_dispatch = bool(Shipment.objects.filter(id=s.id, dispatched_at__isnull=True)
                          .update(dispatched_at=now))
    first_arrival = arrived and bool(
        Shipment.objects.filter(id=s.id, arrived_at__isnull=True).update(arrived_at=now))
    if order.status == Order.Status.CANCELLED:
        return
    from notifications.plunk import emit_order

    if first_dispatch:
        emit_order(order.id, "shipped")
    if s.status == Shipment.Status.DELIVERED:
        emit_order(order.id, "delivered")

    order = (Order.objects.filter(id=order.id).select_related("user", "shop")
             .prefetch_related("lines__variant__product", "lines__inventory_allocations",
                               "fulfillment_parts", "shipments__lines").first())
    snap = _Snapshot(order)
    current = next((x for x in snap.shipments if x.id == s.id), s)
    names = {ln.id: ln.name for ln in snap.lines}
    items = "\n".join(f"- {names[lid]} × {qty}"
                      for lid, qty in snap.carried_qty(current).items() if lid in names)
    ctx = {
        "shipment_id": s.id,
        "tracking_number": s.tracking_number or "",
        "carrier": _carrier_name(s.carrier_code),
        "items": items,
        "shipment_items": [{"name": names[lid], "qty": qty}
                           for lid, qty in snap.carried_qty(current).items() if lid in names],
        "is_partial": not snap.fully_dispatched(),
        "pickup_point_name": s.pickup_point_name or order.pickup_point_name or "",
    }
    if first_arrival:
        _send(order, "order_arrived",
              {**ctx, "at_pickup_point": s.status == Shipment.Status.AT_PICKUP_POINT})
    elif first_dispatch:
        _send(order, "order_shipped", ctx)


def schedule_delay_check(order: Order) -> None:
    if order.delay_notified_at or order.status != Order.Status.PROCESSING:
        return
    oid = order.id
    transaction.on_commit(lambda: notify_delay(oid))


def notify_delay(order_id: int, *, today: date | None = None) -> bool:
    order = (Order.objects.filter(id=order_id, delay_notified_at__isnull=True)
             .select_related("user", "shop")
             .prefetch_related("lines__variant__product", "lines__inventory_allocations",
                               "fulfillment_parts", "shipments__lines").first())
    if order is None:
        return False
    delayed, eta = delay_info(_Snapshot(order), today=today)
    if not delayed:
        return False
    if not Order.objects.filter(id=order.id, delay_notified_at__isnull=True).update(
            delay_notified_at=timezone.now()):
        return False
    _send(order, "order_delayed", {"eta_date": eta.isoformat() if eta else ""})
    return True


def notify_delays(*, today: date | None = None) -> int:
    """Kasdien: užsakymai, kurių pažadėta data artėja, o prekių dar nėra."""
    today = today or timezone.localdate()
    ids = (Order.objects.filter(
        status=Order.Status.PROCESSING, delay_notified_at__isnull=True,
        delivery_max_date__isnull=False,
        delivery_max_date__lt=today + timedelta(days=_shipping_days() + 1),
        fulfillment_status__in=[Order.FulfillmentStatus.TO_ORDER,
                                Order.FulfillmentStatus.AWAITING_SUPPLIER,
                                Order.FulfillmentStatus.PROBLEM],
    ).values_list("id", flat=True))
    return sum(1 for oid in list(ids) if notify_delay(oid, today=today))
