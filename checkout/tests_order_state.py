from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from checkout.models import Order, PaymentIntent, Surcharge
from checkout.order_state import (
    mark_order_cancelled,
    mark_order_cod,
    mark_order_paid,
    refresh_refund_status,
)


class OrderStateTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(email="os@example.com", password="x")

    def _order(self, **kw):
        return Order.objects.create(user=self.user, total_gross=Decimal("100.00"), **kw)

    def test_paid_moves_pending_to_processing(self):
        o = self._order()
        mark_order_paid(o)
        o.refresh_from_db()
        self.assertEqual((o.status, o.payment_status), ("processing", "paid"))
        self.assertIsNotNone(o.paid_at)

    def test_cod_is_processing_not_unpaid(self):
        o = self._order()
        mark_order_cod(o)
        o.refresh_from_db()
        self.assertEqual((o.status, o.payment_status), ("processing", "cod"))

    def test_delivered_completes_processing_order(self):
        o = self._order()
        mark_order_paid(o)
        o.delivery_status = Order.DeliveryStatus.DELIVERED
        o.save(update_fields=["delivery_status", "updated_at"])
        o.refresh_from_db()
        self.assertEqual(o.status, "completed")

    def test_delivered_does_not_complete_unpaid_pending(self):
        o = self._order()
        o.delivery_status = Order.DeliveryStatus.DELIVERED
        o.save()
        o.refresh_from_db()
        self.assertEqual(o.status, "pending")

    def test_cancel_paid_with_refund(self):
        o = self._order()
        mark_order_paid(o)
        mark_order_cancelled(o, refunded=True)
        o.refresh_from_db()
        self.assertEqual((o.status, o.payment_status), ("cancelled", "refunded"))

    def _paid(self, amount="100.00"):
        o = self._order()
        PaymentIntent.objects.create(
            order=o, provider=PaymentIntent.Provider.MONTONIO, status=PaymentIntent.Status.SUCCEEDED,
            currency="EUR", amount_gross=Decimal(amount))
        mark_order_paid(o)
        return o

    def test_refund_after_reduction_is_partial(self):
        o = self._paid()
        Order.objects.filter(pk=o.pk).update(total_gross=Decimal("30.00"))
        o.refresh_from_db()
        Surcharge.objects.create(
            order=o, direction=Surcharge.Direction.REFUND, amount_gross=Decimal("70.00"),
            status=Surcharge.Status.RESOLVED)
        refresh_refund_status(o)
        o.refresh_from_db()
        self.assertEqual(o.payment_status, "partially_refunded")

    def test_refund_surcharges(self):
        o = self._paid()
        Surcharge.objects.create(
            order=o, direction=Surcharge.Direction.REFUND, amount_gross=Decimal("30.00"),
            status=Surcharge.Status.RESOLVED)
        refresh_refund_status(o)
        o.refresh_from_db()
        self.assertEqual(o.payment_status, "partially_refunded")
        Surcharge.objects.create(
            order=o, direction=Surcharge.Direction.REFUND, amount_gross=Decimal("70.00"),
            status=Surcharge.Status.RESOLVED)
        refresh_refund_status(o)
        o.refresh_from_db()
        self.assertEqual(o.payment_status, "refunded")

    def test_late_payment_revives_cancelled_order(self):
        o = self._order(status=Order.Status.CANCELLED)
        mark_order_paid(o)
        o.refresh_from_db()
        self.assertEqual((o.status, o.payment_status), (Order.Status.PROCESSING, Order.PaymentStatus.PAID))



class OrderLanguageTests(TestCase):
    def setUp(self):
        from api.models import Shop

        self.user = get_user_model().objects.create_user(email="ol@example.com", password="x")
        self.shop = Shop.objects.create(code="pl", name="PL", primary_domain="pl.local",
                                        default_language_code="lt")

    def test_customer_language_prefers_order(self):
        o = Order.objects.create(user=self.user, shop=self.shop, language_code="pl")
        self.assertEqual(o.customer_language, "pl")

    def test_customer_language_falls_back_to_shop_then_lt(self):
        self.assertEqual(Order.objects.create(user=self.user, shop=self.shop).customer_language, "lt")
        self.assertEqual(Order.objects.create(user=self.user).customer_language, "lt")

    def test_surcharge_email_uses_order_language(self):
        from unittest import mock

        from checkout.surcharges import send_surcharge_email

        o = Order.objects.create(user=self.user, shop=self.shop, language_code="en")
        s = Surcharge.objects.create(order=o, amount_gross=Decimal("5.00"))
        with mock.patch("notifications.services.send_templated_email") as send:
            send.return_value = mock.Mock(ok=True)
            send_surcharge_email(surcharge=s)
        self.assertEqual(send.call_args.kwargs["language_code"], "en")
