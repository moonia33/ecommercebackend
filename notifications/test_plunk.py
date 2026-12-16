from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from api.models import Shop, ShopPlunkConfig

from checkout.models import Order, PaymentIntent
from checkout.order_state import mark_order_cancelled, mark_order_paid
from notifications import plunk
from notifications.models import PlunkEvent

PLUNK = dict(PLUNK_API_URL="https://plunk.test", PLUNK_PUBLIC_KEY="pk_test", PLUNK_SECRET_KEY="",
             PLUNK_SHOP_CODE="bz", PLUNK_DOUBLE_OPTIN=False, ALLOWED_HOSTS=["*"])


def _money(v):
    return SimpleNamespace(gross=Decimal(v))


def _resp(status, body=None):
    return SimpleNamespace(status_code=status, text="", json=lambda: body or {})


@override_settings(**PLUNK)
class PlunkEventTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(email="pl@example.com", password="x",
                                                         first_name="Ona")

    def _order(self, **kw):
        o = Order.objects.create(user=self.user, total_gross=Decimal("40.00"), language_code="lv", **kw)
        PaymentIntent.objects.create(order=o, provider=PaymentIntent.Provider.BANK_TRANSFER,
                                     amount_gross=Decimal("40.00"))
        return o

    @override_settings(PLUNK_PUBLIC_KEY="")
    def test_disabled_without_key(self):
        self.assertFalse(plunk.enqueue("cart.updated", "a@example.com", {}))
        self.assertFalse(PlunkEvent.objects.exists())

    def test_invalid_email_skipped(self):
        self.assertFalse(plunk.enqueue("cart.updated", "not-an-email", {}))

    def test_order_lifecycle_once_after_commit(self):
        o = self._order()
        with self.captureOnCommitCallbacks(execute=True) as cbs:
            plunk.emit_order(o.id, "placed")
            plunk.emit_order(o.id, "placed")
            self.assertFalse(PlunkEvent.objects.exists())
        self.assertEqual(len(cbs), 2)
        ev = PlunkEvent.objects.get()
        self.assertEqual(ev.event, "order.placed")
        self.assertEqual(ev.dedupe_key, f"order:{o.id}:placed")
        ev.data = plunk._body(ev)["data"]
        self.assertEqual(ev.data["locale"], "lv")
        self.assertEqual(ev.data["shopCode"], "bz")
        self.assertEqual(ev.data["cartItemsCount"], 0)
        self.assertEqual(ev.data["order"]["persistent"], False)
        self.assertEqual(ev.data["order"]["value"]["total"], 40.0)
        self.assertTrue(ev.data["order"]["value"]["isFirstOrder"])

        with self.captureOnCommitCallbacks(execute=True):
            mark_order_paid(o)
            mark_order_paid(o)
        paid = PlunkEvent.objects.get(event="order.paid")
        paid.data = plunk._body(paid)["data"]
        self.assertEqual(paid.data["ordersCount"], 1)
        self.assertEqual(paid.data["lastOrderStatus"], "paid")
        self.assertTrue(paid.data["isCustomer"])

        with self.captureOnCommitCallbacks(execute=True):
            mark_order_cancelled(o, refunded=True)
        self.assertEqual(set(PlunkEvent.objects.values_list("event", flat=True)),
                         {"order.placed", "order.paid", "order.cancelled", "order.refunded"})

    def test_refund_payload_reads_saved_state(self):
        o = self._order(payment_status=Order.PaymentStatus.PAID)
        # Įvykis sukuriamas prieš išsaugojimą (kaip be tranzakcijos), duomenys – siunčiant.
        with self.captureOnCommitCallbacks() as cbs:
            mark_order_cancelled(o, refunded=True, save=False)
        for cb in cbs:
            cb()
        o.save()
        ev = PlunkEvent.objects.get(event="order.refunded")
        with patch.object(plunk, "_request", return_value=_resp(202)) as req:
            plunk.flush()
        data = req.call_args.kwargs["json"]["data"]
        self.assertEqual(data["lastOrderStatus"], "refunded")
        self.assertEqual(data["ordersCount"], 0)
        ev.refresh_from_db()
        self.assertEqual(ev.data["order"]["value"]["id"], o.id)

    def test_cart_collapses_pending(self):
        item = SimpleNamespace(variant_id=7, sku="S7", name="Ritė", variant_name="2000", product_slug="rite",
                               image=None, unit_price=_money("10.00"), compare_at_price=None, qty=2,
                               line_total=_money("20.00"))
        out = SimpleNamespace(items=[item], items_total=_money("20.00"), currency="EUR")
        plunk.cart_updated(user=self.user, cart_id=5, cart_out=out, lang="pl")
        out.items_total = _money("10.00")
        item.qty = 1
        plunk.cart_updated(user=self.user, cart_id=5, cart_out=out, lang="pl")
        ev = PlunkEvent.objects.get()
        self.assertEqual(ev.data["cartItemsCount"], 1)
        self.assertEqual(ev.data["cartTotal"], 10.0)
        self.assertEqual(ev.data["cart"]["value"]["items"][0]["sku"], "S7")
        self.assertEqual(ev.collapse_key, "cart:5")

    def test_newsletter_api_emits_subscribe_and_unsubscribe(self):
        c = Client()
        with self.captureOnCommitCallbacks(execute=True):
            c.post("/api/v1/newsletter/subscribe", data={"email": "NL@example.com"},
                   content_type="application/json", HTTP_HOST="ops.local")
        ev = PlunkEvent.objects.get()
        self.assertEqual((ev.event, ev.email, ev.subscribed), ("newsletter.subscribed", "nl@example.com", True))
        with self.captureOnCommitCallbacks(execute=True):
            c.post("/api/v1/newsletter/unsubscribe", data={"email": "nl@example.com"},
                   content_type="application/json", HTTP_HOST="ops.local")
        self.assertTrue(PlunkEvent.objects.filter(event="newsletter.unsubscribed", subscribed=False).exists())

    @override_settings(PLUNK_DOUBLE_OPTIN=True)
    def test_doi_signup(self):
        plunk.newsletter_signup("doi@example.com")
        ev = PlunkEvent.objects.get()
        self.assertEqual((ev.event, ev.subscribed), ("newsletter.signup_requested", False))

    @override_settings(PLUNK_DOUBLE_OPTIN=True, PLUNK_SECRET_KEY="sk_test")
    def test_doi_does_not_unsubscribe_existing_contact(self):
        plunk.newsletter_signup("doi@example.com")
        calls = []

        def fake(method, path, key, *, json=None, idempotency_key=""):
            calls.append((method, json))
            if method == "GET":
                return _resp(200, {"data": [{"email": "doi@example.com", "subscribed": True}]})
            return _resp(200)

        with patch.object(plunk, "_request", side_effect=fake):
            self.assertEqual(plunk.flush(), 1)
        self.assertNotIn("subscribed", calls[-1][1])
        self.assertEqual(PlunkEvent.objects.get().status, PlunkEvent.Status.SENT)

    def test_flush_retry_and_failure(self):
        plunk.enqueue("cart.updated", "a@example.com", {"x": 1})
        plunk.enqueue("cart.updated", "b@example.com", {"x": 2})
        plunk.enqueue("cart.updated", "c@example.com", {"x": 3})
        replies = iter([_resp(202), _resp(503), _resp(400)])
        with patch.object(plunk, "_request", side_effect=lambda *a, **k: next(replies)) as req:
            self.assertEqual(plunk.flush(), 3)
        _, kwargs = req.call_args_list[0]
        self.assertEqual(kwargs["json"], {"event": "cart.updated", "email": "a@example.com", "data": {"x": 1}})
        a, b, c = PlunkEvent.objects.order_by("id")
        self.assertEqual(kwargs["idempotency_key"], str(a.uuid))
        self.assertEqual(a.status, PlunkEvent.Status.SENT)
        self.assertEqual((b.status, b.attempts), (PlunkEvent.Status.PENDING, 1))
        self.assertGreater(b.next_attempt_at, b.updated_at)
        self.assertEqual(c.status, PlunkEvent.Status.FAILED)
        with patch.object(plunk, "_request") as req:
            self.assertEqual(plunk.flush(), 0)  # b dar laukia backoff
            req.assert_not_called()

    def test_network_error_retries(self):
        plunk.enqueue("cart.updated", "a@example.com", {})
        with patch.object(plunk, "_request", side_effect=OSError("down")):
            plunk.flush()
        ev = PlunkEvent.objects.get()
        self.assertEqual(ev.status, PlunkEvent.Status.PENDING)
        self.assertIn("down", ev.last_error)

    def test_public_unsubscribe_unknown_email_not_forwarded(self):
        with self.captureOnCommitCallbacks(execute=True):
            Client().post("/api/v1/newsletter/unsubscribe", data={"email": "stranger@example.com"},
                          content_type="application/json", HTTP_HOST="ops.local")
        self.assertFalse(PlunkEvent.objects.exists())

    def test_reassigned_order_keeps_minimal_payload(self):
        o = self._order()
        with self.captureOnCommitCallbacks(execute=True):
            plunk.emit_order(o.id, "placed")
        other = get_user_model().objects.create_user(email="other@example.com", password="x")
        Order.objects.filter(pk=o.pk).update(user=other)
        ev = PlunkEvent.objects.get()
        self.assertEqual(plunk._body(ev)["data"], {"orderId": o.id})

    def _shop_with_project(self, **kw):
        shop = Shop.objects.create(code="ifisher_pl", name="iFisher", primary_domain="ifisher.test",
                                   default_language_code="pl")
        ShopPlunkConfig.objects.create(shop=shop, public_key="pk_pl", **kw)
        return shop

    def test_shop_project_gets_its_events(self):
        shop = self._shop_with_project(api_url="https://plunk-pl.test")
        self.assertTrue(plunk.enqueue("cart.updated", "a@example.com", {"x": 1}, shop=shop))
        plunk.enqueue("cart.updated", "b@example.com", {"x": 2})
        with patch.object(plunk, "_request", return_value=_resp(202)) as req:
            self.assertEqual(plunk.flush(), 2)
        (pl_args, _), (env_args, _) = req.call_args_list
        self.assertEqual(pl_args[1:], ("https://plunk-pl.test/v1/track", "pk_pl"))
        self.assertEqual(env_args[1:], ("https://plunk.test/v1/track", "pk_test"))

    @override_settings(PLUNK_PUBLIC_KEY="")
    def test_shop_project_without_env(self):
        shop = self._shop_with_project(double_optin=True, consent_source="ifisher_popup")
        self.assertFalse(plunk.enqueue("cart.updated", "a@example.com", {}))
        self.assertTrue(plunk.newsletter_signup("doi@example.com", shop=shop))
        ev = PlunkEvent.objects.get()
        self.assertEqual((ev.event, ev.shop_id, ev.data["consentSource"]),
                         ("newsletter.signup_requested", shop.id, "ifisher_popup"))
        with patch.object(plunk, "_request", return_value=_resp(202)) as req:
            self.assertEqual(plunk.flush(), 1)
        self.assertEqual(req.call_args[0][1:], ("https://plunk.test/v1/track", "pk_pl"))

    def test_inactive_shop_project_disables_shop(self):
        shop = self._shop_with_project(is_active=False)
        self.assertFalse(plunk.enqueue("cart.updated", "a@example.com", {}, shop=shop))
        self.assertTrue(plunk.enqueue("cart.updated", "a@example.com", {}))

    def test_order_event_routed_by_order_shop(self):
        shop = self._shop_with_project()
        o = self._order(shop=shop)
        with self.captureOnCommitCallbacks(execute=True):
            plunk.emit_order(o.id, "paid")
        self.assertEqual(PlunkEvent.objects.get().shop_id, shop.id)
        ShopPlunkConfig.objects.filter(shop=shop).update(is_active=False)
        with patch.object(plunk, "_request") as req:
            plunk.flush()
            req.assert_not_called()
        ev = PlunkEvent.objects.get()
        self.assertEqual((ev.status, ev.last_error),
                         (PlunkEvent.Status.FAILED, "Plunk nesukonfigūruotas šiai parduotuvei"))

    def test_signups_at_two_shops_both_kept(self):
        shop = self._shop_with_project()
        plunk.newsletter_signup("two@example.com")
        plunk.newsletter_signup("two@example.com", shop=shop)
        self.assertEqual(sorted(PlunkEvent.objects.values_list("shop_id", flat=True), key=str),
                         sorted([None, shop.id], key=str))

    def test_long_email_signup_fits_collapse_key(self):
        email = "a" * 64 + "@" + "b" * 60 + ".example.com"
        self.assertTrue(plunk.newsletter_signup(email))
        self.assertLessEqual(len(PlunkEvent.objects.get().collapse_key), 120)
