"""Dalys, pažymėtos „Užsakyta“ be PO (senas „Rezervuota pas tiekėją“ arba
„Pažymėti užsakytu“ kortelėje), grąžinamos į „Reikia užsakyti“ ir dedamos į
tiekėjo krepšelį – kad būtų matomos tiekėjų užsakymuose."""
from __future__ import annotations

from django.core.management.base import BaseCommand
from django.db import transaction

from checkout import fulfillment as ff
from checkout import purchasing as pur
from checkout.models import FulfillmentPart


class Command(BaseCommand):
    help = "Move fulfillment parts marked ordered without a purchase order into the supplier cart."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Change data (default: dry run).")

    def handle(self, *args, **options):
        apply = bool(options.get("apply"))
        parts = (FulfillmentPart.objects
                 .filter(status=FulfillmentPart.Status.ORDERED, route__in=ff.SUPPLIER_ROUTES,
                         warehouse__isnull=False)
                 .select_related("order", "warehouse").order_by("id"))
        found = 0
        for part in parts:
            if any(int(ln.qty_received) for ln in part.lines.all()):
                continue
            if pur._uncovered_by_sent(part) == 0:
                continue
            found += 1
            label = f"order #{part.order_id} part {part.id} ({part.warehouse.code})"
            if not apply:
                self.stdout.write(f"would move {label}")
                continue
            with transaction.atomic():
                locked = FulfillmentPart.objects.select_for_update(of=("self",)).select_related(
                    "order", "warehouse").get(id=part.id)
                ff.reset_to_order(locked, reason="Ordered without purchase order")
                try:
                    po = pur.add_to_cart(warehouse=locked.warehouse,
                                         order_line_ids=[ln.id for ln in locked.lines.all()])
                    self.stdout.write(f"moved {label} -> {po.number}")
                except pur.PurchasingError as exc:
                    self.stdout.write(f"reset {label} (not added to cart: {exc})")
        self.stdout.write(f"{'Moved' if apply else 'Found'} {found} part(s).")
