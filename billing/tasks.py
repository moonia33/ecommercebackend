from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def issue_invoice_task(self, order_id: int):
    """Issue sales invoice for a delivered order: snapshot -> PDF -> email."""
    from checkout.models import Order

    from .services import (
        invoices_per_shipment,
        issue_invoice_for_order,
        issue_invoices_for_shipments,
    )

    try:
        order = Order.objects.select_related("shop", "user").get(pk=order_id)
    except Order.DoesNotExist:
        return

    if invoices_per_shipment(order):
        # Siunčiant atskirai – sąskaitos įteiktoms siuntoms; užsakymas be
        # siuntų (pvz. ops pažymėjo pristatytu) – viena bendra sąskaita.
        invoices = issue_invoices_for_shipments(order)
        if not invoices and not order.shipments.filter(kind="outbound").exclude(
                status="cancelled").exists():
            invoices = [issue_invoice_for_order(order)]
    else:
        invoices = [issue_invoice_for_order(order)]
    numbers = []
    for invoice in invoices:
        if invoice is None:
            # Tik dovanų kortelės – sąskaitos nėra, jas dengia GiftCardAct.
            continue
        _deliver_invoice(self, invoice)
        logger.info("invoice issued: %s order=%s", invoice.number, order_id)
        numbers.append(invoice.number)
    return ",".join(numbers) or None


def _deliver_invoice(task, invoice) -> None:
    from .services import ensure_invoice_pdf, send_invoice_email

    try:
        ensure_invoice_pdf(invoice)
    except Exception as exc:
        raise task.retry(exc=exc)
    if invoice.emailed_at:
        return
    try:
        send_invoice_email(invoice)
    except Exception as exc:
        raise task.retry(exc=exc)


@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def issue_shipment_invoice_task(self, shipment_id: int):
    """Siunčiant atskirai (BZ-43): sąskaita įteiktai siuntai -> PDF -> email."""
    from checkout.models import Shipment

    from .services import issue_invoice_for_shipment

    shipment = Shipment.objects.select_related(
        "order", "order__shop", "order__user").filter(pk=shipment_id).first()
    if shipment is None:
        return None
    invoice = issue_invoice_for_shipment(shipment)
    if invoice is None:
        return None
    _deliver_invoice(self, invoice)
    logger.info("invoice issued: %s shipment=%s", invoice.number, shipment_id)
    return invoice.number


@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def issue_gift_card_act_task(self, order_id: int):
    """Gift card handover act: snapshot -> PDF -> buyer + accounting email."""
    from checkout.models import Order

    from .services import (
        ensure_gift_card_act_pdf,
        issue_gift_card_act_for_order,
        send_gift_card_act_emails,
    )

    try:
        order = Order.objects.select_related("shop", "user").get(pk=order_id)
    except Order.DoesNotExist:
        return None

    act = issue_gift_card_act_for_order(order)
    if act is None:
        return None

    try:
        ensure_gift_card_act_pdf(act)
    except Exception as exc:
        raise self.retry(exc=exc)

    try:
        send_gift_card_act_emails(act)
    except Exception as exc:
        raise self.retry(exc=exc)

    logger.info("gift card act issued: %s order=%s", act.number, order_id)
    return act.number
