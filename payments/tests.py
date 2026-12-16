from __future__ import annotations

import json

import jwt
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from checkout.models import Order, PaymentIntent

User = get_user_model()

TEST_SECRET = "test-montonio-secret"


def _order_token(**overrides) -> str:
    payload = {
        "uuid": "m-uuid-123",
        "accessKey": "ak",
        "merchantReference": "1",
        "paymentStatus": "PAID",
        "grandTotal": 24.20,
        "currency": "EUR",
    }
    payload.update(overrides)
    return jwt.encode(payload, TEST_SECRET, algorithm="HS256")


@override_settings(MONTONIO_SECRET_KEY=TEST_SECRET, MONTONIO_ACCESS_KEY="ak")
class MontonioOrderPayloadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="p@example.com", password="x")
        self.order = Order.objects.create(
            user=self.user,
            status=Order.Status.PENDING,
            total_gross="24.20",
            currency="EUR",
            country_code="LT",
        )

    def test_preferred_provider_lands_in_method_options(self):
        from payments import montonio

        payload = montonio.build_order_payload(
            order=self.order,
            preferred_provider="HABALT22",
        )
        opts = payload["payment"]["methodOptions"]
        self.assertEqual(opts["preferredProvider"], "HABALT22")
        self.assertEqual(payload["payment"]["method"], "paymentInitiation")

    def test_no_preferred_provider_key_when_unset(self):
        from payments import montonio

        payload = montonio.build_order_payload(order=self.order)
        self.assertNotIn("preferredProvider", payload["payment"]["methodOptions"])

    def test_method_override(self):
        from payments import montonio

        payload = montonio.build_order_payload(
            order=self.order, method="cardPayments")
        self.assertEqual(payload["payment"]["method"], "cardPayments")


@override_settings(MONTONIO_SECRET_KEY=TEST_SECRET, MONTONIO_ACCESS_KEY="ak")
class MontonioWebhookTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="m@example.com", password="x")
        self.order = Order.objects.create(
            user=self.user,
            status=Order.Status.PENDING,
            total_gross="24.20",
            currency="EUR",
            country_code="LT",
        )
        self.pi = PaymentIntent.objects.create(
            order=self.order,
            provider=PaymentIntent.Provider.MONTONIO,
            status=PaymentIntent.Status.REDIRECTED,
            currency="EUR",
            amount_gross="24.20",
        )

    def _post(self, token: str):
        return self.client.post(
            "/api/v1/payments/montonio/webhook",
            data=json.dumps({"orderToken": token}),
            content_type="application/json",
        )

    def test_paid_webhook_marks_order_paid(self):
        res = self._post(_order_token(merchantReference=str(self.order.id)))
        self.assertEqual(res.status_code, 200)
        self.pi.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.SUCCEEDED)
        self.assertEqual(self.pi.external_id, "m-uuid-123")
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)

    def test_webhook_is_idempotent(self):
        token = _order_token(merchantReference=str(self.order.id))
        self._post(token)
        res = self._post(token)
        self.assertEqual(res.status_code, 200)
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.SUCCEEDED)

    def test_invalid_signature_rejected(self):
        bad = jwt.encode(
            {"merchantReference": str(self.order.id), "paymentStatus": "PAID"},
            "wrong-secret", algorithm="HS256",
        )
        res = self._post(bad)
        self.assertEqual(res.status_code, 400)
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.REDIRECTED)

    def test_unknown_reference_is_acked(self):
        res = self._post(_order_token(merchantReference="999999"))
        self.assertEqual(res.status_code, 200)
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.REDIRECTED)

    def test_failed_status_marks_payment_failed(self):
        res = self._post(_order_token(
            merchantReference=str(self.order.id), paymentStatus="FAILED",
        ))
        self.assertEqual(res.status_code, 200)
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.FAILED)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)


def _refund_token(**overrides) -> str:
    payload = {
        "refundUuid": "refund-uuid-1",
        "refundStatus": "SUCCESSFUL",
        "refundAmount": 24.20,
        "orderUuid": "m-uuid-123",
        "merchantReference": "1",
    }
    payload.update(overrides)
    return jwt.encode(payload, TEST_SECRET, algorithm="HS256")


@override_settings(MONTONIO_SECRET_KEY=TEST_SECRET, MONTONIO_ACCESS_KEY="ak")
class MontonioRefundWebhookTests(TestCase):
    def setUp(self):
        from checkout.models import Surcharge
        self.Surcharge = Surcharge
        self.user = User.objects.create_user(email="m@example.com", password="x")
        self.order = Order.objects.create(
            user=self.user,
            status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            total_gross="24.20",
            currency="EUR",
            country_code="LT",
        )
        self.pi = PaymentIntent.objects.create(
            order=self.order,
            provider=PaymentIntent.Provider.MONTONIO,
            status=PaymentIntent.Status.SUCCEEDED,
            currency="EUR",
            amount_gross="24.20",
            external_id="m-uuid-123",
        )
        self.surcharge = Surcharge.objects.create(
            order=self.order,
            direction=Surcharge.Direction.REFUND,
            source=Surcharge.Source.AUTO,
            method=Surcharge.Method.MONTONIO,
            status=Surcharge.Status.PENDING,
            amount_gross="24.20",
            currency="EUR",
            external_id="refund-uuid-1",
        )

    def _post(self, token: str):
        return self.client.post(
            "/api/v1/payments/montonio/webhook",
            data=json.dumps({"refundToken": token}),
            content_type="application/json",
        )

    def test_successful_refund_resolves_surcharge(self):
        res = self._post(_refund_token())
        self.assertEqual(res.status_code, 200)
        self.surcharge.refresh_from_db()
        self.assertEqual(self.surcharge.status, self.Surcharge.Status.RESOLVED)
        self.assertIsNotNone(self.surcharge.paid_at)
        self.assertIn("refund_webhook", self.surcharge.raw_response)

    def test_rejected_refund_fails_surcharge(self):
        res = self._post(_refund_token(refundStatus="REJECTED"))
        self.assertEqual(res.status_code, 200)
        self.surcharge.refresh_from_db()
        self.assertEqual(self.surcharge.status, self.Surcharge.Status.FAILED)

    def test_canceled_refund_reopens_surcharge(self):
        res = self._post(_refund_token(refundStatus="CANCELED"))
        self.assertEqual(res.status_code, 200)
        self.surcharge.refresh_from_db()
        self.assertEqual(self.surcharge.status, self.Surcharge.Status.PENDING)
        self.assertEqual(self.surcharge.external_id, "")

    def test_webhook_idempotent(self):
        token = _refund_token()
        self._post(token)
        res = self._post(token)
        self.assertEqual(res.status_code, 200)
        self.surcharge.refresh_from_db()
        self.assertEqual(self.surcharge.status, self.Surcharge.Status.RESOLVED)

    def test_unknown_refund_creates_external_row(self):
        res = self._post(_refund_token(refundUuid="external-refund-9"))
        self.assertEqual(res.status_code, 200)
        s = self.Surcharge.objects.get(external_id="external-refund-9")
        self.assertEqual(s.status, self.Surcharge.Status.RESOLVED)
        self.assertEqual(s.order_id, self.order.id)
        self.assertEqual(str(s.amount_gross), "24.20")

    def test_unknown_refund_no_matching_order_acks(self):
        res = self._post(_refund_token(
            refundUuid="x", orderUuid="no-such-order"))
        self.assertEqual(res.status_code, 200)

    def test_invalid_refund_signature_rejected(self):
        bad = jwt.encode(
            {"refundUuid": "refund-uuid-1", "refundStatus": "SUCCESSFUL"},
            "wrong-secret", algorithm="HS256",
        )
        res = self._post(bad)
        self.assertEqual(res.status_code, 400)
        self.surcharge.refresh_from_db()
        self.assertEqual(self.surcharge.status, self.Surcharge.Status.PENDING)


INBANK_KEY = "inbank-test-key"


def _inbank_cb_body(**message_overrides) -> str:
    import hashlib
    import hmac
    import urllib.parse

    message = {"uuid": "sess-uuid-1", "status": "completed",
               "purchase_reference": "1"}
    message.update(message_overrides)
    raw = json.dumps(message)
    ts = "1700000000"
    sig = hmac.new(INBANK_KEY.encode(), f"{ts}.{raw}".encode(),
                   hashlib.sha512).hexdigest()
    return urllib.parse.urlencode(
        {"message": raw, "timestamp": ts, "hmac": sig})


@override_settings(
    INBANK_API_KEY=INBANK_KEY, INBANK_SHOP_UUID="shop-uuid",
    INBANK_PRODUCT_CODE="hp-test")
class InbankCallbackTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="m@example.com", password="x")
        self.order = Order.objects.create(
            user=self.user,
            status=Order.Status.PENDING,
            total_gross="300.00",
            currency="EUR",
            country_code="LT",
        )
        self.pi = PaymentIntent.objects.create(
            order=self.order,
            provider=PaymentIntent.Provider.INBANK,
            status=PaymentIntent.Status.REDIRECTED,
            currency="EUR",
            amount_gross="300.00",
            external_id="sess-uuid-1",
        )
        from unittest.mock import patch
        self.session_details = {
            "uuid": "sess-uuid-1", "status": "completed",
            "total_amount": "300.0", "credit_contract_uuid": "contract-1"}
        p = patch("payments.inbank.get_pos_session",
                  side_effect=lambda _u: dict(self.session_details))
        self.get_session = p.start()
        self.addCleanup(p.stop)

    def _post(self, body: str):
        return self.client.post(
            "/api/v1/payments/inbank/callback",
            data=body,
            content_type="application/x-www-form-urlencoded",
        )

    def test_completed_marks_paid(self):
        res = self._post(_inbank_cb_body())
        self.assertEqual(res.status_code, 200)
        self.pi.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.SUCCEEDED)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)
        self.assertIn("last_callback", self.pi.raw_response)

    def test_cancelled_and_declined(self):
        res = self._post(_inbank_cb_body(status="cancelled"))
        self.assertEqual(res.status_code, 200)
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.CANCELLED)

        self.pi.status = PaymentIntent.Status.REDIRECTED
        self.pi.save(update_fields=["status"])
        res = self._post(_inbank_cb_body(status="declined"))
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.FAILED)

    def test_interim_status_keeps_pending(self):
        res = self._post(_inbank_cb_body(status="positive"))
        self.assertEqual(res.status_code, 200)
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.REDIRECTED)

    def test_bad_hmac_rejected(self):
        res = self._post(
            "message=%7B%22uuid%22%3A%22x%22%7D&timestamp=1&hmac=deadbeef")
        self.assertEqual(res.status_code, 400)
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.REDIRECTED)

    def test_unknown_session_acked(self):
        res = self._post(_inbank_cb_body(
            uuid="nope", purchase_reference="99999"))
        self.assertEqual(res.status_code, 200)

    def test_idempotent(self):
        body = _inbank_cb_body()
        self._post(body)
        res = self._post(body)
        self.assertEqual(res.status_code, 200)
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.SUCCEEDED)
        self.assertEqual(self.get_session.call_count, 1)

    def test_completed_stores_contract_uuid(self):
        self._post(_inbank_cb_body())
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.raw_response["contract_uuid"], "contract-1")

    def test_completed_not_confirmed_by_session_status(self):
        self.session_details["status"] = "pending"
        res = self._post(_inbank_cb_body())
        self.assertEqual(res.status_code, 200)
        self.pi.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.REDIRECTED)
        self.assertNotEqual(self.order.payment_status, Order.PaymentStatus.PAID)

    def test_completed_amount_mismatch_blocks(self):
        self.session_details["total_amount"] = "3.00"
        self._post(_inbank_cb_body())
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.REDIRECTED)

    def test_session_recheck_unavailable_trusts_signed_callback(self):
        from payments.inbank import InbankError
        self.get_session.side_effect = InbankError("down")
        self._post(_inbank_cb_body())
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.SUCCEEDED)

    def test_completed_after_refund_ignored(self):
        self.pi.status = PaymentIntent.Status.CANCELLED
        self.pi.raw_response = {"contract_cancel": {"contract_uuid": "c-1"}}
        self.pi.save(update_fields=["status", "raw_response"])
        res = self._post(_inbank_cb_body())
        self.assertEqual(res.json().get("ignored"), "refunded")
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.CANCELLED)

    def test_session_uuid_mismatch_ignored(self):
        res = self._post(_inbank_cb_body(
            uuid="other", purchase_reference=str(self.order.id)))
        self.assertEqual(res.json().get("ignored"), "session_mismatch")
        self.pi.refresh_from_db()
        self.assertEqual(self.pi.status, PaymentIntent.Status.REDIRECTED)

    @override_settings(INBANK_STOREFRONT_RETURN_URL="https://shop.test/uzsakymas")
    def test_customer_return_redirects_with_session_uuid(self):
        res = self.client.post(
            "/api/v1/payments/inbank/return", data=_inbank_cb_body(),
            content_type="application/x-www-form-urlencoded")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res["Location"],
                         "https://shop.test/uzsakymas?session_uuid=sess-uuid-1")
        res = self.client.get("/api/v1/payments/inbank/cancel?" + _inbank_cb_body())
        self.assertEqual(
            res["Location"],
            "https://shop.test/uzsakymas?session_uuid=sess-uuid-1&cancelled=1")
        res = self.client.get(
            "/api/v1/payments/inbank/return?message=x&hmac=y&timestamp=1")
        self.assertEqual(res["Location"], "https://shop.test/uzsakymas")


_V2_PRODUCT = {
    "code": "hp-test", "name": "Standartinis", "type": "loan",
    "parameters": {"min_amount": "100.0", "max_amount": "10000.0",
                   "period_options": [6, 12, 24, 36], "default_period": 24,
                   "down_payment_enabled": True},
}
_V2_CALC = {
    "product_code": "hp-test", "amount": "500.0", "period": 24,
    "currency": "EUR", "payment_amount_monthly": "24.09",
    "interest_rate_annual": "0.0", "credit_cost_rate_annual": "0.1548",
    "total_cost": "578.0", "total_cost_of_credit": "78.0",
    "down_payment_minimum_amount": "0.0",
    "advanced": {"contract_fee_amount_total": "0.0",
                 "admin_fee_amount_monthly": "3.25",
                 "repayments_amount_total": "578.0",
                 "admin_fee_prc": "0.0065"},
}


@override_settings(
    INBANK_API_KEY=INBANK_KEY, INBANK_SHOP_UUID="shop-uuid",
    INBANK_PRODUCT_CODE="hp-test")
class InbankCalculationTests(TestCase):
    """Public (guest) calculator used by PDP and checkout."""

    def setUp(self):
        from unittest.mock import patch

        from django.core.cache import cache
        cache.clear()
        p1 = patch("payments.inbank.get_products", return_value=[_V2_PRODUCT])
        p2 = patch("payments.inbank.calculate", return_value=_V2_CALC)
        p1.start()
        self.calc = p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        self.addCleanup(cache.clear)

    def test_guest_gets_calculation_with_representative_example(self):
        res = self.client.get("/api/v1/payments/inbank/calculation?amount=500")
        self.assertEqual(res.status_code, 200)
        out = res.json()
        self.assertEqual(out["monthly_payment"], 24.09)
        self.assertEqual(out["period"], 24)
        self.assertEqual(out["allowed_periods"], [6, 12, 24, 36])
        ex = out["representative_example"]
        self.assertEqual(ex["apr_pct"], 15.48)
        self.assertEqual(ex["admin_fee_pct"], 0.65)
        self.assertEqual(ex["admin_fee_monthly"], 3.25)
        self.assertEqual(ex["total_repayable"], 578.0)
        self.calc.assert_called_once()
        self.assertEqual(self.calc.call_args.kwargs["period"], 24)

    def test_period_snaps_to_allowed_option(self):
        self.client.get("/api/v1/payments/inbank/calculation?amount=500&period=20")
        self.assertEqual(self.calc.call_args.kwargs["period"], 24)

    def test_calculation_cached(self):
        for _ in range(3):
            res = self.client.get(
                "/api/v1/payments/inbank/calculation?amount=500.00&period=12")
            self.assertEqual(res.status_code, 200)
        self.assertEqual(self.calc.call_count, 1)

    def test_out_of_range_amount(self):
        res = self.client.get("/api/v1/payments/inbank/calculation?amount=50")
        self.assertEqual(res.status_code, 422)
        res = self.client.get("/api/v1/payments/inbank/calculation?amount=10001")
        self.assertEqual(res.status_code, 422)
        self.calc.assert_not_called()

    def test_rate_limited_per_ip(self):
        from unittest.mock import patch

        from payments import api as payments_api
        with patch.object(payments_api, "INBANK_CALC_RATE_LIMIT", 2):
            codes = [self.client.get(
                f"/api/v1/payments/inbank/calculation?amount={100 + n}",
                HTTP_CF_CONNECTING_IP="8.8.8.8",
            ).status_code for n in range(3)]
        self.assertEqual(codes, [200, 200, 429])

    def test_calculation_unconfigured(self):
        with self.settings(INBANK_API_KEY=""):
            res = self.client.get(
                "/api/v1/payments/inbank/calculation?amount=300")
        self.assertEqual(res.status_code, 503)

    def test_calculation_validates_amount(self):
        res = self.client.get(
            "/api/v1/payments/inbank/calculation?amount=-5")
        self.assertEqual(res.status_code, 400)


@override_settings(
    INBANK_API_KEY=INBANK_KEY, INBANK_SHOP_UUID="shop-uuid",
    INBANK_PRODUCT_CODE="hp-test,hp-zero")
class InbankServiceTests(TestCase):
    def test_products_filtered_to_configured_codes(self):
        from unittest.mock import patch

        from payments import inbank
        listing = [{"code": "hp_pp_other"}, {"code": "hp-zero"}, _V2_PRODUCT]
        with patch("payments.inbank._get", return_value=listing):
            codes = [p["code"] for p in inbank.get_products()]
        self.assertEqual(codes, ["hp-test", "hp-zero"])
        lim = inbank.product_limits(_V2_PRODUCT)
        self.assertEqual((lim["min_amount"], lim["max_amount"]), (100.0, 10000.0))
        self.assertEqual((lim["min_period"], lim["max_period"]), (6, 36))

    def test_calculate_uses_v2_snake_case(self):
        from unittest.mock import patch

        from payments import inbank
        with patch("payments.inbank._post", return_value={}) as post:
            inbank.calculate(amount=500, period=24)
        path, payload = post.call_args.args
        self.assertEqual(path, "calculations")
        self.assertEqual(payload["product_code"], "hp-test")
        self.assertEqual(payload["response_level"], "advanced")
        self.assertEqual(payload["payment_day"], 5)

    def test_pos_session_payload(self):
        from unittest.mock import patch

        from payments import inbank
        user = User.objects.create_user(email="p@example.com", password="x")
        order = Order.objects.create(
            user=user, status=Order.Status.PENDING, total_gross="300.00",
            currency="EUR", country_code="LT",
            shipping_full_name="Jonas Jonaitis", shipping_phone="+37060000001")
        with patch("payments.inbank._post", return_value={
                "uuid": "s1", "redirect_url": "https://epos/s1",
                "status": "pending"}) as post:
            sess = inbank.create_pos_session(
                order=order, product_code_override="hp-zero")
        path, payload = post.call_args.args
        self.assertEqual(path, "pos_sessions")
        self.assertEqual(payload["product_code"], "hp-zero")
        self.assertEqual(payload["total_amount"], "300.00")
        self.assertEqual(payload["purchase"]["purchase_reference"], str(order.id))
        self.assertEqual(payload["customer_data"],
                         {"first_name": "Jonas", "last_name": "Jonaitis"})
        self.assertEqual(payload["customer_contact_data"]["mobile"], "+37060000001")
        self.assertEqual(sess.redirect_url, "https://epos/s1")
        with patch("payments.inbank._post", return_value={}) as post:
            inbank.create_pos_session(order=order, product_code_override="evil")
        self.assertEqual(post.call_args.args[1]["product_code"], "hp-test")


@override_settings(
    MONTONIO_SECRET_KEY=TEST_SECRET,
    MONTONIO_ACCESS_KEY="global-ak",
    MONTONIO_RETURN_URL="https://baltijoszvynas.lt/return",
    MONTONIO_NOTIFICATION_URL="https://api.baltijoszvynas.lt/api/v1/payments/montonio/webhook",
)
class ShopMontonioConfigTests(TestCase):
    def setUp(self):
        from api.models import Shop
        from payments import montonio
        from payments.models import ShopMontonioConfig

        self.montonio = montonio

        self.user = User.objects.create_user(email="pl-shop@example.com", password="x")
        self.lt_shop = Shop.objects.create(
            code="montonio_lt",
            name="LT",
            primary_domain="montonio-lt.local",
            default_language_code="lt",
            default_country_code="LT",
            currency="EUR",
            is_active=True,
        )
        self.pl_shop = Shop.objects.create(
            code="montonio_pl",
            name="iFisher",
            primary_domain="montonio-pl.local",
            default_language_code="pl",
            default_country_code="PL",
            currency="PLN",
            is_active=True,
        )
        self.pl_secret = "pl-super-secret-key-at-least-32-bytes-long!"
        self.cfg = ShopMontonioConfig.objects.create(
            shop=self.pl_shop,
            is_active=True,
            access_key="pl-access-key",
            secret_key=self.pl_secret,
            api_url=montonio.API_URL_SANDBOX,
            return_url="https://ifisher.pl/checkout/return",
        )

    def test_order_payload_uses_shop_config_or_global_fallback(self):
        lt_order = Order.objects.create(
            user=self.user, shop=self.lt_shop, currency="EUR", country_code="LT", total_gross="10.00"
        )
        pl_order = Order.objects.create(
            user=self.user, shop=self.pl_shop, currency="PLN", country_code="PL", total_gross="49.99"
        )
        lt_payload = self.montonio.build_order_payload(order=lt_order)
        self.assertEqual(lt_payload["accessKey"], "global-ak")
        self.assertEqual(lt_payload["returnUrl"], "https://baltijoszvynas.lt/return")

        pl_payload = self.montonio.build_order_payload(order=pl_order)
        self.assertEqual(pl_payload["accessKey"], "pl-access-key")
        self.assertEqual(pl_payload["returnUrl"], "https://ifisher.pl/checkout/return")
        self.assertEqual(pl_payload["currency"], "PLN")

    def test_decode_order_token_verifies_shop_secret_and_rejects_forged(self):
        tok_with_ak = jwt.encode(
            {"accessKey": "pl-access-key", "uuid": "u1", "merchantReference": "99"},
            self.pl_secret,
            algorithm="HS256",
        )
        decoded = self.montonio.decode_order_token(tok_with_ak)
        self.assertEqual(decoded["uuid"], "u1")

        tok_no_ak = jwt.encode({"uuid": "u2"}, self.pl_secret, algorithm="HS256")
        self.assertEqual(self.montonio.decode_order_token(tok_no_ak)["uuid"], "u2")

        forged = jwt.encode(
            {"accessKey": "pl-access-key", "uuid": "u3"},
            "wrong-secret-key-at-least-32-bytes-long!!",
            algorithm="HS256",
        )
        with self.assertRaises(jwt.InvalidSignatureError):
            self.montonio.decode_order_token(forged)

    def test_cross_shop_webhook_token_rejected(self):
        lt_order = Order.objects.create(
            user=self.user, shop=self.lt_shop, currency="EUR", country_code="LT", total_gross="10.00"
        )
        PaymentIntent.objects.create(
            order=lt_order,
            provider=PaymentIntent.Provider.MONTONIO,
            status=PaymentIntent.Status.REDIRECTED,
            currency="EUR",
            amount_gross="10.00",
        )
        # Token legitimately signed by PL shop secret, but referencing LT order id.
        pl_signed_for_lt = jwt.encode(
            {
                "accessKey": "pl-access-key",
                "uuid": "cross-shop-u1",
                "merchantReference": str(lt_order.id),
                "paymentStatus": "PAID",
            },
            self.pl_secret,
            algorithm="HS256",
        )
        res = self.client.post(
            "/api/v1/payments/montonio/webhook",
            data=json.dumps({"orderToken": pl_signed_for_lt}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 400)
        lt_order.refresh_from_db()
        self.assertNotIn(lt_order.payment_status, Order.PAID_PAYMENT_STATUSES)

    def test_untrusted_api_url_rejected_and_ignored(self):
        from django.core.exceptions import ValidationError

        self.cfg.api_url = "https://evil.example/api"
        with self.assertRaises(ValidationError):
            self.cfg.clean()
        self.cfg.save()
        creds = self.montonio.get_credentials(self.pl_shop.id)
        self.assertIn(creds.api_url, self.montonio.ALLOWED_API_URLS)

    @override_settings(MONTONIO_ACCESS_KEY="", MONTONIO_SECRET_KEY="")
    def test_is_configured_shop_only_keys(self):
        self.assertFalse(self.montonio.is_configured())
        self.assertTrue(self.montonio.is_configured(shop_id=self.pl_shop.id))
