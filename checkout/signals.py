from __future__ import annotations

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

_FULFILLMENT_ONLY_FIELDS = {"fulfillment_part", "qty_received"}


@receiver([post_save, post_delete], sender="checkout.OrderLine")
def orderline_fulfillment_eta(sender, instance, **kwargs):
    """Keep order fulfillment_mode, fulfillment parts + ETA in sync with its lines."""
    from checkout.fulfillment import sync_fulfillment_parts
    from checkout.services import (
        recompute_order_delivery_eta,
        recompute_order_fulfillment_mode,
    )

    update_fields = kwargs.get("update_fields")
    if update_fields and set(update_fields) <= _FULFILLMENT_ONLY_FIELDS:
        return

    order = instance.order
    recompute_order_fulfillment_mode(order=order)
    recompute_order_delivery_eta(order=order)
    sync_fulfillment_parts(order)
