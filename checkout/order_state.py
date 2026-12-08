"""Order lifecycle / payment transitions.

`Order.status` answers "is the order alive and where is it in processing",
`Order.payment_status` answers "did we get the money". Every code path that
changes either goes through these helpers so the two axes stay consistent.
"""
from __future__ import annotations

from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from checkout.models import Order, PaymentIntent, Surcharge


def _emit(order: Order, event: str) -> None:
    from notifications.plunk import emit_order

    if order.pk:
        emit_order(order.pk, event)


def mark_order_paid(order: Order, *, save: bool = True) -> list[str]:
    if order.payment_status not in Order.PAID_PAYMENT_STATUSES:
        _emit(order, "paid")
    fields = ["payment_status", "paid_at", "updated_at"]
    order.payment_status = Order.PaymentStatus.PAID
    if order.paid_at is None:
        order.paid_at = timezone.now()
    # Late payment after reservation expiry revives the cancelled order.
    revived = order.status == Order.Status.CANCELLED
    if order.status in (Order.Status.PENDING, Order.Status.CANCELLED):
        order.status = Order.Status.PROCESSING
        fields.append("status")
    if save:
        order.save(update_fields=fields)
        if revived:
            from checkout.fulfillment import sync_fulfillment_parts
            sync_fulfillment_parts(order)
    return fields


def mark_order_cod(order: Order, *, save: bool = True) -> list[str]:
    """Pay-on-delivery: nothing to wait for, the order goes to packing."""
    fields = ["payment_status", "updated_at"]
    order.payment_status = Order.PaymentStatus.COD
    if order.status == Order.Status.PENDING:
        order.status = Order.Status.PROCESSING
        fields.append("status")
    if save:
        order.save(update_fields=fields)
    return fields


def mark_order_cancelled(order: Order, *, refunded: bool = False, save: bool = True) -> list[str]:
    fields = ["status", "updated_at"]
    if order.status != Order.Status.CANCELLED:
        _emit(order, "cancelled")
    order.status = Order.Status.CANCELLED
    if refunded and order.payment_status in Order.PAID_PAYMENT_STATUSES:
        order.payment_status = Order.PaymentStatus.REFUNDED
        fields.append("payment_status")
        _emit(order, "refunded")
    elif order.payment_status == Order.PaymentStatus.COD:
        order.payment_status = Order.PaymentStatus.UNPAID
        fields.append("payment_status")
    if save:
        order.save(update_fields=fields)
        from checkout.fulfillment import cancel_open_parts
        cancel_open_parts(order)
    return fields


def refresh_refund_status(order: Order, *, save: bool = True) -> list[str]:
    """Paid order + settled refund surcharges → partially_refunded / refunded."""
    if order.payment_status not in (
        *Order.PAID_PAYMENT_STATUSES,
        Order.PaymentStatus.REFUNDED,
    ):
        return []
    from checkout.surcharges import paid_amount_gross

    refunded = order.surcharges.filter(
        direction=Surcharge.Direction.REFUND,
        status__in=[Surcharge.Status.PAID, Surcharge.Status.RESOLVED],
    ).aggregate(total=Sum("amount_gross"))["total"] or Decimal("0")
    # Compare with what the merchant still holds, not the (possibly reduced)
    # order total: gift-card part of a split payment is held too.
    held = paid_amount_gross(order=order) + (
        PaymentIntent.objects.filter(order=order, status=PaymentIntent.Status.SUCCEEDED)
        .exclude(provider=PaymentIntent.Provider.GIFT_CARD)
        .aggregate(total=Sum("gift_card_amount"))["total"] or Decimal("0")
    )
    if refunded <= 0:
        new = Order.PaymentStatus.PAID
    elif held <= 0:
        new = Order.PaymentStatus.REFUNDED
    else:
        new = Order.PaymentStatus.PARTIALLY_REFUNDED
    if new == order.payment_status:
        return []
    if new == Order.PaymentStatus.REFUNDED:
        _emit(order, "refunded")
    order.payment_status = new
    if save:
        order.save(update_fields=["payment_status", "updated_at"])
    return ["payment_status", "updated_at"]


def initial_state_for_provider(provider: str) -> tuple[str, str]:
    if provider == PaymentIntent.Provider.COD:
        return Order.Status.PROCESSING, Order.PaymentStatus.COD
    return Order.Status.PENDING, Order.PaymentStatus.UNPAID
