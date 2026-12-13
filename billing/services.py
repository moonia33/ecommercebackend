from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from django.core.files.base import ContentFile
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from checkout.models import Order

from .invoice_i18n import gift_card_act_labels, invoice_labels
from .models import (
    GiftCardAct,
    Invoice,
    InvoiceLine,
    InvoiceSeries,
    ShopBillingProfile,
)

logger = logging.getLogger(__name__)


def _shop_profile(shop) -> ShopBillingProfile | None:
    if shop is None:
        return None
    return getattr(shop, "billing_profile", None)


def _seller_snapshot(order: Order) -> dict[str, Any]:
    shop = order.shop
    profile = _shop_profile(shop)
    if profile:
        return {
            "legal_name": profile.legal_name or (shop.name if shop else ""),
            "company_code": profile.company_code,
            "vat_code": profile.vat_code,
            "address_line1": profile.address_line1,
            "city": profile.city,
            "postal_code": profile.postal_code,
            "country_code": profile.country_code,
            "email": profile.email,
            "phone": profile.phone,
            "bank_name": profile.bank_name,
            "iban": profile.iban,
            "swift": profile.swift,
            "footer": profile.invoice_footer,
        }
    return {"legal_name": shop.name if shop else ""}


def _buyer_snapshot(order: Order) -> dict[str, Any]:
    user = order.user
    return {
        "full_name": order.shipping_full_name or "",
        "company": order.shipping_company or "",
        "company_vat_code": "",
        "address_line1": order.shipping_line1 or "",
        "city": order.shipping_city or "",
        "postal_code": order.shipping_postal_code or "",
        "country_code": order.shipping_country_code or order.country_code or "",
        "phone": order.shipping_phone or "",
        "email": getattr(user, "email", "") or "",
    }


_DEFAULT_PREFIX = {
    InvoiceSeries.Kind.SALES: "SF",
    InvoiceSeries.Kind.CREDIT: "KRF",
    InvoiceSeries.Kind.GIFT_CARD_ACT: "PPA",
}


def _series_prefix(profile: ShopBillingProfile | None, kind: str) -> str:
    if profile:
        configured = {
            InvoiceSeries.Kind.SALES: profile.invoice_prefix,
            InvoiceSeries.Kind.CREDIT: profile.credit_prefix,
            InvoiceSeries.Kind.GIFT_CARD_ACT: profile.gift_card_act_prefix,
        }.get(kind, "")
        if configured:
            return configured
    return _DEFAULT_PREFIX.get(kind, "SF")


@transaction.atomic
def _next_invoice_number(shop, kind: str, year: int) -> str:
    """Atomically allocate the next number in the shop/kind/year series."""
    profile = _shop_profile(shop)
    prefix = _series_prefix(profile, kind)
    digits = int(profile.number_digits) if profile and profile.number_digits else 4

    series, _ = InvoiceSeries.objects.select_for_update().get_or_create(
        shop=shop, kind=kind, year=year, defaults={"next_number": 1})
    number = f"{prefix}-{year}-{str(series.next_number).zfill(digits)}"
    series.next_number += 1
    series.save(update_fields=["next_number"])
    return number


def _order_language(order: Order) -> str:
    return order.customer_language


def _invoice_totals(lines: list[InvoiceLine]) -> dict[str, str]:
    net = sum((ln.total_net for ln in lines), Decimal("0.00"))
    vat = sum((ln.total_vat for ln in lines), Decimal("0.00"))
    gross = sum((ln.total_gross for ln in lines), Decimal("0.00"))
    return {"net": str(net), "vat": str(vat), "gross": str(gross)}


def _is_gift_card_line(ln) -> bool:
    product = getattr(getattr(ln, "variant", None), "product", None)
    return bool(getattr(product, "is_gift_card", False))


def _invoiceable_order_lines(order: Order) -> list:
    """Order lines that belong on the sales invoice.

    Dovanų kortelė – mokėjimo priemonė (ne prekė): sąskaitoje jos nėra,
    jai išrašomas priėmimo–perdavimo aktas (GiftCardAct).
    """
    return [
        ln for ln in order.lines.select_related("variant__product").order_by("id")
        if not _is_gift_card_line(ln)
    ]


def order_needs_sales_invoice(order: Order) -> bool:
    """False only when every line is a gift card (nothing to invoice)."""
    lines = list(order.lines.select_related("variant__product"))
    return not lines or any(not _is_gift_card_line(ln) for ln in lines)


def _discount_share(order: Order, physical: list) -> Decimal:
    """Share of order-level discounts attributable to invoiced lines.

    Kuponas skaičiuojamas nuo viso prekių krepšelio; jei jame buvo ir
    dovanų kortelių, sąskaitoje paliekama tik fizinėms prekėms tenkanti
    nuolaidos dalis (proporcingai bruto sumai).
    """
    all_gross = sum((Decimal(ln.total_gross) for ln in order.lines.all()),
                    Decimal("0.00"))
    phys_gross = sum((Decimal(ln.total_gross) for ln in physical),
                     Decimal("0.00"))
    if all_gross <= 0 or phys_gross >= all_gross:
        return Decimal("1")
    return phys_gross / all_gross


def _build_lines(invoice: Invoice, order: Order) -> list[InvoiceLine]:
    lines: list[InvoiceLine] = []
    physical = _invoiceable_order_lines(order)
    for i, ln in enumerate(physical):
        lines.append(InvoiceLine(
            invoice=invoice,
            order_line=ln,
            line_type=InvoiceLine.LineType.PRODUCT,
            name=ln.name, sku=ln.sku, qty=ln.qty,
            unit_net=ln.unit_net, vat_rate=ln.vat_rate,
            total_net=ln.total_net, total_vat=ln.total_vat,
            total_gross=ln.total_gross, sort_order=i,
        ))
    sort = len(lines)
    if (order.shipping_gross or 0) > 0:
        lines.append(InvoiceLine(
            invoice=invoice,
            line_type=InvoiceLine.LineType.SHIPPING,
            name="Pristatymas", sku=(order.shipping_method or ""), qty=1,
            unit_net=order.shipping_net, vat_rate=Decimal("0"),
            total_net=order.shipping_net, total_vat=order.shipping_vat,
            total_gross=order.shipping_gross, sort_order=sort,
        ))
        sort += 1
    for fee in order.fees.all():
        lines.append(InvoiceLine(
            invoice=invoice,
            line_type=InvoiceLine.LineType.FEE,
            name=fee.name, sku=fee.code or "", qty=1,
            unit_net=fee.net, vat_rate=fee.vat_rate,
            total_net=fee.net, total_vat=fee.vat,
            total_gross=fee.gross, sort_order=sort,
        ))
        sort += 1
    share = _discount_share(order, physical)
    cent = Decimal("0.01")
    for disc in order.discounts.all():
        d_net = (Decimal(disc.net) * share).quantize(cent)
        d_vat = (Decimal(disc.vat) * share).quantize(cent)
        d_gross = d_net + d_vat if share != 1 else Decimal(disc.gross)
        if d_gross == 0 and disc.gross:
            continue
        lines.append(InvoiceLine(
            invoice=invoice,
            line_type=InvoiceLine.LineType.DISCOUNT,
            name=disc.name or "Nuolaida", sku=disc.code or "", qty=1,
            unit_net=-d_net, vat_rate=Decimal("0"),
            total_net=-d_net, total_vat=-d_vat,
            total_gross=-d_gross, sort_order=sort,
        ))
        sort += 1
    return lines


@transaction.atomic
def issue_invoice_for_order(order: Order) -> Invoice | None:
    """Idempotent: returns existing active sales invoice if present.

    Returns None for gift-card-only orders — they get a GiftCardAct
    instead of a sales invoice.
    """
    existing = Invoice.objects.filter(
        order=order, kind=Invoice.Kind.SALES,
        status=Invoice.Status.ISSUED).first()
    if existing:
        return existing
    if not order_needs_sales_invoice(order):
        return None

    today = timezone.localdate()
    invoice = Invoice(
        kind=Invoice.Kind.SALES,
        order=order,
        shop=order.shop,
        issue_date=today,
        currency=order.currency or "EUR",
        language_code=_order_language(order),
        seller=_seller_snapshot(order),
        buyer=_buyer_snapshot(order),
    )
    invoice.number = _next_invoice_number(order.shop, Invoice.Kind.SALES, today.year)
    invoice.save()

    lines = _build_lines(invoice, order)
    InvoiceLine.objects.bulk_create(lines)
    invoice.totals = _invoice_totals(lines)
    invoice.save(update_fields=["totals"])
    return invoice


def invoices_per_shipment(order: Order) -> bool:
    """Siunčiant atskirai (BZ-43) sąskaita išrašoma kiekvienai siuntai ją
    įteikus – nuo tada skaičiuojami ir garantija, ir grąžinimo terminas."""
    return order.shipping_preference == Order.ShippingPreference.SPLIT


def _active_sales_invoices(order: Order, *, exclude_id: int | None = None):
    qs = Invoice.objects.filter(
        order=order, kind=Invoice.Kind.SALES, status=Invoice.Status.ISSUED)
    return qs.exclude(id=exclude_id) if exclude_id else qs


def _shipment_carried_qty(shipment, physical: list) -> dict[int, int]:
    """Kiek kiekvienos eilutės vienetų veža siunta. Siunta be eilučių veža
    viską, ko neveža kitos gyvos siuntos."""
    from checkout.models import ShipmentLine

    own = {sl.order_line_id: int(sl.qty) for sl in shipment.lines.all()}
    if own:
        return own
    others: dict[int, int] = {}
    for sl in ShipmentLine.objects.filter(
            shipment__order_id=shipment.order_id,
            shipment__kind=shipment.kind).exclude(
            shipment_id=shipment.id).exclude(shipment__status="cancelled"):
        others[sl.order_line_id] = others.get(sl.order_line_id, 0) + int(sl.qty)
    return {ln.id: int(ln.qty) - others.get(ln.id, 0) for ln in physical}


def _sum3(lines) -> tuple[Decimal, Decimal, Decimal]:
    net = vat = gross = Decimal("0.00")
    for ln in lines:
        net += Decimal(ln.total_net)
        vat += Decimal(ln.total_vat)
        gross += Decimal(ln.total_gross)
    return net, vat, gross


def _build_shipment_lines(invoice: Invoice, order: Order, shipment) -> list[InvoiceLine]:
    """Sąskaitos eilutės vienai siuntai.

    Prekės – kiek veža siunta (ne daugiau, nei dar neįtraukta į kitas
    sąskaitas). Pristatymas – siuntos grupės kaina iš checkout'o nuotraukos.
    Mokesčiai – pirmoje sąskaitoje. Nuolaidos – proporcingai prekių sumai.
    Paskutinė sąskaita paima visus likučius, kad sąskaitų suma = užsakymas.
    """
    from checkout.services import money_from_net

    physical = _invoiceable_order_lines(order)
    carried = _shipment_carried_qty(shipment, physical)
    prior = list(InvoiceLine.objects.filter(
        invoice__in=_active_sales_invoices(order, exclude_id=invoice.id)))
    done: dict[int, list] = {}
    for il in prior:
        if il.line_type == InvoiceLine.LineType.PRODUCT and il.order_line_id:
            done.setdefault(il.order_line_id, []).append(il)

    cent = Decimal("0.01")
    lines: list[InvoiceLine] = []
    completes = True
    for ln in physical:
        prev = done.get(ln.id, [])
        prev_qty = sum(int(x.qty) for x in prev)
        qty = min(int(carried.get(ln.id, 0)), int(ln.qty) - prev_qty)
        if prev_qty + max(qty, 0) < int(ln.qty):
            completes = False
        if qty <= 0:
            continue
        if prev_qty + qty == int(ln.qty):
            p_net, p_vat, p_gross = _sum3(prev)
            net = Decimal(ln.total_net) - p_net
            vat = Decimal(ln.total_vat) - p_vat
            gross = Decimal(ln.total_gross) - p_gross
        else:
            m = money_from_net(currency=order.currency or "EUR",
                               unit_net=ln.unit_net, vat_rate=ln.vat_rate, qty=qty)
            net, vat, gross = m.net, m.vat, m.gross
        lines.append(InvoiceLine(
            invoice=invoice, order_line=ln,
            line_type=InvoiceLine.LineType.PRODUCT,
            name=ln.name, sku=ln.sku, qty=qty,
            unit_net=ln.unit_net, vat_rate=ln.vat_rate,
            total_net=net, total_vat=vat, total_gross=gross,
            sort_order=len(lines),
        ))
    if not lines:
        return []

    # Pristatymas: grupių, kurių prekes veža ši siunta, kaina (ne daugiau
    # nei dar nepateikta užsakymo pristatymo suma).
    def _of_type(t):
        return [x for x in prior if x.line_type == t]

    s_net, s_vat, s_gross = _sum3(_of_type(InvoiceLine.LineType.SHIPPING))
    left = (Decimal(order.shipping_net or 0) - s_net,
            Decimal(order.shipping_vat or 0) - s_vat,
            Decimal(order.shipping_gross or 0) - s_gross)
    if completes:
        ship = left
    else:
        ids = {x.order_line_id for x in lines}
        billed = set(done)
        g_net = g_vat = g_gross = Decimal("0.00")
        for g in order.shipping_groups or []:
            g_ids = set(g.get("line_ids") or []) if isinstance(g, dict) else set()
            # Grupės kaina – tik pirmoje jos prekes vežančioje sąskaitoje.
            if not ids & g_ids or billed & g_ids:
                continue
            money = g.get("shipping") or {}
            g_net += Decimal(str(money.get("net") or 0))
            g_vat += Decimal(str(money.get("vat") or 0))
            g_gross += Decimal(str(money.get("gross") or 0))
        ship = left if g_gross >= left[2] else (g_net, g_vat, g_gross)
    if ship[2] > 0:
        lines.append(InvoiceLine(
            invoice=invoice, line_type=InvoiceLine.LineType.SHIPPING,
            name="Pristatymas", sku=(order.shipping_method or ""), qty=1,
            unit_net=ship[0], vat_rate=Decimal("0"),
            total_net=ship[0], total_vat=ship[1], total_gross=ship[2],
            sort_order=len(lines),
        ))

    if not _of_type(InvoiceLine.LineType.FEE):
        for fee in order.fees.all():
            lines.append(InvoiceLine(
                invoice=invoice, line_type=InvoiceLine.LineType.FEE,
                name=fee.name, sku=fee.code or "", qty=1,
                unit_net=fee.net, vat_rate=fee.vat_rate,
                total_net=fee.net, total_vat=fee.vat,
                total_gross=fee.gross, sort_order=len(lines),
            ))

    share = _discount_share(order, physical)
    phys_gross = sum((Decimal(ln.total_gross) for ln in physical), Decimal("0.00"))
    inv_gross = sum((Decimal(x.total_gross) for x in lines
                     if x.line_type == InvoiceLine.LineType.PRODUCT), Decimal("0.00"))
    ratio = (inv_gross / phys_gross) if phys_gross > 0 else Decimal("0")
    prior_disc: dict[tuple, tuple] = {}
    for x in _of_type(InvoiceLine.LineType.DISCOUNT):
        k = (x.name, x.sku)
        a = prior_disc.get(k, (Decimal("0.00"), Decimal("0.00")))
        prior_disc[k] = (a[0] + Decimal(x.total_net), a[1] + Decimal(x.total_vat))
    disc_totals: dict[tuple, tuple] = {}
    for disc in order.discounts.all():
        k = (disc.name or "Nuolaida", disc.code or "")
        a = disc_totals.get(k, (Decimal("0.00"), Decimal("0.00")))
        disc_totals[k] = (a[0] + Decimal(disc.net), a[1] + Decimal(disc.vat))
    for (name, sku), (o_net, o_vat) in disc_totals.items():
        t_net = (o_net * share).quantize(cent)
        t_vat = (o_vat * share).quantize(cent)
        if completes:
            p = prior_disc.get((name, sku), (Decimal("0.00"), Decimal("0.00")))
            d_net, d_vat = t_net + p[0], t_vat + p[1]
        else:
            d_net, d_vat = (t_net * ratio).quantize(cent), (t_vat * ratio).quantize(cent)
        if d_net + d_vat <= 0:
            continue
        lines.append(InvoiceLine(
            invoice=invoice, line_type=InvoiceLine.LineType.DISCOUNT,
            name=name, sku=sku, qty=1,
            unit_net=-d_net, vat_rate=Decimal("0"),
            total_net=-d_net, total_vat=-d_vat, total_gross=-(d_net + d_vat),
            sort_order=len(lines),
        ))
    return lines


@transaction.atomic
def issue_invoice_for_shipment(shipment) -> Invoice | None:
    """Idempotent: sąskaita vienai siuntai (BZ-43). None – siunta neveža
    prekių, kurios dar neįtrauktos į sąskaitas (pvz. tik dovanų kortelės)."""
    Order.objects.select_for_update().filter(id=shipment.order_id).first()
    existing = Invoice.objects.filter(
        shipment=shipment, kind=Invoice.Kind.SALES,
        status=Invoice.Status.ISSUED).first()
    if existing:
        return existing
    order = shipment.order
    today = timezone.localdate()
    invoice = Invoice(
        kind=Invoice.Kind.SALES, order=order, shop=order.shop, shipment=shipment,
        issue_date=today, currency=order.currency or "EUR",
        language_code=_order_language(order),
        seller=_seller_snapshot(order), buyer=_buyer_snapshot(order),
    )
    lines = _build_shipment_lines(invoice, order, shipment)
    if not lines:
        return None
    invoice.number = _next_invoice_number(order.shop, Invoice.Kind.SALES, today.year)
    invoice.totals = _invoice_totals(lines)
    invoice.save()
    for ln in lines:
        ln.invoice = invoice
    InvoiceLine.objects.bulk_create(lines)
    return invoice


def issue_invoices_for_shipments(order: Order, *, delivered_only: bool = True) -> list[Invoice]:
    """Sąskaitos visoms (įteiktoms) užsakymo siuntoms, seniausia pirma."""
    from checkout.models import Shipment

    qs = (order.shipments.filter(kind=Shipment.Kind.OUTBOUND)
          .exclude(status=Shipment.Status.CANCELLED).order_by("id"))
    if delivered_only:
        qs = qs.filter(status=Shipment.Status.DELIVERED)
    out = []
    for sh in qs:
        inv = issue_invoice_for_shipment(sh)
        if inv is not None:
            out.append(inv)
    return out


def invoice_template_name(invoice: Invoice) -> str:
    profile = _shop_profile(invoice.shop)
    if profile and profile.pdf_template:
        return profile.pdf_template
    return "billing/invoice.html"


def render_invoice_pdf(invoice: Invoice) -> bytes:
    """HTML -> PDF via WeasyPrint (lazy import: optional on dev machines)."""
    from weasyprint import HTML  # noqa: PLC0415

    html = render_to_string(invoice_template_name(invoice), {
        "invoice": invoice,
        "lines": invoice.lines.all(),
        "order": invoice.order,
        "seller": invoice.seller or {},
        "buyer": invoice.buyer or {},
        "totals": invoice.totals or {},
        "t": invoice_labels(invoice.language_code),
    })
    return HTML(string=html).write_pdf()


def ensure_invoice_pdf(invoice: Invoice) -> bool:
    """Render + store PDF once. Returns True if a file now exists."""
    if invoice.pdf:
        return True
    pdf_bytes = render_invoice_pdf(invoice)
    invoice.pdf.save(f"{invoice.number}.pdf",
                     ContentFile(pdf_bytes), save=True)
    return True


@transaction.atomic
def issue_credit_invoice(
    invoice: Invoice,
    *,
    lines: list[dict] | None = None,
    discount_gross=None,
) -> Invoice:
    """Issue a credit invoice against an issued sales invoice.

    lines=None -> full credit of every invoice line (incl. discounts).
    lines=[{"invoice_line_id": int, "qty": int}] -> partial credit; the
    cumulative credited qty across all issued credit notes can never
    exceed the invoiced qty of each line.

    Discount lines are clawed back proportionally to the credited share
    of the product totals (percent-off semantics). discount_gross
    overrides that with an explicit clawback amount (gross) for
    fixed-amount cases where the proportion is not what's intended.
    """
    if invoice.kind != Invoice.Kind.SALES:
        raise ValueError("Only sales invoices can be credited")
    if invoice.status != Invoice.Status.ISSUED:
        raise ValueError("Only issued invoices can be credited")

    src_lines = [
        ln for ln in invoice.lines.all()
        if ln.line_type != InvoiceLine.LineType.DISCOUNT]
    discount_src = [
        ln for ln in invoice.lines.all()
        if ln.line_type == InvoiceLine.LineType.DISCOUNT]
    if not src_lines:
        raise ValueError("Invoice has no lines")

    already: dict[int, int] = {}
    credited_discount_gross = Decimal("0.00")
    for cl in InvoiceLine.objects.filter(
            invoice__credit_of=invoice,
            invoice__status=Invoice.Status.ISSUED,
            credited_line__isnull=False):
        if cl.line_type == InvoiceLine.LineType.DISCOUNT:
            credited_discount_gross += Decimal(cl.total_gross)
        else:
            already[cl.credited_line_id] = (
                already.get(cl.credited_line_id, 0) + int(cl.qty))

    if lines is None:
        sel = {ln.id: int(ln.qty) for ln in src_lines}
    else:
        sel: dict[int, int] = {}
        for it in lines:
            lid = int(it.get("invoice_line_id") or 0)
            qty = int(it.get("qty") or 0)
            if qty > 0:
                sel[lid] = sel.get(lid, 0) + qty
        if not sel and discount_gross is None:
            raise ValueError("Nothing to credit")

    order = invoice.order
    today = timezone.localdate()
    credit = Invoice(
        kind=Invoice.Kind.CREDIT,
        order=order,
        shop=invoice.shop,
        credit_of=invoice,
        shipment_id=invoice.shipment_id,
        issue_date=today,
        currency=invoice.currency or "EUR",
        language_code=invoice.language_code or _order_language(order),
        seller=dict(invoice.seller or {}),
        buyer=dict(invoice.buyer or {}),
    )
    credit.number = _next_invoice_number(
        order.shop, Invoice.Kind.CREDIT, today.year)
    credit.save()

    new_lines: list[InvoiceLine] = []
    for i, ln in enumerate(src_lines):
        qty = sel.get(ln.id)
        if not qty:
            continue
        if already.get(ln.id, 0) + qty > int(ln.qty):
            raise ValueError(
                f"'{ln.name}': credited qty would exceed invoiced "
                f"({already.get(ln.id, 0) + qty} > {ln.qty})")
        # Proportional slice of the stored line totals — preserves the
        # issued document's VAT/rounding exactly (no recomputation).
        ratio = Decimal(qty) / Decimal(ln.qty)
        new_lines.append(InvoiceLine(
            invoice=credit,
            credited_line=ln,
            line_type=ln.line_type,
            name=ln.name,
            sku=ln.sku,
            qty=qty,
            unit_net=-ln.unit_net,
            vat_rate=ln.vat_rate,
            total_net=-(Decimal(ln.total_net) * ratio).quantize(Decimal("0.01")),
            total_vat=-(Decimal(ln.total_vat) * ratio).quantize(Decimal("0.01")),
            total_gross=-(Decimal(ln.total_gross) * ratio).quantize(Decimal("0.01")),
            sort_order=i,
        ))

    # Discount clawback. Discounts apply to product totals only, so the
    # proportional share is computed against credited product gross.
    if discount_src:
        src_discount_net = sum(
            (Decimal(d.total_net) for d in discount_src), Decimal("0.00"))
        src_discount_vat = sum(
            (Decimal(d.total_vat) for d in discount_src), Decimal("0.00"))
        src_discount_gross = sum(
            (Decimal(d.total_gross) for d in discount_src), Decimal("0.00"))
        remaining_gross = -src_discount_gross - credited_discount_gross

        products_gross = sum(
            (Decimal(ln.total_gross) for ln in src_lines
             if ln.line_type == InvoiceLine.LineType.PRODUCT),
            Decimal("0.00"))
        credited_products_gross = sum(
            (-nl.total_gross for nl in new_lines
             if nl.line_type == InvoiceLine.LineType.PRODUCT),
            Decimal("0.00"))

        if discount_gross is not None:
            claw_gross = Decimal(str(discount_gross)).quantize(Decimal("0.01"))
            if claw_gross <= 0:
                raise ValueError("discount_gross must be > 0")
            if claw_gross > remaining_gross:
                raise ValueError(
                    f"discount_gross exceeds remaining discount "
                    f"({claw_gross} > {remaining_gross})")
        elif lines is None:
            claw_gross = -src_discount_gross - credited_discount_gross
        elif products_gross > 0:
            ratio = credited_products_gross / products_gross
            claw_gross = (
                -src_discount_gross * ratio).quantize(Decimal("0.01"))
        else:
            claw_gross = Decimal("0.00")

        if claw_gross > remaining_gross:
            claw_gross = remaining_gross
        if claw_gross > 0:
            # Split gross back into net+vat using the discount's own
            # effective rate (source lines store vat inside totals).
            d_eff = (src_discount_vat / src_discount_net
                     if src_discount_net else Decimal("0"))
            claw_net = (claw_gross / (Decimal("1") + d_eff)
                        ).quantize(Decimal("0.01"))
            new_lines.append(InvoiceLine(
                invoice=credit,
                credited_line=discount_src[0],
                line_type=InvoiceLine.LineType.DISCOUNT,
                name=discount_src[0].name or "Nuolaida",
                sku=discount_src[0].sku or "",
                qty=1,
                unit_net=claw_net,
                vat_rate=Decimal("0"),
                total_net=claw_net,
                total_vat=claw_gross - claw_net,
                total_gross=claw_gross,
                sort_order=len(new_lines),
            ))

    InvoiceLine.objects.bulk_create(new_lines)
    credit.totals = _invoice_totals(new_lines)
    credit.save(update_fields=["totals"])
    return credit


@transaction.atomic
def cancel_invoice(invoice: Invoice) -> Invoice:
    if invoice.status != Invoice.Status.CANCELLED:
        invoice.status = Invoice.Status.CANCELLED
        invoice.save(update_fields=["status"])
    return invoice


def send_invoice_email(invoice: Invoice) -> bool:
    from notifications.services import send_templated_email

    to_email = (invoice.buyer or {}).get("email") or ""
    if not to_email:
        logger.warning("invoice %s: no buyer email", invoice.number)
        return False

    attachment = ""
    if invoice.pdf:
        attachment = f"private:{invoice.pdf.name}"
    res = send_templated_email(
        template_key="invoice_issued",
        to_email=to_email,
        language_code=invoice.language_code,
        shop=getattr(getattr(invoice, "order", None), "shop", None),
        context={
            "invoice_number": invoice.number,
            "issue_date": invoice.issue_date.isoformat(),
            "total_gross": (invoice.totals or {}).get("gross", ""),
            "currency": invoice.currency,
            "order_id": invoice.order_id,
            "is_credit": invoice.kind == Invoice.Kind.CREDIT,
        },
        attachments=[attachment] if attachment else [],
    )
    if res.ok:
        invoice.emailed_at = timezone.now()
        invoice.save(update_fields=["emailed_at"])
    return res.ok


# --- Dovanų kortelių priėmimo–perdavimo aktas -----------------------------

def _mask_card_code(code: str) -> str:
    code = (code or "").strip()
    return f"•••• {code[-4:]}" if len(code) > 4 else "••••"


@transaction.atomic
def issue_gift_card_act_for_order(order: Order) -> GiftCardAct | None:
    """Idempotent: one act per order covering every card it issued.

    None when the order issued no gift cards.
    """
    existing = GiftCardAct.objects.filter(order=order).first()
    if existing:
        return existing
    cards = list(order.issued_gift_cards.order_by("id"))
    if not cards:
        return None

    today = timezone.localdate()
    items = [
        {
            "card_id": c.id,
            "code_masked": _mask_card_code(c.code),
            "amount": str(c.initial_amount),
            "expires_at": c.expires_at.date().isoformat() if c.expires_at else "",
        }
        for c in cards
    ]
    buyer = _buyer_snapshot(order)
    recipient = (getattr(order, "gift_recipient_email", "") or "").strip()
    if recipient:
        buyer["gift_recipient_email"] = recipient
    act = GiftCardAct(
        order=order,
        shop=order.shop,
        issue_date=today,
        currency=cards[0].currency or order.currency or "EUR",
        language_code=_order_language(order),
        seller=_seller_snapshot(order),
        buyer=buyer,
        items=items,
        total=sum((Decimal(c.initial_amount) for c in cards), Decimal("0.00")),
    )
    act.number = _next_invoice_number(
        order.shop, InvoiceSeries.Kind.GIFT_CARD_ACT, today.year)
    act.save()
    return act


def render_gift_card_act_pdf(act: GiftCardAct) -> bytes:
    from weasyprint import HTML  # noqa: PLC0415

    html = render_to_string("billing/gift_card_act.html", {
        "act": act,
        "order": act.order,
        "items": act.items or [],
        "seller": act.seller or {},
        "buyer": act.buyer or {},
        "t": gift_card_act_labels(act.language_code),
    })
    return HTML(string=html).write_pdf()


def ensure_gift_card_act_pdf(act: GiftCardAct) -> bool:
    if act.pdf:
        return True
    act.pdf.save(f"{act.number}.pdf",
                 ContentFile(render_gift_card_act_pdf(act)), save=True)
    return True


def _accounting_email(act: GiftCardAct) -> str:
    profile = _shop_profile(act.shop)
    return (getattr(profile, "accounting_email", "") or "").strip()


def send_gift_card_act_emails(act: GiftCardAct, *, force: bool = False) -> dict[str, bool]:
    """Act PDF → buyer (order language) and accounting (LT).

    Each recipient is mailed once (emailed_at / accounting_emailed_at);
    force=True re-sends (ops resend).
    """
    from notifications.services import send_templated_email

    attachment = f"private:{act.pdf.name}" if act.pdf else ""
    context = {
        "act_number": act.number,
        "issue_date": act.issue_date.isoformat(),
        "total": str(act.total),
        "currency": act.currency,
        "order_id": act.order_id,
        "cards_count": len(act.items or []),
    }
    shop = getattr(act.order, "shop", None)
    result = {"buyer": False, "accounting": False}
    now = timezone.now()

    buyer_email = (act.buyer or {}).get("email") or ""
    if buyer_email and (force or act.emailed_at is None):
        res = send_templated_email(
            template_key="gift_card_act_issued",
            to_email=buyer_email,
            language_code=act.language_code,
            shop=shop,
            context=context,
            attachments=[attachment] if attachment else [],
        )
        if res.ok:
            act.emailed_at = now
            result["buyer"] = True

    acc_email = _accounting_email(act)
    if acc_email and (force or act.accounting_emailed_at is None):
        res = send_templated_email(
            template_key="gift_card_act_issued",
            to_email=acc_email,
            language_code="lt",
            shop=shop,
            context=context,
            attachments=[attachment] if attachment else [],
        )
        if res.ok:
            act.accounting_emailed_at = now
            result["accounting"] = True

    if result["buyer"] or result["accounting"]:
        act.save(update_fields=["emailed_at", "accounting_emailed_at"])
    return result
