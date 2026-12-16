from __future__ import annotations

from django.core.management.base import BaseCommand

from pricing.currency import sync_ecb_rates


class Command(BaseCommand):
    help = "Sync EUR reference exchange rates from ECB daily XML feed."

    def handle(self, *args, **options):
        res = sync_ecb_rates()
        self.stdout.write(
            self.style.SUCCESS(f"ECB rates ({res['date']}): {res['updated']}")
        )
