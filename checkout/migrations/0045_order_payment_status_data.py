# Duomenų perkėlimas atskirai nuo 0043: Postgres neleidžia atidėtų CREATE INDEX
# toje pačioje transakcijoje po UPDATE („pending trigger events“).

from django.db import migrations
from django.db.models import F, Sum


def forwards(apps, schema_editor):
    Order = apps.get_model("checkout", "Order")
    Surcharge = apps.get_model("checkout", "Surcharge")
    Order.objects.filter(status="pending_payment", payment_intent__status="succeeded").update(status="paid")
    Order.objects.filter(status="paid").update(
        status="processing", payment_status="paid", paid_at=F("updated_at"))
    Order.objects.filter(status="pending_payment", payment_intent__provider="cod").update(
        status="processing", payment_status="cod")
    Order.objects.filter(status="pending_payment").update(status="pending")
    Order.objects.filter(status="processing", delivery_status="delivered").update(status="completed")

    refunds = (
        Surcharge.objects.filter(
            direction="refund", status__in=["paid", "resolved"], order__payment_status="paid")
        .values("order_id").annotate(total=Sum("amount_gross"))
    )
    for row in refunds:
        order = Order.objects.get(pk=row["order_id"])
        if row["total"] and row["total"] > 0:
            order.payment_status = (
                "refunded" if row["total"] >= (order.total_gross or 0) else "partially_refunded")
            order.save(update_fields=["payment_status"])


def backwards(apps, schema_editor):
    Order = apps.get_model("checkout", "Order")
    Order.objects.filter(
        payment_status__in=["paid", "partially_refunded", "refunded"]
    ).exclude(status="cancelled").update(status="paid")
    Order.objects.filter(status__in=["pending", "processing", "completed"]).update(status="pending_payment")


class Migration(migrations.Migration):

    dependencies = [
        ('checkout', '0044_order_language_code'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
