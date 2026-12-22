from __future__ import annotations

from celery import shared_task


@shared_task(name="rentals.tasks.expire_rental_holds_task")
def expire_rental_holds_task() -> int:
    from .services import expire_stale_holds

    return expire_stale_holds()


@shared_task(name="rentals.tasks.send_rental_reminders_task")
def send_rental_reminders_task() -> dict:
    from .services import send_reminders

    return send_reminders()
