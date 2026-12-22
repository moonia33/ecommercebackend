import datetime
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from accounts.jwt_utils import issue_access_token
from accounts.models import User
from api.models import Shop
from catalog.models import TaxClass, TaxRate
from checkout.models import Order, PaymentIntent, Surcharge
from shipping.models import Holiday

from . import services as svc
from .models import (
    RENTAL_SHIPPING_METHOD,
    RentalBlackout,
    RentalBooking,
    RentalItem,
    RentalPrice,
    RentalSettings,
    RentalUnit,
)

VNO = ZoneInfo("Europe/Vilnius")
NOW = datetime.datetime(2027, 5, 3, 9, 0, tzinfo=VNO)  # pirmadienis


def at(day, hour, minute=0):
    return datetime.datetime(2027, 5, day, hour, minute, tzinfo=VNO)


class FakeMontonio:
    def __init__(self):
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)
        return mock.Mock(uuid="m-1", payment_url="https://pay.example/1", raw_response={})


class RentalBase(TestCase):
    def setUp(self):
        tax, _ = TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        TaxRate.objects.create(tax_class=tax, country_code="LT", rate="0.21",
                               valid_from=datetime.date(2020, 1, 1), is_active=True)
        self.shop = Shop.objects.get_or_create(
            code="bz-lt", defaults={"name": "BZ", "primary_domain": "bz.test"})[0]
        self.cfg = RentalSettings.objects.create(shop=self.shop, is_enabled=True,
                                                 pickup_address="Radvilėnų pl. 1E, Kaunas",
                                                 staff_email="staff@bz.test")
        self.item = RentalItem.objects.create(shop=self.shop, slug="boatman", name="Boatman",
                                              deposit_gross=Decimal("300.00"), is_active=True,
                                              extra_day_gross=Decimal("25.00"))
        for days, price in ((1, "40.00"), (2, "70.00"), (3, "95.00")):
            RentalPrice.objects.create(item=self.item, days=days, price_gross=Decimal(price))
        self.unit = RentalUnit.objects.create(item=self.item, label="#1")
        self.user = User.objects.create_user(email="jonas@example.com", password="x")
        patcher = mock.patch("django.utils.timezone.now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)

    def book(self, pickup, ret, choice="minimum"):
        b, order, pi = svc.create_web_booking(
            cfg=self.cfg, item=self.item, user=self.user, pickup=pickup, ret=ret,
            payment_choice=choice, full_name="Jonas", phone="+37060000000")
        return b, order, pi

    def pay(self, order, pi):
        from checkout.order_state import mark_order_paid
        from checkout.services import finalize_paid_order

        pi.status = PaymentIntent.Status.SUCCEEDED
        pi.save()
        mark_order_paid(order)
        with self.captureOnCommitCallbacks(execute=True):
            finalize_paid_order(order_id=order.id)


class PricingAndSlotsTests(RentalBase):
    def test_price_tiers_and_extra_days(self):
        self.assertEqual(svc.price_for_days(self.item, 1), Decimal("40.00"))
        self.assertEqual(svc.price_for_days(self.item, 3), Decimal("95.00"))
        self.assertEqual(svc.price_for_days(self.item, 5), Decimal("145.00"))
        self.item.extra_day_gross = None
        self.item.save()
        with self.assertRaises(svc.RentalError):
            svc.price_for_days(self.item, 5)

    def test_days_counted_from_chosen_time(self):
        self.assertEqual(svc.rental_days(at(4, 10), at(5, 10), self.shop), 1)
        self.assertEqual(svc.rental_days(at(4, 10), at(5, 10, 30), self.shop), 2)
        self.assertEqual(svc.rental_days(at(4, 10), at(4, 16), self.shop), 1)

    def test_slot_rules(self):
        q = svc.quote(self.cfg, self.item, at(4, 10), at(6, 10))
        self.assertEqual((q.days, q.price_gross, q.min_prepay_gross, q.deposit_gross),
                         (2, Decimal("70.00"), Decimal("40.00"), Decimal("300.00")))
        cases = [
            (at(4, 9, 30), at(5, 10)),   # prieš 10:00
            (at(4, 10), at(5, 17, 30)),  # po 17:00
            (at(4, 10, 15), at(5, 10)),  # ne 30 min. žingsnis
            (at(8, 10), at(10, 10)),     # šeštadienis
            (at(3, 10), at(4, 10)),      # per vėlu (min. 2 val.)
            (at(5, 10), at(4, 10)),      # grąžinimas prieš atsiėmimą
        ]
        for pickup, ret in cases:
            with self.subTest(pickup=pickup, ret=ret), self.assertRaises(svc.RentalError):
                svc.quote(self.cfg, self.item, pickup, ret)

    def test_holidays_and_blackouts_close_days(self):
        Holiday.objects.create(date=datetime.date(2027, 5, 4), country_code="LT", name="X")
        RentalBlackout.objects.create(shop=self.shop, starts_on=datetime.date(2027, 5, 6),
                                      ends_on=datetime.date(2027, 5, 7))
        closed = svc.closed_dates(self.cfg, datetime.date(2027, 5, 3), datetime.date(2027, 5, 10))
        self.assertEqual([d.day for d in closed], [4, 6, 7, 8, 9])
        with self.assertRaises(svc.RentalError):
            svc.quote(self.cfg, self.item, at(4, 10), at(5, 10))


class BookingTests(RentalBase):
    def test_minimum_prepay_then_balance_surcharge(self):
        b, order, pi = self.book(at(4, 10), at(6, 10))
        self.assertEqual(order.shipping_method, RENTAL_SHIPPING_METHOD)
        self.assertEqual(order.total_gross, Decimal("70.00"))
        self.assertEqual(order.shipping_gross, Decimal("0.00"))
        self.assertEqual(pi.amount_gross, Decimal("40.00"))
        self.assertEqual(b.status, RentalBooking.Status.PENDING)
        line = order.lines.get()
        self.assertEqual((line.total_net, line.total_vat), (Decimal("57.85"), Decimal("12.15")))

        self.pay(order, pi)
        b.refresh_from_db()
        self.assertEqual(b.status, RentalBooking.Status.CONFIRMED)
        self.assertIsNotNone(b.confirmation_sent_at)
        charge = order.surcharges.get(status=Surcharge.Status.PENDING)
        self.assertEqual(charge.amount_gross, Decimal("30.00"))
        self.assertFalse(order.fulfillment_parts.exists())
        from checkout.returns import line_is_returnable
        self.assertFalse(line_is_returnable(line))

    def test_payment_for_staff_cancelled_booking_creates_no_balance(self):
        b, order, pi = self.book(at(4, 10), at(6, 10))
        svc.cancel_booking(b, reason="klientas paskambino")
        order.refresh_from_db()
        self.pay(order, pi)
        b.refresh_from_db()
        self.assertEqual(b.status, RentalBooking.Status.CANCELLED)
        self.assertFalse(order.surcharges.exists())
        self.assertTrue(b.events.filter(kind="conflict").exists())

    def test_full_prepay_has_no_balance(self):
        b, order, pi = self.book(at(4, 10), at(6, 10), choice="full")
        self.assertEqual(pi.amount_gross, Decimal("70.00"))
        self.pay(order, pi)
        self.assertFalse(order.surcharges.exists())

    def test_overlap_rejected_and_buffer_applied(self):
        self.book(at(4, 10), at(5, 10))
        with self.assertRaises(svc.RentalError) as ctx:
            self.book(at(5, 10), at(6, 10))  # 60 min. pertrauka po grąžinimo
        self.assertEqual(ctx.exception.status, 409)
        self.book(at(5, 11), at(6, 11))

    def test_db_constraint_blocks_overlap(self):
        b, _, _ = self.book(at(4, 10), at(5, 10))
        clone = RentalBooking(shop=self.shop, item=self.item, unit=self.unit, pickup_at=at(4, 12),
                              return_at=at(5, 12), blocked_until=at(5, 13), days=1,
                              price_gross=Decimal("40"), payment_choice="full")
        with self.assertRaises(IntegrityError), transaction.atomic():
            clone.save()
        b.status = RentalBooking.Status.CANCELLED
        b.save()
        clone.save()

    def test_second_unit_takes_parallel_booking(self):
        RentalUnit.objects.create(item=self.item, label="#2")
        b1, _, _ = self.book(at(4, 10), at(5, 10))
        b2, _, _ = self.book(at(4, 10), at(5, 10))
        self.assertNotEqual(b1.unit_id, b2.unit_id)
        av = svc.availability(self.cfg, self.item, datetime.date(2027, 5, 4), datetime.date(2027, 5, 5))
        self.assertEqual(len(av["busy"]), 1)

    def test_hold_expires_and_late_payment_reactivates(self):
        b, order, pi = self.book(at(4, 10), at(5, 10))
        with mock.patch("django.utils.timezone.now", return_value=NOW + datetime.timedelta(hours=1)):
            self.assertEqual(svc.expire_stale_holds(), 1)
        b.refresh_from_db()
        self.assertEqual(b.cancel_reason, "hold_expired")
        self.pay(order, pi)
        b.refresh_from_db()
        self.assertEqual(b.status, RentalBooking.Status.CONFIRMED)

    def test_cancelled_order_releases_booking_and_late_payment_revives(self):
        from checkout.order_state import mark_order_cancelled

        b, order, pi = self.book(at(4, 10), at(5, 10))
        mark_order_cancelled(order)
        b.refresh_from_db()
        self.assertEqual(b.status, RentalBooking.Status.CANCELLED)
        self.pay(order, pi)
        b.refresh_from_db()
        self.assertEqual(b.status, RentalBooking.Status.CONFIRMED)


class LifecycleTests(RentalBase):
    def setUp(self):
        super().setUp()
        self.b, self.order, pi = self.book(at(4, 10), at(6, 10))
        self.pay(self.order, pi)
        self.b.refresh_from_db()

    def test_pickup_requires_deposit_and_collects_balance(self):
        with self.assertRaises(svc.RentalError):
            svc.mark_picked_up(self.b)
        b = svc.mark_picked_up(self.b, deposit_received=True, balance_collected=True)
        self.assertEqual(b.status, RentalBooking.Status.PICKED_UP)
        self.assertEqual(b.deposit_status, RentalBooking.DepositStatus.HELD)
        s = self.order.surcharges.get()
        self.assertEqual((s.status, s.method), (Surcharge.Status.PAID, Surcharge.Method.STORE))

    def test_extend_reprices_and_return_completes_order(self):
        svc.mark_picked_up(self.b, deposit_received=True, balance_collected=True)
        b = svc.extend_booking(self.b, new_return_at=at(7, 10))
        self.assertEqual((b.days, b.price_gross), (3, Decimal("95.00")))
        self.order.refresh_from_db()
        self.assertEqual(self.order.total_gross, Decimal("95.00"))
        self.assertEqual(self.order.surcharges.get(status=Surcharge.Status.PENDING).amount_gross,
                         Decimal("25.00"))
        with self.assertRaises(svc.RentalError):
            svc.mark_returned(b, deposit_retained_gross=Decimal("50"))
        b = svc.mark_returned(b, balance_collected=True, deposit_retained_gross=Decimal("50"),
                              damage_notes="Įskilęs dangtis")
        self.assertEqual(b.deposit_status, RentalBooking.DepositStatus.RETAINED)
        self.order.refresh_from_db()
        self.assertEqual(self.order.delivery_status, Order.DeliveryStatus.DELIVERED)
        self.assertEqual(self.order.status, Order.Status.COMPLETED)

    def test_pickup_blocked_while_unit_still_out(self):
        prev = RentalBooking.objects.create(
            shop=self.shop, item=self.item, unit=self.unit, status=RentalBooking.Status.PICKED_UP,
            pickup_at=at(3, 10), return_at=at(3, 15), blocked_until=at(3, 16), days=1,
            price_gross=Decimal(40), payment_choice="full")
        with self.assertRaises(svc.RentalError) as ctx:
            svc.mark_picked_up(self.b, deposit_received=True)
        self.assertIn(f"#{prev.id}", ctx.exception.detail)

    def test_extend_conflict(self):
        other = RentalBooking.objects.create(
            shop=self.shop, item=self.item, unit=self.unit, status=RentalBooking.Status.CONFIRMED,
            pickup_at=at(7, 10), return_at=at(7, 15), blocked_until=at(7, 16), days=1,
            price_gross=Decimal("40"), payment_choice="full")
        with self.assertRaises(svc.RentalError) as ctx:
            svc.extend_booking(self.b, new_return_at=at(7, 12))
        self.assertIn(f"#{other.id}", ctx.exception.detail)

    def test_extend_cannot_shorten(self):
        with self.assertRaises(svc.RentalError):
            svc.extend_booking(self.b, new_return_at=at(5, 10))

    def test_reminders(self):
        with mock.patch("django.utils.timezone.now", return_value=at(4, 8)):
            self.assertEqual(svc.send_reminders()["pickup"], 1)
            self.assertEqual(svc.send_reminders()["pickup"], 0)
        RentalUnit.objects.create(item=self.item, label="#2")
        late, _, _ = self.book(at(5, 11), at(5, 15))  # užsakyta < 24 val. prieš – be priminimo
        late.status = RentalBooking.Status.CONFIRMED
        late.save()
        RentalBooking.objects.filter(pk=late.pk).update(created_at=at(4, 11, 30))
        with mock.patch("django.utils.timezone.now", return_value=at(4, 12)):
            self.assertEqual(svc.send_reminders()["pickup"], 0)
        svc.mark_picked_up(self.b, deposit_received=True)
        with mock.patch("django.utils.timezone.now", return_value=at(6, 8)):
            self.assertEqual(svc.send_reminders()["return"], 1)
            self.assertEqual(svc.send_reminders()["return"], 0)
        with mock.patch("django.utils.timezone.now", return_value=at(6, 11)):
            self.assertEqual(svc.send_reminders()["overdue"], 1)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True)
class ApiTests(RentalBase):
    def setUp(self):
        super().setUp()
        self.client.cookies["access_token"] = issue_access_token(user_id=self.user.id)

    def get(self, path, **kw):
        return self.client.get(f"/api/v1/rentals{path}", HTTP_HOST="bz.test", **kw)

    def test_disabled_shop_404(self):
        self.cfg.is_enabled = False
        self.cfg.save()
        self.assertEqual(self.get("/items").status_code, 404)

    def test_items_detail_quote(self):
        rows = self.get("/items").json()
        self.assertEqual(rows[0]["from_price_gross"], "40.00")
        detail = self.get("/items/boatman").json()
        self.assertEqual([p["days"] for p in detail["prices"]], [1, 2, 3])
        res = self.client.post("/api/v1/rentals/quote", {
            "item_slug": "boatman", "pickup_at": "2027-05-04T10:00", "return_at": "2027-05-06T10:00",
        }, content_type="application/json", HTTP_HOST="bz.test").json()
        self.assertEqual((res["days"], res["min_prepay_gross"]), (2, "40.00"))

    def test_book_redirects_to_montonio_with_prepay(self):
        fake = FakeMontonio()
        consents = [{"kind": d["kind"], "document_version": d["document_version"]}
                    for d in self.get("/consents").json()]
        with mock.patch("payments.montonio.create_order_payment", fake):
            res = self.client.post("/api/v1/rentals/bookings", {
                "item_slug": "boatman", "pickup_at": "2027-05-04T10:00",
                "return_at": "2027-05-06T10:00", "payment": "minimum", "full_name": "Jonas",
                "phone": "+37060000000", "consents": consents,
            }, content_type="application/json", HTTP_HOST="bz.test")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["redirect_url"], "https://pay.example/1")
        self.assertEqual(fake.calls[0]["amount_override"], Decimal("40.00"))
        order = Order.objects.get(id=res.json()["order_id"])
        self.assertEqual(order.consents.count(), len(consents))

    def test_book_requires_consents(self):
        res = self.client.post("/api/v1/rentals/bookings", {
            "item_slug": "boatman", "pickup_at": "2027-05-04T10:00",
            "return_at": "2027-05-06T10:00", "full_name": "Jonas", "phone": "1",
        }, content_type="application/json", HTTP_HOST="bz.test")
        self.assertEqual(res.status_code, 400)
        self.assertFalse(RentalBooking.objects.exists())


class OpsApiTests(RentalBase):
    def setUp(self):
        super().setUp()
        staff = User.objects.create_user(email="staff@example.com", password="x", is_staff=True)
        self.client.cookies["access_token"] = issue_access_token(user_id=staff.id)

    def post(self, path, data):
        return self.client.post(f"/api/v1/ops/rentals{path}", data, content_type="application/json")

    def test_requires_staff(self):
        self.client.cookies["access_token"] = issue_access_token(user_id=self.user.id)
        self.assertEqual(self.client.get("/api/v1/ops/rentals/items").status_code, 403)

    def test_item_requires_deposit_and_one_day_price(self):
        res = self.post(f"/items?shop_id={self.shop.id}", {"name": "Vulcan", "deposit_gross": "0"})
        self.assertEqual(res.status_code, 400)
        res = self.client.put(f"/api/v1/ops/rentals/items/{self.item.id}/prices",
                              {"prices": [{"days": 2, "price_gross": "70"}]},
                              content_type="application/json")
        self.assertEqual(res.status_code, 400)

    def test_admin_booking_pay_in_store(self):
        res = self.post("/bookings", {
            "item_id": self.item.id, "pickup_at": "2027-05-03T11:00", "return_at": "2027-05-04T11:00",
            "email": "Petras@Example.com", "full_name": "Petras", "phone": "+3706",
        })
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual((data["status"], data["balance_due_gross"]), ("confirmed", "40.00"))
        res = self.post(f"/bookings/{data['id']}/pickup",
                        {"deposit_received": True, "balance_collected": True})
        self.assertEqual(res.json()["balance_due_gross"], "0.00")
        order = Order.objects.get(id=data["order_id"])
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)
        self.assertEqual(User.objects.get(email="petras@example.com").rental_bookings.count(), 1)

    def test_calendar(self):
        self.book(at(4, 10), at(5, 10))
        res = self.client.get("/api/v1/ops/rentals/calendar",
                              {"date_from": "2027-05-03", "date_to": "2027-05-09",
                               "shop_id": self.shop.id})
        data = res.json()
        self.assertEqual(len(data["bookings"]), 1)
        self.assertEqual(data["closed_dates"], ["2027-05-08", "2027-05-09"])
