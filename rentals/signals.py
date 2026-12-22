from __future__ import annotations

from django.db.models.signals import post_save
from django.dispatch import receiver

from checkout.models import Order

from .models import RENTAL_SHIPPING_METHOD, RentalBooking


@receiver(post_save, sender=Order, dispatch_uid="rentals_order_cancelled")
def release_booking_on_order_cancel(sender, instance: Order, **kwargs):
    if instance.shipping_method != RENTAL_SHIPPING_METHOD or instance.status != Order.Status.CANCELLED:
        return
    from .services import cancel_booking_record

    for booking in RentalBooking.objects.filter(
            order_id=instance.id,
            status__in=[RentalBooking.Status.PENDING, RentalBooking.Status.CONFIRMED]):
        cancel_booking_record(booking, reason="order_cancelled")
