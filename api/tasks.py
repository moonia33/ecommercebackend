from __future__ import annotations

from celery import shared_task


@shared_task(name="api.tasks.sync_ecb_rates_task")
def sync_ecb_rates_task() -> dict:
    from pricing.currency import sync_ecb_rates

    return sync_ecb_rates()
