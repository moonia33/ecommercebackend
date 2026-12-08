"""Klientų laiškai apie užsakymo, mokėjimo ir grąžinimo eigą.

Visi best-effort: laiško klaida niekada neblokuoja užsakymo/mokėjimo operacijos.
Vienkartinumą užtikrina *_sent_at / emailed_at laukai (atominis „claim“).
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from checkout.models import Order, PaymentIntent, ReturnRequest, Surcharge

logger = logging.getLogger(__name__)


def _bank_ttl_hours() -> int:
    return int(getattr(settings, "INVENTORY_RESERVATION_TTL_HOURS_BANK_TRANSFER", 72) or 72)


def _reminder_hours() -> int:
    return int(getattr(settings, "BANK_TRANSFER_REMINDER_HOURS", 48) or 0)


def _send(order: Order, key: str, context: dict) -> bool:
    to_email = (getattr(order.user, "email", "") or "").strip()
    if not to_email:
        return False
    try:
        from notifications.services import send_templated_email

        return send_templated_email(
            template_key=key, to_email=to_email, language_code=order.customer_language,
            shop=getattr(order, "shop", None), context={"order": order, **context},
        ).ok
    except Exception:
        logger.exception("%s email failed for order %s", key, order.id)
        return False


def _intent(order: Order):
    return PaymentIntent.objects.filter(order=order).order_by("-id").first()


def _bank(order: Order) -> dict:
    """Mokėti likusią sumą pagal dabartinę užsakymo sumą (ops galėjo ją pakeisti);
    dalį galėjo padengti dovanų kortelė."""
    from decimal import Decimal

    from notifications.emails.order import bank_transfer_details

    pi = _intent(order)
    covered = getattr(pi, "gift_card_amount", None) or Decimal("0")
    return bank_transfer_details(order, amount=max(order.total_gross - covered, Decimal("0")))


def _claim(model, pk: int, field: str) -> bool:
    return bool(model.objects.filter(pk=pk, **{f"{field}__isnull": True})
                .update(**{field: timezone.now()}))


def send_order_received(order: Order) -> bool:
    """Iš karto po užsakymo, kai mokama pavedimu arba atsiimant (kortelės – `order_paid`)."""
    provider = getattr(_intent(order), "provider", "") or ""
    if provider not in (PaymentIntent.Provider.BANK_TRANSFER, PaymentIntent.Provider.COD):
        return False
    is_cod = provider == PaymentIntent.Provider.COD
    return _send(order, "order_received", {
        "is_cod": is_cod,
        "pay_hours": _bank_ttl_hours(),
        "bank": None if is_cod else _bank(order),
    })


def send_payment_reminders(*, now=None) -> int:
    """Neapmokėti pavedimai: vienas priminimas likus (TTL − REMINDER) val. iki atšaukimo."""
    hours = _reminder_hours()
    ttl = _bank_ttl_hours()
    if hours <= 0 or hours >= ttl:
        return 0
    now = now or timezone.now()
    ids = list(Order.objects.filter(
        status=Order.Status.PENDING, payment_status=Order.PaymentStatus.UNPAID,
        payment_reminder_sent_at__isnull=True,
        created_at__lt=now - timedelta(hours=hours),
        created_at__gt=now - timedelta(hours=ttl),
        payment_intent__provider=PaymentIntent.Provider.BANK_TRANSFER,
    ).values_list("id", flat=True))
    sent = 0
    for oid in ids:
        if not _claim(Order, oid, "payment_reminder_sent_at"):
            continue
        order = Order.objects.select_related("user", "shop").get(pk=oid)
        if _send(order, "payment_reminder", {
            "deadline": order.created_at + timedelta(hours=ttl),
            "bank": _bank(order),
        }):
            sent += 1
    return sent


def send_order_cancelled(order: Order, *, reason: str = "other") -> bool:
    """reason: unpaid | refunded | other."""
    if not _claim(Order, order.pk, "cancelled_email_sent_at"):
        return False
    return _send(order, "order_cancelled", {"reason": reason})


def send_refund_issued(surcharge: Surcharge) -> bool:
    if (surcharge.direction != Surcharge.Direction.REFUND
            or surcharge.status not in (Surcharge.Status.PAID, Surcharge.Status.RESOLVED)):
        return False
    if not _claim(Surcharge, surcharge.pk, "refund_emailed_at"):
        return False
    return _send(surcharge.order, "refund_issued", {
        "amount_gross": surcharge.amount_gross, "currency": surcharge.currency})


def send_return_update(ret: ReturnRequest) -> bool:
    key = {ReturnRequest.Status.RECEIVED: "return_received",
           ReturnRequest.Status.REJECTED: "return_rejected"}.get(ret.status)
    if key is None:
        return False
    lines = list(ret.lines.select_related("order_line").all())
    # Gauta: rodome tik užregistruotus kiekius; jei ops pažymėjo būseną be eilučių – prašytus.
    if key == "return_received" and any(rl.received_qty for rl in lines):
        qty = {rl.pk: rl.received_qty for rl in lines}
    else:
        qty = {rl.pk: rl.qty for rl in lines}
    return _send(ret.order, key, {
        "return_number": ret.number,
        "return_lines": [{"name": rl.order_line.name or rl.order_line.sku, "qty": qty[rl.pk]}
                         for rl in lines if qty[rl.pk] > 0],
    })


def on_commit(fn, *args, **kwargs) -> None:
    """Laiškas tik po sėkmingos transakcijos – atšaukta operacija laiško nesiunčia."""
    def run():
        try:
            fn(*args, **kwargs)
        except Exception:
            logger.exception("customer email %s failed", getattr(fn, "__name__", fn))
    transaction.on_commit(run)
