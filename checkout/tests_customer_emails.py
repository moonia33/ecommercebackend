from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from checkout.customer_emails import (
    send_order_cancelled,
    send_payment_reminders,
    send_refund_issued,
)
from checkout.models import Order, PaymentIntent, Surcharge
from notifications.models import OutboundEmail


@override_settings(INVENTORY_RESERVATION_TTL_HOURS_BANK_TRANSFER=72, BANK_TRANSFER_REMINDER_HOURS=48)
class CustomerPaymentEmailTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(email="ce@example.com", password="x")

    def _order(self, *, age_hours=0, provider=PaymentIntent.Provider.BANK_TRANSFER, **kw):
        o = Order.objects.create(user=self.user, total_gross=Decimal("50.00"), language_code="lv", **kw)
        Order.objects.filter(pk=o.pk).update(created_at=timezone.now() - timedelta(hours=age_hours))
        PaymentIntent.objects.create(order=o, provider=provider, amount_gross=Decimal("50.00"))
        o.refresh_from_db()
        return o

    def _mails(self, key):
        return OutboundEmail.objects.filter(template_key=key, to_email=self.user.email)

    def test_reminder_once_inside_window(self):
        due = self._order(age_hours=50)
        self._order(age_hours=10)  # per anksti
        self._order(age_hours=80)  # jau atšaukiamas
        self._order(age_hours=50, provider=PaymentIntent.Provider.MONTONIO)
        self.assertEqual(send_payment_reminders(), 1)
        self.assertEqual(send_payment_reminders(), 0)
        mail = self._mails("payment_reminder").get()
        self.assertEqual(mail.language_code, "lv")
        self.assertIn(f"Nr. {due.id}", mail.subject)
        self.assertIn("50,00", mail.body_text)
        cutoff = timezone.localtime(due.created_at + timedelta(hours=72))
        self.assertIn(f"{cutoff:%H:%M}", mail.body_text)

    def test_reminder_uses_current_order_total(self):
        o = self._order(age_hours=50)
        from checkout.surcharges import reconcile_order_balance

        o.total_gross = Decimal("62.40")
        o.save(update_fields=["total_gross"])
        reconcile_order_balance(order=o)
        self.assertEqual(o.payment_intent.__class__.objects.get(order=o).amount_gross, Decimal("62.40"))
        send_payment_reminders()
        self.assertIn("62,40", self._mails("payment_reminder").get().body_text)

    def test_zero_balance_after_edit_marks_order_paid(self):
        from checkout.models import OrderEvent
        from checkout.surcharges import reconcile_order_balance

        o = self._order(age_hours=50)
        PaymentIntent.objects.filter(order=o).update(
            gift_card_amount=Decimal("20.00"), amount_gross=Decimal("30.00"))
        o.total_gross = Decimal("20.00")
        o.save(update_fields=["total_gross"])
        reconcile_order_balance(order=o)
        o.refresh_from_db()
        self.assertEqual(o.payment_status, Order.PaymentStatus.PAID)
        self.assertNotIn(o.status, (Order.Status.PENDING, Order.Status.CANCELLED))
        self.assertEqual(PaymentIntent.objects.get(order=o).status, PaymentIntent.Status.SUCCEEDED)
        self.assertTrue(OrderEvent.objects.filter(order=o, name="zero_balance_auto_paid").exists())
        self.assertEqual(send_payment_reminders(), 0)
        self.assertEqual(self._mails("order_paid").count(), 1)

    def test_remaining_balance_keeps_order_pending(self):
        from checkout.surcharges import reconcile_order_balance

        o = self._order(age_hours=50)
        PaymentIntent.objects.filter(order=o).update(gift_card_amount=Decimal("20.00"))
        o.total_gross = Decimal("20.01")
        o.save(update_fields=["total_gross"])
        reconcile_order_balance(order=o)
        o.refresh_from_db()
        self.assertEqual(o.payment_status, Order.PaymentStatus.UNPAID)
        self.assertEqual(PaymentIntent.objects.get(order=o).amount_gross, Decimal("0.01"))

    def test_zero_balance_ignores_cancelled_order(self):
        from checkout.surcharges import reconcile_order_balance

        o = self._order(age_hours=80, status=Order.Status.CANCELLED)
        o.total_gross = Decimal("0.00")
        o.save(update_fields=["total_gross"])
        reconcile_order_balance(order=o)
        o.refresh_from_db()
        self.assertEqual(o.status, Order.Status.CANCELLED)
        self.assertEqual(PaymentIntent.objects.get(order=o).status, PaymentIntent.Status.PENDING)

    def test_zero_balance_rechecks_locked_total(self):
        from checkout.surcharges import _settle_zero_balance

        o = self._order(age_hours=50)
        PaymentIntent.objects.filter(order=o).update(
            gift_card_amount=Decimal("20.00"), amount_gross=Decimal("0.00"))
        _settle_zero_balance(o)
        o.refresh_from_db()
        self.assertEqual(o.payment_status, Order.PaymentStatus.UNPAID)
        self.assertEqual(PaymentIntent.objects.get(order=o).status, PaymentIntent.Status.PENDING)

    def test_zero_balance_then_higher_total_charges_only_difference(self):
        from checkout.surcharges import reconcile_order_balance

        o = self._order(age_hours=50)
        PaymentIntent.objects.filter(order=o).update(gift_card_amount=Decimal("20.00"))
        o.total_gross = Decimal("20.00")
        o.save(update_fields=["total_gross"])
        reconcile_order_balance(order=o)
        o.refresh_from_db()
        o.total_gross = Decimal("25.00")
        o.save(update_fields=["total_gross"])
        charge = reconcile_order_balance(order=o)
        self.assertEqual(charge.direction, Surcharge.Direction.CHARGE)
        self.assertEqual(charge.amount_gross, Decimal("5.00"))

    def test_total_below_gift_card_creates_refund(self):
        from checkout.surcharges import reconcile_order_balance

        o = self._order(age_hours=50)
        PaymentIntent.objects.filter(order=o).update(gift_card_amount=Decimal("20.00"))
        o.total_gross = Decimal("15.00")
        o.save(update_fields=["total_gross"])
        refund = reconcile_order_balance(order=o)
        o.refresh_from_db()
        self.assertEqual(o.payment_status, Order.PaymentStatus.PAID)
        self.assertEqual(refund.direction, Surcharge.Direction.REFUND)
        self.assertEqual(refund.amount_gross, Decimal("5.00"))

    def test_negative_total_refunds_at_most_collected(self):
        from checkout.surcharges import reconcile_order_balance

        o = self._order(age_hours=50)
        PaymentIntent.objects.filter(order=o).update(gift_card_amount=Decimal("20.00"))
        o.total_gross = Decimal("-5.00")
        o.save(update_fields=["total_gross"])
        refund = reconcile_order_balance(order=o)
        self.assertEqual(refund.amount_gross, Decimal("20.00"))

        o2 = self._order(age_hours=50)
        o2.total_gross = Decimal("-5.00")
        o2.save(update_fields=["total_gross"])
        self.assertIsNone(reconcile_order_balance(order=o2))

    def test_admin_edit_cancels_stale_refund(self):
        from checkout.surcharges import reconcile_after_admin_edit

        o = self._order(age_hours=50)
        PaymentIntent.objects.filter(order=o).update(gift_card_amount=Decimal("20.00"))
        o.total_gross = Decimal("15.00")
        o.save(update_fields=["total_gross"])
        reconcile_after_admin_edit(o)
        refund = o.surcharges.get(direction=Surcharge.Direction.REFUND)
        self.assertEqual(refund.amount_gross, Decimal("5.00"))
        o.total_gross = Decimal("20.00")
        o.save(update_fields=["total_gross"])
        reconcile_after_admin_edit(o)
        refund.refresh_from_db()
        self.assertEqual(refund.status, Surcharge.Status.CANCELLED)
        o.total_gross = Decimal("12.00")
        o.save(update_fields=["total_gross"])
        reconcile_after_admin_edit(o)
        pending = o.surcharges.get(
            direction=Surcharge.Direction.REFUND, status=Surcharge.Status.PENDING)
        self.assertEqual(pending.amount_gross, Decimal("8.00"))

    def test_expired_bank_transfer_gets_cancel_email_gateway_silent(self):
        from checkout.services import expire_pending_payment_reservations

        bank = self._order(age_hours=80)
        self._order(age_hours=80, provider=PaymentIntent.Provider.MONTONIO)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(expire_pending_payment_reservations(), 2)
        mail = self._mails("order_cancelled").get()
        self.assertIn(str(bank.id), mail.subject)
        self.assertIn("apmaksu", mail.body_text)

    def test_cancel_email_once(self):
        o = self._order()
        self.assertTrue(send_order_cancelled(o, reason="other"))
        self.assertFalse(send_order_cancelled(o, reason="other"))
        self.assertEqual(self._mails("order_cancelled").count(), 1)

    def test_refund_email_once_for_settled_refund(self):
        from checkout.surcharges import mark_surcharge_paid

        o = self._order(payment_status=Order.PaymentStatus.PAID)
        s = Surcharge.objects.create(order=o, direction=Surcharge.Direction.REFUND,
                                     amount_gross=Decimal("12.00"))
        self.assertFalse(send_refund_issued(s))  # dar laukia
        with self.captureOnCommitCallbacks(execute=True):
            mark_surcharge_paid(surcharge=s)
        s.refresh_from_db()
        self.assertFalse(send_refund_issued(s))
        mail = self._mails("refund_issued").get()
        self.assertIn("12,00", mail.body_text)

    def test_charge_surcharge_never_sends_refund_email(self):
        o = self._order()
        s = Surcharge.objects.create(order=o, amount_gross=Decimal("5.00"),
                                     status=Surcharge.Status.PAID)
        self.assertFalse(send_refund_issued(s))
