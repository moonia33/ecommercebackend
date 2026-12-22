from __future__ import annotations

from django.db import migrations

TASKS = [
    ("rentals.expire_holds", "rentals.tasks.expire_rental_holds_task", "*/5",
     "Atšaukia neapmokėtas nuomos rezervacijas po hold_minutes"),
    ("rentals.reminders", "rentals.tasks.send_rental_reminders_task", "*/15",
     "Nuomos priminimai klientams ir pranešimai darbuotojams apie vėlavimą"),
]


def seed(apps, schema_editor):
    CrontabSchedule = apps.get_model("django_celery_beat", "CrontabSchedule")
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    for name, task, minute, description in TASKS:
        cron, _ = CrontabSchedule.objects.get_or_create(
            minute=minute, hour="*", day_of_week="*", day_of_month="*", month_of_year="*",
            timezone="Europe/Vilnius")
        PeriodicTask.objects.update_or_create(
            name=name, defaults={"task": task, "crontab": cron, "description": description,
                                 "enabled": True})


def unseed(apps, schema_editor):
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    PeriodicTask.objects.filter(name__in=[t[0] for t in TASKS]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("rentals", "0001_initial"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
