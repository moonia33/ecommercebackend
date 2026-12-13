from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def issue_invoice_task(self, order_id: int):
    """Issue sales invoice for a delivered order: snapshot -> PDF -> email."""
    from checkout.models import Order

    from .services import (
        ensure_invoice_pdf,
        issue_invoice_for_order,
        send_invoice_email,
    )

    try:
        order = Order.objects.select_related("shop", "user").get(pk=order_id)
    except Order.DoesNotExist:
        return

    invoice = issue_invoice_for_order(order)
    if invoice is None:
        # Tik dovanų kortelės – sąskaitos nėra, jas dengia GiftCardAct.
        return None

    try:
        ensure_invoice_pdf(invoice)
    except Exception as exc:
        raise self.retry(exc=exc)

    try:
        send_invoice_email(invoice)
    except Exception as exc:
        raise self.retry(exc=exc)

    logger.info(
        "invoice issued: %s order=%s", invoice.number, order_id)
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
