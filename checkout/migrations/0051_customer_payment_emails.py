from django.db import migrations, models


def forward(apps, schema_editor):
    CrontabSchedule = apps.get_model("django_celery_beat", "CrontabSchedule")
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    hourly, _ = CrontabSchedule.objects.get_or_create(
        minute="15", hour="8-20", day_of_week="*", day_of_month="*",
        month_of_year="*", timezone="Europe/Vilnius",
    )
    PeriodicTask.objects.update_or_create(
        name="checkout.send_payment_reminders",
        defaults={
            "task": "checkout.tasks.send_payment_reminders_task",
            "crontab": hourly,
            "description": "Klientui: priminimas apmokėti pavedimą (vieną kartą)",
            "enabled": True,
        },
    )


def backward(apps, schema_editor):
    apps.get_model("django_celery_beat", "PeriodicTask").objects.filter(
        name="checkout.send_payment_reminders").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("checkout", "0050_customer_tracking"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="payment_reminder_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="order",
            name="cancelled_email_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="surcharge",
            name="refund_emailed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(forward, backward),
    ]
