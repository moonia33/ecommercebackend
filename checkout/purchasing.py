"""Užsakymai tiekėjams (PurchaseOrder): „Reikia užsakyti“ poreikis, PO
kūrimas, pažymėjimas užsakytu, atšaukimas ir prekių priėmimas.

Priimtos prekės pirmiausia skiriamos laukiantiems klientų užsakymams
(seniausiai apmokėtas – pirmas), perteklius pajamuojamas į vietinį sandėlį.
Kiekiai nustatomi ranka – pagal tiekėjo pakuotę (trade_pack_qty) neapvalinama.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from urllib.parse import quote

from django.db import transaction
from django.db.models import F, Prefetch
from django.utils import timezone

from catalog.models import InventoryAdjustment, InventoryItem, Variant, Warehouse
from checkout import fulfillment as ff
from checkout.models import (
    FulfillmentPart,
    Order,
    OrderLine,
    PurchaseOrder,
    PurchaseOrderDemand,
    PurchaseOrderLine,
)

POStatus = PurchaseOrder.Status
PartStatus = FulfillmentPart.Status

# Apmokėti arba mokės atsiimdami – tik tokius užsakymus perkame iš tiekėjo.
DEMAND_PAYMENT_STATUSES = (
    Order.PaymentStatus.PAID,
    Order.PaymentStatus.PARTIALLY_REFUNDED,
    Order.PaymentStatus.COD,
)
# PO, kurių dar nepriimti vienetai dengia klientų poreikį.
COVERING_STATUSES = (POStatus.DRAFT, POStatus.ORDERED, POStatus.PARTIALLY_RECEIVED)
SENT_STATUSES = (POStatus.ORDERED, POStatus.PARTIALLY_RECEIVED)
RECEIVABLE_PART_STATUSES = {PartStatus.TO_ORDER, PartStatus.ORDERED,
                            PartStatus.PARTIALLY_RECEIVED, PartStatus.PROBLEM}


class PurchasingError(ValueError):
    pass


# ---------------------------------------------------------------- helpers

def supplier_search_url(warehouse: Warehouse | None, code: str) -> str:
    template = (getattr(warehouse, "supplier_search_url", "") or "").strip()
    code = (code or "").strip()
    if not template or not code or "{code}" not in template:
        return ""
    return template.replace("{code}", quote(code, safe=""))


def order_code(variant: Variant | None, fallback_sku: str = "") -> str:
    """Kodas, pagal kurį prekė ieškoma / užsakoma pas tiekėją."""
    return (getattr(variant, "supplier_code", "") or "").strip() or (fallback_sku or "")


def copy_text(rows: list[tuple[str, int]]) -> str:
    """„Kopijuoti visus“: kodas<TAB>kiekis kiekvienoje eilutėje."""
    return "\n".join(f"{code}\t{int(qty)}" for code, qty in rows if code and int(qty) > 0)


def is_overdue(po: PurchaseOrder, *, today: date | None = None) -> bool:
    if po.status not in SENT_STATUSES or not po.expected_date:
        return False
    return po.expected_date < (today or timezone.localdate())


def _pending(d: PurchaseOrderDemand) -> int:
    return max(0, int(d.qty) - int(d.qty_received))


def _paid_key(line: OrderLine):
    order = line.order
    return (order.paid_at or order.created_at, order.id, line.id)


def default_unit_cost(variant: Variant, warehouse: Warehouse) -> Decimal | None:
    item = InventoryItem.objects.filter(variant=variant, warehouse=warehouse).only("cost_eur").first()
    if item is not None and item.cost_eur is not None:
        return item.cost_eur
    return variant.cost_eur


def _demand_lines_qs():
    return (
        OrderLine.objects
        .filter(
            fulfillment_part__status=PartStatus.TO_ORDER,
            fulfillment_part__route__in=ff.SUPPLIER_ROUTES,
            order__payment_status__in=DEMAND_PAYMENT_STATUSES,
        )
        .exclude(order__status__in=[Order.Status.CANCELLED, Order.Status.COMPLETED])
        .select_related("order", "variant", "fulfillment_part__warehouse")
        .prefetch_related(Prefetch(
            "purchase_demands",
            queryset=PurchaseOrderDemand.objects.filter(
                po_line__purchase_order__status__in=COVERING_STATUSES),
        ))
    )


def outstanding_qty(line: OrderLine) -> int:
    """Kiek eilutės vienetų dar niekas neužsakė (ne PO, negauta)."""
    covered = sum(_pending(d) for d in line.purchase_demands.all())
    return max(0, int(line.qty) - int(line.qty_received) - covered)


@dataclass
class DemandEntry:
    line: OrderLine
    qty: int


@dataclass
class DemandItem:
    variant: Variant | None
    sku: str
    name: str
    qty: int = 0
    entries: list[DemandEntry] = field(default_factory=list)


@dataclass
class DemandGroup:
    warehouse: Warehouse | None
    items: list[DemandItem] = field(default_factory=list)


def to_order_demand(*, warehouse_id: int | None = None) -> list[DemandGroup]:
    """„Reikia užsakyti“: neužsakyti klientų poreikiai pagal tiekėją ir prekę."""
    qs = _demand_lines_qs()
    if warehouse_id is not None:
        qs = qs.filter(fulfillment_part__warehouse_id=warehouse_id)
    groups: dict[int | None, DemandGroup] = {}
    items: dict[tuple, DemandItem] = {}
    for line in sorted(qs, key=_paid_key):
        qty = outstanding_qty(line)
        if qty <= 0:
            continue
        wh = line.fulfillment_part.warehouse
        wh_id = wh.id if wh else None
        group = groups.get(wh_id)
        if group is None:
            group = groups[wh_id] = DemandGroup(warehouse=wh)
        key = (wh_id, line.variant_id or f"sku:{line.sku}")
        item = items.get(key)
        if item is None:
            item = items[key] = DemandItem(
                variant=line.variant, sku=line.sku or "", name=line.name or "")
            group.items.append(item)
        item.qty += qty
        item.entries.append(DemandEntry(line=line, qty=qty))
    for group in groups.values():
        group.items.sort(key=lambda i: i.sku)
    return sorted(groups.values(), key=lambda g: (
        g.warehouse is None,
        getattr(g.warehouse, "sort_order", 0),
        getattr(g.warehouse, "code", ""),
    ))


def _link_demand(po_line: PurchaseOrderLine, *, warehouse: Warehouse, limit: int) -> None:
    """Priskiria PO eilutę seniausiems neužsakytiems poreikiams (iki limit)."""
    # Užrakinam eilutes: du lygiagretūs juodraščiai negali paimti tų pačių vienetų.
    lines = (_demand_lines_qs()
             .filter(fulfillment_part__warehouse=warehouse, variant=po_line.variant)
             .select_for_update(of=("self",)).order_by("id"))
    already = sum(int(d.qty) for d in po_line.demands.all())
    remaining = max(0, int(limit) - already)
    for line in sorted(lines, key=_paid_key):
        if remaining <= 0:
            break
        take = min(outstanding_qty(line), remaining)
        if take <= 0:
            continue
        demand, created = PurchaseOrderDemand.objects.get_or_create(
            po_line=po_line, order_line=line, defaults={"qty": take})
        if not created:
            demand.qty = int(demand.qty) + take
            demand.save(update_fields=["qty"])
        remaining -= take


def _trim_demand(po_line: PurchaseOrderLine) -> None:
    """Sumažinus kiekį – atlaisvina naujausių užsakymų poreikį."""
    demands = sorted(po_line.demands.select_related("order_line__order"),
                     key=lambda d: _paid_key(d.order_line), reverse=True)
    excess = sum(int(d.qty) for d in demands) - int(po_line.qty_ordered)
    for d in demands:
        if excess <= 0:
            break
        removable = min(excess, _pending(d))
        if removable <= 0:
            continue
        d.qty = int(d.qty) - removable
        excess -= removable
        if d.qty <= 0:
            d.delete()
        else:
            d.save(update_fields=["qty"])


def _lock(po: PurchaseOrder) -> PurchaseOrder:
    return PurchaseOrder.objects.select_for_update().select_related("warehouse").get(id=po.id)


def _linked_parts(po: PurchaseOrder) -> list[FulfillmentPart]:
    part_ids = set(
        PurchaseOrderDemand.objects
        .filter(po_line__purchase_order=po, order_line__fulfillment_part__isnull=False)
        .values_list("order_line__fulfillment_part_id", flat=True)
    )
    return list(
        FulfillmentPart.objects.select_for_update(of=("self",))
        .select_related("order", "warehouse")
        .filter(id__in=part_ids)
        .order_by("id")
    )


def _uncovered_by_sent(part: FulfillmentPart) -> int:
    """Kiek dalies vienetų nedengia išsiųsti (ordered) PO ir dar negauta."""
    total = 0
    for line in part.lines.prefetch_related(Prefetch(
            "purchase_demands",
            queryset=PurchaseOrderDemand.objects.filter(
                po_line__purchase_order__status__in=SENT_STATUSES))):
        covered = sum(_pending(d) for d in line.purchase_demands.all())
        total += max(0, int(line.qty) - int(line.qty_received) - covered)
    return total


def _sync_parts_ordered(po: PurchaseOrder, *, user=None) -> None:
    for part in _linked_parts(po):
        if part.status != PartStatus.TO_ORDER or _uncovered_by_sent(part) > 0:
            continue
        ff.mark_ordered(part, user=user,
                        supplier_reference=po.supplier_reference or po.number,
                        expected_date=po.expected_date,
                        note=f"PO {po.number}")


def _check_editable(po: PurchaseOrder) -> None:
    if po.status not in (POStatus.DRAFT, POStatus.ORDERED, POStatus.PARTIALLY_RECEIVED):
        raise PurchasingError(f"Purchase order is {po.status}")


# ---------------------------------------------------------------- PO CRUD

@dataclass
class LineInput:
    variant_id: int
    qty: int | None = None
    unit_cost_eur: Decimal | None = None


@transaction.atomic
def create_purchase_order(*, warehouse: Warehouse, lines: list[LineInput] | None = None,
                          user=None, link_demand: bool = True, supplier_reference: str = "",
                          expected_date: date | None = None, notes: str = "") -> PurchaseOrder:
    """lines=None – visas tiekėjo „Reikia užsakyti“ poreikis. qty=None –
    reikalingas kiekis; kitaip kiekis ranka (perteklius – atsargoms)."""
    if warehouse.effective_fulfillment_route not in ff.SUPPLIER_ROUTES:
        raise PurchasingError("Warehouse is not a supplier warehouse")
    needed: dict[int, int] = {}
    for group in to_order_demand(warehouse_id=warehouse.id):
        for item in group.items:
            if item.variant is not None:
                needed[item.variant.id] = needed.get(item.variant.id, 0) + item.qty
    if lines is None:
        lines = [LineInput(variant_id=vid) for vid in sorted(needed)]
    merged: dict[int, LineInput] = {}
    for li in lines:
        vid = int(li.variant_id)
        qty = needed.get(vid, 0) if li.qty is None else int(li.qty)
        if qty < 0:
            raise PurchasingError("qty must be >= 0")
        if vid in merged:
            merged[vid].qty = int(merged[vid].qty or 0) + qty
        else:
            merged[vid] = LineInput(variant_id=vid, qty=qty, unit_cost_eur=li.unit_cost_eur)
    merged = {vid: li for vid, li in merged.items() if int(li.qty or 0) > 0}
    if not merged:
        raise PurchasingError("Nothing to order")
    variants = {v.id: v for v in Variant.objects.select_related("product").filter(id__in=merged)}
    missing = sorted(set(merged) - set(variants))
    if missing:
        raise PurchasingError(f"Variant not found: {missing[0]}")

    po = _new_po(warehouse, user=user, supplier_reference=supplier_reference,
                 expected_date=expected_date, notes=notes)
    for vid, li in merged.items():
        _add_line(po, variants[vid], qty=int(li.qty), unit_cost_eur=li.unit_cost_eur,
                  link_demand=link_demand)
    return po


def _new_po(warehouse: Warehouse, *, user=None, supplier_reference: str = "",
            expected_date: date | None = None, notes: str = "") -> PurchaseOrder:
    po = PurchaseOrder.objects.create(
        warehouse=warehouse, created_by=user if getattr(user, "is_authenticated", False) else None,
        supplier_reference=(supplier_reference or "").strip()[:120],
        expected_date=expected_date, notes=notes or "")
    po.number = f"PO-{po.created_at:%Y}-{po.id:05d}"
    po.save(update_fields=["number"])
    return po


# ---------------------------------------------------------------- supplier cart
#
# Tiekėjo krepšelis = atviras PO juodraštis su klientų poreikiu. Prekės į jį
# dedamos per kelias dienas (iš užsakymo kortelės ar „Reikia užsakyti“), o
# paleidus (mark_ordered) visi susiję klientų užsakymai tampa „Užsakyta“.

def open_cart(warehouse: Warehouse) -> PurchaseOrder | None:
    return (PurchaseOrder.objects
            .filter(warehouse=warehouse, status=POStatus.DRAFT, lines__demands__isnull=False)
            .distinct().order_by("-created_at", "-id").first())


@transaction.atomic
def add_to_cart(*, warehouse: Warehouse, order_line_ids: list[int] | None = None,
                variant_ids: list[int] | None = None, user=None) -> PurchaseOrder:
    """Neužsakytus klientų poreikius deda į tiekėjo krepšelį (sukuria, jei nėra)."""
    if warehouse.effective_fulfillment_route not in ff.SUPPLIER_ROUTES:
        raise PurchasingError("Warehouse is not a supplier warehouse")
    # Vienas krepšelis tiekėjui: lygiagretūs dėjimai eina paeiliui.
    Warehouse.objects.select_for_update().get(id=warehouse.id)
    qs = _demand_lines_qs().filter(fulfillment_part__warehouse=warehouse, variant__isnull=False)
    if order_line_ids is not None:
        qs = qs.filter(id__in=order_line_ids)
    if variant_ids is not None:
        qs = qs.filter(variant_id__in=variant_ids)
    wanted: dict[int, list[tuple[OrderLine, int]]] = defaultdict(list)
    for line in sorted(qs.select_for_update(of=("self",)), key=_paid_key):
        qty = outstanding_qty(line)
        if qty > 0:
            wanted[line.variant_id].append((line, qty))
    if not wanted:
        raise PurchasingError("Nėra ką dėti į krepšelį: prekės jau užsakytos arba "
                              "užsakymas neapmokėtas.")
    po = open_cart(warehouse)
    po = _lock(po) if po is not None else _new_po(warehouse, user=user)
    variants = {v.id: v for v in Variant.objects.select_related("product").filter(id__in=wanted)}
    for vid, entries in wanted.items():
        add = sum(q for _, q in entries)
        po_line = PurchaseOrderLine.objects.select_for_update().filter(
            purchase_order=po, variant_id=vid).first()
        if po_line is None:
            po_line = _add_line(po, variants[vid], qty=add, unit_cost_eur=None, link_demand=False)
        else:
            po_line.qty_ordered = int(po_line.qty_ordered) + add
            po_line.save(update_fields=["qty_ordered"])
        for line, qty in entries:
            demand, created = PurchaseOrderDemand.objects.get_or_create(
                po_line=po_line, order_line=line, defaults={"qty": qty})
            if not created:
                demand.qty = int(demand.qty) + qty
                demand.save(update_fields=["qty"])
    po.save(update_fields=["updated_at"])
    return po


@dataclass
class PartCoverage:
    uncovered: int
    cart: PurchaseOrder | None
    purchase_orders: list[PurchaseOrder]
    # Neuždengti vienetai, kuriuos galima dėti į krepšelį (yra tiekėjas ir variantas).
    cartable: int = 0


def part_coverage(part: FulfillmentPart) -> PartCoverage:
    """Kiek dalies vienetų dar neįtraukta į jokį PO ir kuriuose PO ji yra."""
    demands = (PurchaseOrderDemand.objects
               .filter(order_line__fulfillment_part=part,
                       po_line__purchase_order__status__in=COVERING_STATUSES)
               .select_related("po_line__purchase_order"))
    covered: dict[int, int] = defaultdict(int)
    pos: dict[int, PurchaseOrder] = {}
    for d in demands:
        covered[d.order_line_id] += _pending(d)
        pos[d.po_line.purchase_order_id] = d.po_line.purchase_order
    uncovered = cartable = 0
    for ln in part.lines.all():
        left = max(0, int(ln.qty) - int(ln.qty_received) - covered[ln.id])
        uncovered += left
        if part.warehouse_id and ln.variant_id:
            cartable += left
    ordered = sorted(pos.values(), key=lambda p: p.id)
    cart = next((p for p in ordered if p.status == POStatus.DRAFT), None)
    return PartCoverage(uncovered=uncovered, cart=cart, purchase_orders=ordered,
                        cartable=cartable)


def sync_part_from_sent_po(part: FulfillmentPart, *, user=None) -> None:
    """Dalis „Reikia užsakyti“, kurią visą jau dengia išsiųstas PO (pvz. PO paleistas,
    kol dalis buvo „Problema“) – pažymima užsakyta pagal tą PO."""
    if part.status != PartStatus.TO_ORDER or part.route not in ff.SUPPLIER_ROUTES:
        return
    po = (PurchaseOrder.objects
          .filter(status__in=SENT_STATUSES, lines__demands__order_line__fulfillment_part=part,
                  lines__demands__qty__gt=F("lines__demands__qty_received"))
          .order_by("-id").first())
    if po is None or _uncovered_by_sent(part) > 0:
        return
    if po.expected_date is None and part.expected_date is not None:
        part.expected_date = None
        part.save(update_fields=["expected_date"])
    ff.mark_ordered(part, user=user, supplier_reference=po.supplier_reference or po.number,
                    expected_date=po.expected_date, note=f"PO {po.number}")


def _add_line(po: PurchaseOrder, variant: Variant, *, qty: int, unit_cost_eur: Decimal | None,
              link_demand: bool) -> PurchaseOrderLine:
    line = PurchaseOrderLine.objects.create(
        purchase_order=po, variant=variant, sku=variant.sku or "",
        name=(getattr(variant.product, "name", "") or variant.name or "")[:255],
        supplier_code=(variant.supplier_code or "")[:128],
        qty_ordered=int(qty),
        unit_cost_eur=unit_cost_eur if unit_cost_eur is not None
        else default_unit_cost(variant, po.warehouse),
    )
    if link_demand:
        _link_demand(line, warehouse=po.warehouse, limit=int(qty))
    return line


@transaction.atomic
def add_line(po: PurchaseOrder, *, variant_id: int, qty: int,
             unit_cost_eur: Decimal | None = None, user=None) -> PurchaseOrder:
    po = _lock(po)
    _check_editable(po)
    if int(qty) <= 0:
        raise PurchasingError("qty must be > 0")
    variant = Variant.objects.select_related("product").filter(id=variant_id).first()
    if variant is None:
        raise PurchasingError("Variant not found")
    existing = po.lines.filter(variant=variant).first()
    if existing is not None:
        return update_line(po, existing, qty=int(existing.qty_ordered) + int(qty), user=user)
    _add_line(po, variant, qty=int(qty), unit_cost_eur=unit_cost_eur,
              link_demand=not _is_stock_only(po))
    if po.status in SENT_STATUSES:
        _refresh_status(po)
        _sync_parts_ordered(po, user=user)
    return po


def _is_stock_only(po: PurchaseOrder) -> bool:
    """PO atsargoms (sukurtas be klientų poreikio) – nauji kiekiai lieka sandėliui."""
    return (po.lines.exists()
            and not PurchaseOrderDemand.objects.filter(po_line__purchase_order=po).exists())


@transaction.atomic
def update_line(po: PurchaseOrder, line: PurchaseOrderLine, *, qty: int | None = None,
                unit_cost_eur: Decimal | None = None, clear_unit_cost: bool = False,
                user=None) -> PurchaseOrder:
    po = _lock(po)
    _check_editable(po)
    line = PurchaseOrderLine.objects.select_for_update().get(id=line.id, purchase_order=po)
    fields: list[str] = []
    grew = False
    links_demand = line.demands.exists()
    if qty is not None:
        qty = int(qty)
        if qty < int(line.qty_received):
            raise PurchasingError(f"qty {qty} < already received {line.qty_received}")
        grew = qty > int(line.qty_ordered)
        line.qty_ordered = qty
        fields.append("qty_ordered")
    if clear_unit_cost:
        line.unit_cost_eur = None
        fields.append("unit_cost_eur")
    elif unit_cost_eur is not None:
        if unit_cost_eur < 0:
            raise PurchasingError("unit_cost_eur must be >= 0")
        line.unit_cost_eur = unit_cost_eur
        fields.append("unit_cost_eur")
    if not fields:
        raise PurchasingError("No fields to update")
    if qty == 0 and int(line.qty_received) == 0:
        released = _released_parts(line)
        line.delete()
        _reset_uncovered(released, po=po, user=user)
    else:
        line.save(update_fields=fields)
        if qty is not None:
            released = _released_parts(line)
            _trim_demand(line)
            if grew and links_demand:
                _link_demand(line, warehouse=po.warehouse, limit=qty)
            _reset_uncovered(released, po=po, user=user)
    if po.status in SENT_STATUSES:
        _refresh_status(po)
        _sync_parts_ordered(po, user=user)
    return po


def _released_parts(line: PurchaseOrderLine) -> list[int]:
    return list(line.demands.exclude(order_line__fulfillment_part__isnull=True)
                .values_list("order_line__fulfillment_part_id", flat=True))


def _reset_uncovered(part_ids: list[int], *, po: PurchaseOrder, user=None) -> None:
    """Dalys, kurios buvo „Užsakyta“ dėl šio PO, bet nebėra padengtos."""
    if po.status not in SENT_STATUSES or not part_ids:
        return
    parts = (FulfillmentPart.objects.select_for_update(of=("self",))
             .select_related("order", "warehouse").filter(id__in=set(part_ids)).order_by("id"))
    for part in parts:
        # Ir dalinai gautos: likę vienetai grįžta į „Reikia užsakyti“.
        if part.status not in {PartStatus.ORDERED, PartStatus.PARTIALLY_RECEIVED}:
            continue
        if _uncovered_by_sent(part) == 0:
            continue
        ff.reset_to_order(part, user=user, reason=f"PO {po.number}")


@transaction.atomic
def update_purchase_order(po: PurchaseOrder, *, user=None, supplier_reference: str | None = None,
                          expected_date: date | None = None, clear_expected_date: bool = False,
                          notes: str | None = None) -> PurchaseOrder:
    po = _lock(po)
    fields: list[str] = []
    if supplier_reference is not None:
        po.supplier_reference = supplier_reference.strip()[:120]
        fields.append("supplier_reference")
    if clear_expected_date:
        po.expected_date = None
        fields.append("expected_date")
    elif expected_date is not None:
        po.expected_date = expected_date
        fields.append("expected_date")
    if notes is not None:
        po.notes = notes
        fields.append("notes")
    if not fields:
        raise PurchasingError("No fields to update")
    po.save(update_fields=[*fields, "updated_at"])
    # Tiekėjo nr. ir laukiama data matomi užsakymo dalyse (kliento ETA).
    if po.status in SENT_STATUSES and ("supplier_reference" in fields or "expected_date" in fields):
        for part in _linked_parts(po):
            if part.status not in {PartStatus.ORDERED, PartStatus.PARTIALLY_RECEIVED}:
                continue
            ff.update_details(
                part, user=user,
                supplier_reference=(po.supplier_reference or po.number)
                if "supplier_reference" in fields else None,
                expected_date=po.expected_date if "expected_date" in fields else None,
                clear_expected_date=clear_expected_date,
            )
    return po


@transaction.atomic
def mark_ordered(po: PurchaseOrder, *, user=None, supplier_reference: str | None = None,
                 expected_date: date | None = None) -> PurchaseOrder:
    po = _lock(po)
    if po.status != POStatus.DRAFT:
        raise PurchasingError(f"Cannot mark ordered from status {po.status}")
    if not po.lines.filter(qty_ordered__gt=0).exists():
        raise PurchasingError("Purchase order has no lines")
    fields = ["status", "ordered_at", "updated_at"]
    if supplier_reference is not None:
        po.supplier_reference = supplier_reference.strip()[:120]
        fields.append("supplier_reference")
    if expected_date is not None:
        po.expected_date = expected_date
        fields.append("expected_date")
    po.status = POStatus.ORDERED
    po.ordered_at = timezone.now()
    po.save(update_fields=fields)
    _sync_parts_ordered(po, user=user)
    return po


@transaction.atomic
def cancel(po: PurchaseOrder, *, user=None) -> PurchaseOrder:
    po = _lock(po)
    if po.status not in (POStatus.DRAFT, POStatus.ORDERED):
        raise PurchasingError(f"Cannot cancel from status {po.status}")
    if po.lines.filter(qty_received__gt=0).exists():
        raise PurchasingError("Cannot cancel: goods already received")
    was_sent = po.status in SENT_STATUSES
    parts = _linked_parts(po) if was_sent else []
    po.status = POStatus.CANCELLED
    po.cancelled_at = timezone.now()
    po.save(update_fields=["status", "cancelled_at", "updated_at"])
    for part in parts:
        if part.status == PartStatus.ORDERED and _uncovered_by_sent(part) > 0 and not any(
                int(ln.qty_received) for ln in part.lines.all()):
            ff.reset_to_order(part, user=user, reason=f"PO {po.number} cancelled")
    return po


def _refresh_status(po: PurchaseOrder) -> None:
    lines = list(po.lines.all())
    if po.status not in SENT_STATUSES or not lines:
        return
    got = sum(int(ln.qty_received) for ln in lines)
    if all(int(ln.qty_received) >= int(ln.qty_ordered) for ln in lines):
        new = POStatus.RECEIVED
    elif got > 0:
        new = POStatus.PARTIALLY_RECEIVED
    else:
        new = POStatus.ORDERED
    if new != po.status:
        po.status = new
        fields = ["status", "updated_at"]
        if new == POStatus.RECEIVED:
            po.received_at = timezone.now()
            fields.append("received_at")
        po.save(update_fields=fields)


# ---------------------------------------------------------------- receiving

def default_receive_warehouse() -> Warehouse | None:
    """Vienintelis aktyvus vietinis sandėlis; kai jų keli – reikia nurodyti."""
    local = list(Warehouse.objects.filter(kind=Warehouse.Kind.LOCAL, is_active=True)[:2])
    return local[0] if len(local) == 1 else None


@dataclass
class ReceiptResult:
    allocated: list[dict] = field(default_factory=list)   # {order_id, order_line_id, sku, qty}
    to_stock: list[dict] = field(default_factory=list)    # {sku, qty, warehouse_code}


@transaction.atomic
def receive(po: PurchaseOrder, *, quantities: dict[int, int], user=None,
            receive_warehouse: Warehouse | None = None, note: str = "") -> tuple[PurchaseOrder, ReceiptResult]:
    """quantities = {po_line_id: atvyko dabar}. Daugiau nei užsakyta – leidžiama
    (perteklius į sandėlį)."""
    po = _lock(po)
    if po.status == POStatus.DRAFT:
        po = mark_ordered(po, user=user)
    if po.status not in SENT_STATUSES:
        raise PurchasingError(f"Cannot receive in status {po.status}")
    target = receive_warehouse or default_receive_warehouse()
    if target is None:
        raise PurchasingError("receive_warehouse_id is required (several local warehouses)")
    if target.kind != Warehouse.Kind.LOCAL:
        raise PurchasingError("Receive warehouse must be a local warehouse")

    lines = {ln.id: ln for ln in PurchaseOrderLine.objects.select_for_update()
             .select_related("variant").filter(purchase_order=po)}
    clean: dict[int, int] = {}
    for lid, qty in (quantities or {}).items():
        line = lines.get(int(lid))
        if line is None:
            raise PurchasingError(f"Line {lid} does not belong to this purchase order")
        if int(qty) < 0:
            raise PurchasingError("qty must be >= 0")
        if int(qty):
            clean[line.id] = clean.get(line.id, 0) + int(qty)
    if not clean:
        raise PurchasingError("Nothing to receive")

    result = ReceiptResult()
    per_part: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    parts: dict[int, FulfillmentPart] = {}
    demands_to_save: list[PurchaseOrderDemand] = []
    for lid, qty in clean.items():
        line = lines[lid]
        line.qty_received = int(line.qty_received) + qty
        remaining = qty
        demands = sorted(
            line.demands.select_related("order_line__order", "order_line__fulfillment_part"),
            key=lambda d: _paid_key(d.order_line))
        for d in demands:
            if remaining <= 0:
                break
            ol = d.order_line
            part = ol.fulfillment_part
            if (part is None or part.route != Warehouse.FulfillmentRoute.VIA_LOCAL
                    or part.status not in RECEIVABLE_PART_STATUSES
                    or ol.order.status == Order.Status.CANCELLED):
                continue
            already = per_part[part.id][ol.id]
            take = min(remaining, _pending(d),
                       int(ol.qty) - int(ol.qty_received) - already)
            if take <= 0:
                continue
            per_part[part.id][ol.id] += take
            parts.setdefault(part.id, part)
            d.qty_received = int(d.qty_received) + take
            demands_to_save.append(d)
            remaining -= take
            result.allocated.append({"order_id": ol.order_id, "order_line_id": ol.id,
                                     "sku": line.sku, "qty": take})
        if remaining > 0:
            _post_to_stock(line, qty=remaining, warehouse=target, po=po, user=user)
            result.to_stock.append({"sku": line.sku, "qty": remaining,
                                    "warehouse_code": target.code})
    PurchaseOrderLine.objects.bulk_update([lines[i] for i in clean], ["qty_received"])
    if demands_to_save:
        PurchaseOrderDemand.objects.bulk_update(demands_to_save, ["qty_received"])

    if parts:
        list(Order.objects.select_for_update().filter(
            id__in={p.order_id for p in parts.values()}).order_by("id").values_list("id", flat=True))
        locked = {p.id: p for p in FulfillmentPart.objects.select_for_update(of=("self",))
                  .select_related("order", "warehouse").filter(id__in=parts).order_by("id")}
        for pid, qtys in per_part.items():
            part = locked[pid]
            was_to_order = part.status == PartStatus.TO_ORDER
            ff.receive(part, user=user, quantities=dict(qtys),
                       note=f"PO {po.number}" + (f": {note}" if note else ""))
            # Likę vienetai niekur neužsakyti – dalis lieka „Reikia užsakyti“.
            if (was_to_order and part.status == PartStatus.PARTIALLY_RECEIVED
                    and _uncovered_by_sent(part) > 0):
                ff.reset_to_order(part, user=user, reason=f"PO {po.number}: partial cover")
    _refresh_status(po)
    return po, result


def _post_to_stock(line: PurchaseOrderLine, *, qty: int, warehouse: Warehouse,
                   po: PurchaseOrder, user=None) -> None:
    item, _ = InventoryItem.objects.select_for_update().get_or_create(
        variant=line.variant, warehouse=warehouse,
        defaults={"qty_on_hand": 0, "cost_eur": line.unit_cost_eur})
    before = int(item.qty_on_hand)
    item.qty_on_hand = before + int(qty)
    item.save(update_fields=["qty_on_hand", "updated_at"])
    InventoryAdjustment.objects.create(
        inventory_item=item, variant=line.variant, warehouse=warehouse,
        delta=int(qty), qty_before=before, qty_after=int(item.qty_on_hand),
        reason_code=InventoryAdjustment.ReasonCode.PURCHASE_RECEIPT,
        comment=f"{po.number}"[:500],
        user=user if getattr(user, "is_authenticated", False) else None,
    )


def find_line_by_code(po: PurchaseOrder, code: str) -> tuple[PurchaseOrderLine, int] | None:
    """Skeneris: EAN / pakuotės EAN / SKU / tiekėjo kodas → (eilutė, vienetai
    vienam nuskaitymui). Pakuotės EAN = trade_pack_qty vienetų. Kodas, tinkantis
    kelioms eilutėms, – klaida (reikia priimti ranka)."""
    code = (code or "").strip()
    if not code:
        return None
    lines = list(po.lines.select_related("variant"))

    def per_scan(line: PurchaseOrderLine) -> int:
        v = line.variant
        return 1 if v.sold_as_pack else max(1, int(v.trade_pack_qty or 1))

    tiers = (
        lambda ln: (1 if code in {ln.variant.barcode or "", ln.variant.sku or "", ln.sku} else 0),
        lambda ln: (per_scan(ln) if ln.variant.pack_barcode and code == ln.variant.pack_barcode
                    else 0),
        lambda ln: (1 if code in {ln.supplier_code, ln.variant.supplier_code or ""} - {""}
                    else 0),
    )
    for match in tiers:
        found = [(ln, n) for ln in lines if (n := match(ln))]
        if len(found) > 1:
            raise PurchasingError(
                f"Code {code} matches several lines ({', '.join(ln.sku for ln, _ in found)})")
        if found:
            return found[0]
    return None