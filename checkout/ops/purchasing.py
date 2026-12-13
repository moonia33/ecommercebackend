"""Ops API: užsakymai tiekėjams (PO), „Reikia užsakyti“, priėmimas."""
from __future__ import annotations

from checkout import purchasing as pur
from checkout.fulfillment import FulfillmentError
from checkout.models import PurchaseOrder, PurchaseOrderDemand, PurchaseOrderLine

from .shared import *


class OpsDemandOrderOut(Schema):
    order_id: int
    order_line_id: int
    qty: int
    route: str = ""
    paid_at: str = ""


class OpsToOrderItemOut(Schema):
    variant_id: int | None = None
    sku: str = ""
    name: str = ""
    supplier_code: str = ""
    order_code: str = ""
    barcode: str = ""
    trade_pack_qty: int | None = None
    unit_cost_eur: Decimal | None = None
    qty_needed: int
    search_url: str = ""
    orders: list[OpsDemandOrderOut] = []


class OpsToOrderGroupOut(Schema):
    warehouse_id: int | None = None
    warehouse_code: str = ""
    warehouse_name: str = ""
    supplier_search_url: str = ""
    items_count: int = 0
    qty_total: int = 0
    copy_text: str = ""
    # Atviras tiekėjo krepšelis (PO juodraštis), į kurį dedamos prekės.
    cart_po_id: int | None = None
    cart_po_number: str = ""
    cart_lines_count: int = 0
    cart_created_at: str = ""
    items: list[OpsToOrderItemOut] = []


class OpsToOrderOut(Schema):
    groups: list[OpsToOrderGroupOut] = []


class OpsPODemandOut(Schema):
    order_id: int
    order_line_id: int
    qty: int
    qty_received: int


class OpsPOLineOut(Schema):
    id: int
    variant_id: int
    sku: str = ""
    name: str = ""
    supplier_code: str = ""
    order_code: str = ""
    barcode: str = ""
    pack_barcode: str = ""
    trade_pack_qty: int | None = None
    qty_ordered: int
    qty_received: int
    qty_for_orders: int = 0
    qty_for_stock: int = 0
    unit_cost_eur: Decimal | None = None
    search_url: str = ""
    demands: list[OpsPODemandOut] = []


class OpsPOOut(Schema):
    id: int
    number: str = ""
    status: str
    warehouse_id: int
    warehouse_code: str = ""
    warehouse_name: str = ""
    supplier_reference: str = ""
    expected_date: str = ""
    is_overdue: bool = False
    notes: str = ""
    ordered_at: str = ""
    received_at: str = ""
    cancelled_at: str = ""
    created_at: str = ""
    lines_count: int = 0
    qty_ordered: int = 0
    qty_received: int = 0
    total_cost_eur: Decimal | None = None
    order_ids: list[int] = []
    copy_text: str = ""
    lines: list[OpsPOLineOut] = []


class OpsPOListOut(Schema):
    page: int
    page_size: int
    total_count: int
    results: list[OpsPOOut]


class OpsPOLineIn(Schema):
    variant_id: int
    # None = reikalingas klientų užsakymams kiekis.
    qty: int | None = None
    unit_cost_eur: Decimal | None = None


class OpsCartAddIn(Schema):
    warehouse_id: int
    # None = visas tiekėjo neužsakytas poreikis.
    variant_ids: list[int] | None = None
    order_line_ids: list[int] | None = None


class OpsPOCreateIn(Schema):
    warehouse_id: int
    # None = visas tiekėjo „Reikia užsakyti“ poreikis.
    lines: list[OpsPOLineIn] | None = None
    link_demand: bool = True
    supplier_reference: str = ""
    expected_date: date | None = None
    notes: str = ""


class OpsPOUpdateIn(Schema):
    supplier_reference: str | None = None
    expected_date: date | None = None
    clear_expected_date: bool = False
    notes: str | None = None


class OpsPOMarkOrderedIn(Schema):
    supplier_reference: str | None = None
    expected_date: date | None = None


class OpsPOLineAddIn(Schema):
    variant_id: int
    qty: int
    unit_cost_eur: Decimal | None = None


class OpsPOLineUpdateIn(Schema):
    qty: int | None = None
    unit_cost_eur: Decimal | None = None
    clear_unit_cost: bool = False


class OpsPOReceiveLineIn(Schema):
    line_id: int
    qty: int


class OpsPOReceiveIn(Schema):
    lines: list[OpsPOReceiveLineIn]
    receive_warehouse_id: int | None = None
    note: str = ""


class OpsPOScanIn(Schema):
    code: str
    # Nuskaitymų skaičius (pakuotės EAN = trade_pack_qty vnt. vienam).
    qty: int = 1
    receive_warehouse_id: int | None = None


class OpsPOReceiptAllocationOut(Schema):
    order_id: int
    order_line_id: int
    sku: str = ""
    qty: int


class OpsPOReceiptStockOut(Schema):
    sku: str = ""
    qty: int
    warehouse_code: str = ""


class OpsPOReceiptOut(Schema):
    purchase_order: OpsPOOut
    line_id: int | None = None
    qty: int = 0
    allocated: list[OpsPOReceiptAllocationOut] = []
    to_stock: list[OpsPOReceiptStockOut] = []


def _po_qs():
    return PurchaseOrder.objects.select_related("warehouse").prefetch_related(
        Prefetch("lines", queryset=PurchaseOrderLine.objects.select_related("variant")
                 .prefetch_related(Prefetch("demands", queryset=PurchaseOrderDemand.objects.all()))),
    )


def _get_po(po_id: int) -> PurchaseOrder:
    po = _po_qs().filter(id=po_id).first()
    if po is None:
        raise HttpError(404, "Purchase order not found")
    return po


def _serialize_po(po: PurchaseOrder, *, with_lines: bool = True) -> OpsPOOut:
    wh = po.warehouse
    lines_out: list[OpsPOLineOut] = []
    order_ids: set[int] = set()
    copy_rows: list[tuple[str, int]] = []
    total_cost = Decimal("0")
    has_cost = False
    qty_ordered = qty_received = 0
    for ln in po.lines.all():
        v = ln.variant
        demands = list(ln.demands.all())
        for_orders = sum(int(d.qty) for d in demands)
        code = ln.supplier_code or ln.sku
        qty_ordered += int(ln.qty_ordered)
        qty_received += int(ln.qty_received)
        copy_rows.append((code, int(ln.qty_ordered)))
        if ln.unit_cost_eur is not None:
            has_cost = True
            total_cost += ln.unit_cost_eur * int(ln.qty_ordered)
        lines_out.append(OpsPOLineOut(
            id=ln.id, variant_id=ln.variant_id, sku=ln.sku or "", name=ln.name or "",
            supplier_code=ln.supplier_code or "", order_code=code,
            barcode=v.barcode or "", pack_barcode=v.pack_barcode or "",
            trade_pack_qty=v.trade_pack_qty,
            qty_ordered=int(ln.qty_ordered), qty_received=int(ln.qty_received),
            qty_for_orders=for_orders,
            qty_for_stock=max(0, int(ln.qty_ordered) - for_orders),
            unit_cost_eur=ln.unit_cost_eur,
            search_url=pur.supplier_search_url(wh, code),
            demands=[OpsPODemandOut(order_id=0, order_line_id=d.order_line_id,
                                    qty=int(d.qty), qty_received=int(d.qty_received))
                     for d in demands],
        ))
    line_ids = [d.order_line_id for lo in lines_out for d in lo.demands]
    if line_ids:
        order_by_line = dict(OrderLine.objects.filter(id__in=line_ids).values_list("id", "order_id"))
        for lo in lines_out:
            for d in lo.demands:
                d.order_id = int(order_by_line.get(d.order_line_id) or 0)
                if d.order_id:
                    order_ids.add(d.order_id)
    return OpsPOOut(
        id=po.id, number=po.number or "", status=po.status,
        warehouse_id=po.warehouse_id, warehouse_code=wh.code or "", warehouse_name=wh.name or "",
        supplier_reference=po.supplier_reference or "",
        expected_date=po.expected_date.isoformat() if po.expected_date else "",
        is_overdue=pur.is_overdue(po), notes=po.notes or "",
        ordered_at=_to_iso(po.ordered_at), received_at=_to_iso(po.received_at),
        cancelled_at=_to_iso(po.cancelled_at), created_at=_to_iso(po.created_at),
        lines_count=len(lines_out), qty_ordered=qty_ordered, qty_received=qty_received,
        total_cost_eur=total_cost if has_cost else None,
        order_ids=sorted(order_ids), copy_text=pur.copy_text(copy_rows),
        lines=lines_out if with_lines else [],
    )


def _receive_warehouse(warehouse_id: int | None):
    if warehouse_id is None:
        return None
    wh = Warehouse.objects.filter(id=warehouse_id).first()
    if wh is None:
        raise HttpError(404, "Warehouse not found")
    return wh


def _ops(request):
    _ensure_shop_context_if_strict(request)
    return _require_ops_user(request)


@router.get("/purchasing/to-order", response=OpsToOrderOut, auth=_auth)
def ops_purchasing_to_order(request, warehouse_id: int | None = None):
    """„Reikia užsakyti“ pagal tiekėją (sandėlį)."""
    _ops(request)
    groups = []
    for g in pur.to_order_demand(warehouse_id=warehouse_id):
        wh = g.warehouse
        items = []
        for it in g.items:
            v = it.variant
            code = pur.order_code(v, it.sku)
            items.append(OpsToOrderItemOut(
                variant_id=v.id if v else None, sku=it.sku, name=it.name,
                supplier_code=(v.supplier_code if v else "") or "", order_code=code,
                barcode=(v.barcode if v else "") or "",
                trade_pack_qty=v.trade_pack_qty if v else None,
                unit_cost_eur=pur.default_unit_cost(v, wh) if v and wh else None,
                qty_needed=it.qty,
                search_url=pur.supplier_search_url(wh, code),
                orders=[OpsDemandOrderOut(
                    order_id=e.line.order_id, order_line_id=e.line.id, qty=e.qty,
                    route=e.line.fulfillment_part.route,
                    paid_at=_to_iso(e.line.order.paid_at)) for e in it.entries],
            ))
        cart = pur.open_cart(wh) if wh else None
        groups.append(OpsToOrderGroupOut(
            cart_po_id=cart.id if cart else None,
            cart_po_number=(cart.number or "") if cart else "",
            cart_lines_count=cart.lines.count() if cart else 0,
            cart_created_at=_to_iso(cart.created_at) if cart else "",
            warehouse_id=wh.id if wh else None, warehouse_code=(wh.code if wh else "") or "",
            warehouse_name=(wh.name if wh else "") or "",
            supplier_search_url=(wh.supplier_search_url if wh else "") or "",
            items_count=len(items), qty_total=sum(i.qty_needed for i in items),
            copy_text=pur.copy_text([(i.order_code, i.qty_needed) for i in items]),
            items=items,
        ))
    return OpsToOrderOut(groups=groups)


@router.post("/purchasing/cart", response=OpsPOOut, auth=_auth)
def ops_purchasing_add_to_cart(request, payload: OpsCartAddIn):
    """Į tiekėjo krepšelį (atvirą PO juodraštį; sukuriamas, jei nėra)."""
    user = _ops(request)
    wh = Warehouse.objects.filter(id=payload.warehouse_id).first()
    if wh is None:
        raise HttpError(404, "Warehouse not found")
    po = _run(pur.add_to_cart, warehouse=wh, variant_ids=payload.variant_ids,
              order_line_ids=payload.order_line_ids, user=user)
    return _serialize_po(_get_po(po.id))


@router.get("/purchase-orders", response=OpsPOListOut, auth=_auth)
def ops_purchase_orders(request, status: str = "", warehouse_id: int | None = None,
                        overdue: bool = False, q: str = "", page: int = 1, page_size: int = 50):
    """status: kableliais atskirti; „open“ = draft,ordered,partially_received."""
    _ops(request)
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 50), 100))
    qs = _po_qs()
    statuses = [s.strip() for s in (status or "").split(",") if s.strip()]
    if "open" in statuses:
        statuses = [s for s in statuses if s != "open"] + list(PurchaseOrder.OPEN_STATUSES)
    if statuses:
        qs = qs.filter(status__in=statuses)
    if warehouse_id is not None:
        qs = qs.filter(warehouse_id=warehouse_id)
    if overdue:
        qs = qs.filter(status__in=pur.SENT_STATUSES, expected_date__lt=timezone.localdate())
    term = (q or "").strip()
    if term:
        qs = qs.filter(Q(number__icontains=term) | Q(supplier_reference__icontains=term)
                       | Q(lines__sku__icontains=term) | Q(lines__supplier_code__icontains=term)
                       ).distinct()
    total = qs.count()
    offset = (page - 1) * page_size
    rows = list(qs.order_by("-created_at", "-id")[offset:offset + page_size])
    return OpsPOListOut(page=page, page_size=page_size, total_count=total,
                        results=[_serialize_po(po, with_lines=False) for po in rows])


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (pur.PurchasingError, FulfillmentError) as e:
        raise HttpError(409, str(e))


@router.post("/purchase-orders", response=OpsPOOut, auth=_auth)
def ops_purchase_order_create(request, payload: OpsPOCreateIn):
    user = _ops(request)
    wh = Warehouse.objects.filter(id=payload.warehouse_id).first()
    if wh is None:
        raise HttpError(404, "Warehouse not found")
    _check_max_length(PurchaseOrder, supplier_reference=payload.supplier_reference)
    lines = None
    if payload.lines is not None:
        lines = [pur.LineInput(variant_id=li.variant_id, qty=li.qty, unit_cost_eur=li.unit_cost_eur)
                 for li in payload.lines]
    po = _run(pur.create_purchase_order, warehouse=wh, lines=lines, user=user,
              link_demand=payload.link_demand, supplier_reference=payload.supplier_reference,
              expected_date=payload.expected_date, notes=payload.notes)
    return _serialize_po(_get_po(po.id))


@router.get("/purchase-orders/{po_id}", response=OpsPOOut, auth=_auth)
def ops_purchase_order_detail(request, po_id: int):
    _ops(request)
    return _serialize_po(_get_po(po_id))


@router.patch("/purchase-orders/{po_id}", response=OpsPOOut, auth=_auth)
def ops_purchase_order_update(request, po_id: int, payload: OpsPOUpdateIn):
    user = _ops(request)
    _check_max_length(PurchaseOrder, supplier_reference=payload.supplier_reference)
    po = _get_po(po_id)
    _run(pur.update_purchase_order, po, user=user, supplier_reference=payload.supplier_reference,
         expected_date=payload.expected_date, clear_expected_date=payload.clear_expected_date,
         notes=payload.notes)
    return _serialize_po(_get_po(po_id))


@router.post("/purchase-orders/{po_id}/lines", response=OpsPOOut, auth=_auth)
def ops_purchase_order_add_line(request, po_id: int, payload: OpsPOLineAddIn):
    user = _ops(request)
    po = _get_po(po_id)
    _run(pur.add_line, po, variant_id=payload.variant_id, qty=payload.qty,
         unit_cost_eur=payload.unit_cost_eur, user=user)
    return _serialize_po(_get_po(po_id))


@router.patch("/purchase-orders/{po_id}/lines/{line_id}", response=OpsPOOut, auth=_auth)
def ops_purchase_order_update_line(request, po_id: int, line_id: int, payload: OpsPOLineUpdateIn):
    user = _ops(request)
    po = _get_po(po_id)
    line = PurchaseOrderLine.objects.filter(id=line_id, purchase_order=po).first()
    if line is None:
        raise HttpError(404, "Purchase order line not found")
    _run(pur.update_line, po, line, qty=payload.qty, unit_cost_eur=payload.unit_cost_eur,
         clear_unit_cost=payload.clear_unit_cost, user=user)
    return _serialize_po(_get_po(po_id))


_PO_ACTIONS = {"mark-ordered", "cancel"}


@router.post("/purchase-orders/{po_id}/actions/{action}", response=OpsPOOut, auth=_auth)
def ops_purchase_order_action(request, po_id: int, action: str,
                              payload: OpsPOMarkOrderedIn | None = None):
    user = _ops(request)
    if action not in _PO_ACTIONS:
        raise HttpError(400, f"Unknown action: {action}")
    po = _get_po(po_id)
    if action == "mark-ordered" and payload:
        _check_max_length(PurchaseOrder, supplier_reference=payload.supplier_reference)
    if action == "mark-ordered":
        _run(pur.mark_ordered, po, user=user,
             supplier_reference=payload.supplier_reference if payload else None,
             expected_date=payload.expected_date if payload else None)
    else:
        _run(pur.cancel, po, user=user)
    return _serialize_po(_get_po(po_id))


def _receipt_out(po_id: int, result, *, line_id=None, qty=0) -> OpsPOReceiptOut:
    return OpsPOReceiptOut(
        purchase_order=_serialize_po(_get_po(po_id)), line_id=line_id, qty=qty,
        allocated=[OpsPOReceiptAllocationOut(**a) for a in result.allocated],
        to_stock=[OpsPOReceiptStockOut(**s) for s in result.to_stock],
    )


@router.post("/purchase-orders/{po_id}/receive", response=OpsPOReceiptOut, auth=_auth)
def ops_purchase_order_receive(request, po_id: int, payload: OpsPOReceiveIn):
    """Atvykęs kiekis ranka: pirma laukiantiems užsakymams, perteklius – į sandėlį."""
    user = _ops(request)
    po = _get_po(po_id)
    quantities: dict[int, int] = {}
    for li in payload.lines:
        quantities[li.line_id] = quantities.get(li.line_id, 0) + int(li.qty)
    _, result = _run(pur.receive, po, quantities=quantities, user=user,
                     receive_warehouse=_receive_warehouse(payload.receive_warehouse_id),
                     note=payload.note)
    return _receipt_out(po_id, result, qty=sum(quantities.values()))


@router.post("/purchase-orders/{po_id}/scan", response=OpsPOReceiptOut, auth=_auth)
def ops_purchase_order_scan(request, po_id: int, payload: OpsPOScanIn):
    """Skeneris: EAN / pakuotės EAN / SKU / tiekėjo kodas."""
    user = _ops(request)
    po = _get_po(po_id)
    if int(payload.qty) <= 0:
        raise HttpError(400, "qty must be > 0")
    found = _run(pur.find_line_by_code, po, payload.code)
    if found is None:
        raise HttpError(404, "Code not found in this purchase order")
    line, per_scan = found
    qty = per_scan * int(payload.qty)
    _, result = _run(pur.receive, po, quantities={line.id: qty}, user=user,
                     receive_warehouse=_receive_warehouse(payload.receive_warehouse_id))
    return _receipt_out(po_id, result, line_id=line.id, qty=qty)
