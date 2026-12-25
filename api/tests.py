from decimal import Decimal

from django.db import IntegrityError
from django.test import Client, RequestFactory, TestCase, override_settings

from accounts.jwt_utils import issue_access_token
from api.i18n import get_request_language_code, translation_fallback_chain
from api.models import Shop, ShopLanguage
from checkout.models import Cart, OpsJob, Order, OrderEvent, OrderLine, PaymentIntent
from catalog.models import Brand, Category, InventoryItem, Product, TaxClass, Variant, Warehouse
from cms.models import CmsPage, CmsPageTranslation
from homebuilder.models import HomePage, HomePageTranslation
from accounts.models import User


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class MultiSiteIsolationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.shop_a = Shop.objects.create(
            code="a",
            name="Shop A",
            primary_domain="a.local",
            default_language_code="lt",
            default_country_code="LT",
            currency="EUR",
            is_active=True,
        )
        self.shop_b = Shop.objects.create(
            code="b",
            name="Shop B",
            primary_domain="b.local",
            default_language_code="lt",
            default_country_code="LT",
            currency="EUR",
            is_active=True,
        )

    def test_strict_mode_unresolved_host_returns_404(self):
        res = self.client.get("/api/v1/home", HTTP_HOST="unknown.local")
        self.assertEqual(res.status_code, 404)

        res_cart = self.client.get("/api/v1/checkout/cart?country_code=LT", HTTP_HOST="unknown.local")
        self.assertEqual(res_cart.status_code, 404)

    def test_cms_page_is_isolated_per_shop(self):
        page_a = CmsPage.objects.create(slug="about", shop=self.shop_a, is_active=True)
        page_b = CmsPage.objects.create(slug="about", shop=self.shop_b, is_active=True)
        CmsPageTranslation.objects.create(cms_page=page_a, language_code="lt", title="Apie A")
        CmsPageTranslation.objects.create(cms_page=page_b, language_code="lt", title="Apie B")

        res_a = self.client.get("/api/v1/cms/pages/about", HTTP_HOST="a.local")
        res_b = self.client.get("/api/v1/cms/pages/about", HTTP_HOST="b.local")

        self.assertEqual(res_a.status_code, 200)
        self.assertEqual(res_b.status_code, 200)
        self.assertEqual(res_a.json().get("title"), "Apie A")
        self.assertEqual(res_b.json().get("title"), "Apie B")

    def test_homepage_is_isolated_per_shop(self):
        hp_a = HomePage.objects.create(code="home", shop=self.shop_a, is_active=True)
        hp_b = HomePage.objects.create(code="home", shop=self.shop_b, is_active=True)
        HomePageTranslation.objects.create(home_page=hp_a, language_code="lt", title="Titulas A")
        HomePageTranslation.objects.create(home_page=hp_b, language_code="lt", title="Titulas B")

        res_a = self.client.get("/api/v1/home", HTTP_HOST="a.local")
        res_b = self.client.get("/api/v1/home", HTTP_HOST="b.local")

        self.assertEqual(res_a.status_code, 200)
        self.assertEqual(res_b.status_code, 200)
        self.assertEqual(res_a.json().get("title"), "Titulas A")
        self.assertEqual(res_b.json().get("title"), "Titulas B")

    def test_guest_cart_can_exist_per_shop_for_same_session_key(self):
        session = self.client.session
        session["cart_init"] = True
        session.save()
        skey = session.session_key
        self.assertTrue(bool(skey))

        cart_a = Cart.objects.create(user=None, session_key=skey, shop=self.shop_a)
        cart_b = Cart.objects.create(user=None, session_key=skey, shop=self.shop_b)

        self.assertNotEqual(cart_a.id, cart_b.id)
        self.assertEqual(Cart.objects.filter(session_key=skey).count(), 2)

        with self.assertRaises(IntegrityError):
            Cart.objects.create(user=None, session_key=skey, shop=self.shop_a)

    def test_order_idempotency_key_isolated_by_shop(self):
        user = User.objects.create_user(email="ms@example.com", password="test12345")

        o1 = Order.objects.create(user=user, shop=self.shop_a, idempotency_key="abc")
        o2 = Order.objects.create(user=user, shop=self.shop_b, idempotency_key="abc")

        self.assertNotEqual(o1.id, o2.id)

        with self.assertRaises(IntegrityError):
            Order.objects.create(user=user, shop=self.shop_a, idempotency_key="abc")


@override_settings(
    ALLOWED_HOSTS=["*"],
    LANGUAGE_CODE="lt",
    SUPPORTED_LANGUAGE_CODES=["lt", "pl", "en", "de"],
    LANGUAGES=[("lt", "Lithuanian"), ("pl", "Polish"), ("en", "English"), ("de", "German")],
)
class ShopLanguageSelectionTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.shop = Shop.objects.create(
            code="s1",
            name="Shop 1",
            primary_domain="s1.local",
            default_language_code="pl",
            default_country_code="PL",
            currency="EUR",
            is_active=True,
        )
        ShopLanguage.objects.create(shop=self.shop, language_code="pl", is_active=True, is_default=True, sort_order=0)
        ShopLanguage.objects.create(shop=self.shop, language_code="en", is_active=True, is_default=False, sort_order=1)
        ShopLanguage.objects.create(shop=self.shop, language_code="de", is_active=False, is_default=False, sort_order=2)

    def test_request_language_respects_shop_enabled_languages(self):
        req = self.rf.get("/x", {"lang": "de"}, HTTP_ACCEPT_LANGUAGE="en")
        req.shop = self.shop
        self.assertEqual(get_request_language_code(req), "en")

        req2 = self.rf.get("/x", {"lang": "en"}, HTTP_ACCEPT_LANGUAGE="de")
        req2.shop = self.shop
        self.assertEqual(get_request_language_code(req2), "en")

    def test_request_language_from_path_prefix(self):
        req = self.rf.get("/pl/produkty")
        req.shop = self.shop
        self.assertEqual(get_request_language_code(req), "pl")

        req2 = self.rf.get("/de/produkte", HTTP_ACCEPT_LANGUAGE="en")
        req2.shop = self.shop
        self.assertEqual(get_request_language_code(req2), "en")  # de not shop-enabled

        req3 = self.rf.get("/products")
        req3.shop = self.shop
        self.assertEqual(get_request_language_code(req3), "pl")  # shop default

    def test_fallback_chain_prefers_shop_default_and_enabled(self):
        chain = translation_fallback_chain("de", shop=self.shop)
        self.assertEqual(chain[0], "de")
        self.assertIn("pl", chain)
        self.assertIn("en", chain)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OpsOrderSearchTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.shop = Shop.objects.create(
            code="ops",
            name="Ops Shop",
            primary_domain="ops.local",
            default_language_code="lt",
            default_country_code="LT",
            currency="EUR",
            is_active=True,
        )
        ShopLanguage.objects.create(shop=self.shop, language_code="lt", is_active=True, is_default=True, sort_order=0)

        self.staff_user = User.objects.create_user(
            email="ops-staff@example.com",
            password="pass1234",
            is_staff=True,
        )
        self.non_staff_user = User.objects.create_user(
            email="ops-user@example.com",
            password="pass1234",
            is_staff=False,
        )

        tax, _ = TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        suffix = self._testMethodName.lower().replace("_", "-")
        category = Category.objects.create(name="Tools", slug=f"tools-{suffix}", is_active=True)
        brand = Brand.objects.create(name="Bosch", slug=f"bosch-{suffix}", is_active=True)
        product = Product.objects.create(
            sku="P-1",
            name="Bosch Grąžtas",
            slug="bosch-graztas",
            tax_class=tax,
            brand=brand,
            category=category,
            is_active=True,
        )
        variant = Variant.objects.create(
            product=product,
            sku="ABC-123",
            name="13mm",
            price_eur="10.00",
            is_active=True,
        )
        warehouse = Warehouse.objects.create(
            code="remote_wh_1",
            name="Remote WH",
            kind="remote",
            country_code="PL",
            is_active=True,
        )
        inventory = InventoryItem.objects.create(
            variant=variant,
            warehouse=warehouse,
            qty_on_hand=10,
            qty_reserved=0,
        )

        self.order = Order.objects.create(
            user=self.staff_user,
            shop=self.shop,
            status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            fulfillment_mode=Order.FulfillmentMode.DROPSHIP,
            supplier_reservation_status=Order.SupplierReservationStatus.PENDING,
            supplier_reference="SUP-7782",
            shipping_method="dpd_pickup",
            delivery_min_date="2026-10-20",
            delivery_max_date="2026-10-24",
            country_code="LT",
            currency="EUR",
        )
        self.order.lines.create(
            variant=variant,
            offer=inventory,
            sku="ABC-123",
            name="Bosch Grąžtas",
            unit_net="10.00",
            vat_rate="0.21",
            unit_vat="2.10",
            unit_gross="12.10",
            qty=2,
            total_net="20.00",
            total_vat="4.20",
            total_gross="24.20",
        )
        self.payment = PaymentIntent.objects.create(
            order=self.order,
            provider=PaymentIntent.Provider.BANK_TRANSFER,
            status=PaymentIntent.Status.PENDING,
            currency="EUR",
            amount_gross="24.20",
        )
        self.inventory_item = inventory
        self.variant = variant
        self.product = product

    def _set_auth_cookie(self, user: User):
        token = issue_access_token(user_id=user.id)
        self.client.cookies["access_token"] = token

    def test_staff_can_search_orders_by_product_supplier_manufacturer(self):
        self._set_auth_cookie(self.staff_user)
        res = self.client.get(
            "/api/v1/ops/orders",
            {
                "product_q": "ABC-123",
                "supplier_code": "remote_wh_1",
                "manufacturer_q": "bosch",
                "remote_only": "true",
            },
            HTTP_HOST="ops.local",
        )
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertEqual(payload["total_count"], 1)
        self.assertEqual(len(payload["results"]), 1)
        self.assertEqual(payload["results"][0]["id"], self.order.id)
        self.assertEqual(payload["results"][0]["shop"]["code"], "ops")
        self.assertEqual(payload["results"][0]["customer"]["email"], self.staff_user.email)
        self.assertEqual(payload["results"][0]["amount_currency"], "EUR")
        self.assertEqual(payload["results"][0]["amount_gross"], "24.20")
        self.assertEqual(payload["results"][0]["matched_suppliers"], ["remote_wh_1"])
        self.assertEqual(payload["results"][0]["matched_items_count"], 1)
        self.assertEqual(payload["results"][0]["matched_lines"][0]["warehouse_country"], "PL")

    def test_staff_can_filter_orders_by_shop_code(self):
        self._set_auth_cookie(self.staff_user)
        res = self.client.get(
            "/api/v1/ops/orders",
            {"shop_code": "ops"},
            HTTP_HOST="ops.local",
        )
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertEqual(payload["total_count"], 1)
        self.assertEqual(payload["results"][0]["shop"]["code"], "ops")

    def test_staff_can_manage_orders_and_payments_across_all_shops(self):
        other_shop = Shop.objects.create(
            code="iFisherPL",
            name="iFisher PL",
            primary_domain="ifisher.pl",
            is_active=True,
        )
        other_order = Order.objects.create(
            shop=other_shop,
            user=self.staff_user,
            status=Order.Status.PROCESSING,
            payment_status=Order.PaymentStatus.PAID,
            country_code="PL",
            currency="PLN",
            total_gross=Decimal("123.00"),
        )
        other_payment = PaymentIntent.objects.create(
            order=other_order,
            provider=PaymentIntent.Provider.MONTONIO,
            status=PaymentIntent.Status.SUCCEEDED,
            amount_gross=Decimal("123.00"),
            currency="PLN",
        )

        self._set_auth_cookie(self.staff_user)

        shops_res = self.client.get("/api/v1/ops/shops", HTTP_HOST="ops.local")
        self.assertEqual(shops_res.status_code, 200)
        shop_codes = {s["code"] for s in shops_res.json()}
        self.assertTrue({"ops", "iFisherPL"}.issubset(shop_codes))

        all_res = self.client.get("/api/v1/ops/orders", HTTP_HOST="ops.local")
        self.assertEqual(all_res.status_code, 200)
        all_ids = {r["id"] for r in all_res.json()["results"]}
        self.assertIn(self.order.id, all_ids)
        self.assertIn(other_order.id, all_ids)

        filtered_res = self.client.get(
            "/api/v1/ops/orders",
            {"shop_code": "iFisherPL"},
            HTTP_HOST="ops.local",
        )
        self.assertEqual(filtered_res.status_code, 200)
        self.assertEqual(filtered_res.json()["total_count"], 1)
        self.assertEqual(filtered_res.json()["results"][0]["id"], other_order.id)
        self.assertEqual(filtered_res.json()["results"][0]["shop"]["code"], "iFisherPL")

        detail_res = self.client.get(
            f"/api/v1/ops/orders/{other_order.id}",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(detail_res.status_code, 200)
        self.assertEqual(detail_res.json()["shop"]["code"], "iFisherPL")

        assign_res = self.client.post(
            f"/api/v1/ops/orders/{other_order.id}/actions/assign",
            data={"assignee": "pl-ops", "note": "cross-shop"},
            content_type="application/json",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(assign_res.status_code, 200)

        merge_res = self.client.post(
            "/api/v1/ops/orders/actions/merge",
            data={"primary_order_id": self.order.id, "merged_order_ids": [other_order.id]},
            content_type="application/json",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(merge_res.status_code, 409)

        pay_res = self.client.get(
            "/api/v1/ops/payments",
            {"shop_code": "ifisherpl"},
            HTTP_HOST="ops.local",
        )
        self.assertEqual(pay_res.status_code, 200)
        self.assertEqual(pay_res.json()["total_count"], 1)
        self.assertEqual(pay_res.json()["results"][0]["id"], other_payment.id)

        self._set_auth_cookie(self.non_staff_user)
        self.assertEqual(
            self.client.get("/api/v1/ops/shops", HTTP_HOST="ops.local").status_code,
            403,
        )

    def test_customer_total_spent_is_grouped_by_currency(self):
        pl_shop = Shop.objects.create(
            code="ifisher",
            name="iFisher PL",
            primary_domain="ifisher.pl",
            is_active=True,
        )
        eur_order = Order.objects.create(
            shop=self.shop,
            user=self.non_staff_user,
            status=Order.Status.PROCESSING,
            payment_status=Order.PaymentStatus.PAID,
            shipping_full_name="Jonas Multi",
            country_code="LT",
            currency="EUR",
            total_gross=Decimal("50.00"),
        )
        Order.objects.create(
            shop=pl_shop,
            user=self.non_staff_user,
            status=Order.Status.PROCESSING,
            payment_status=Order.PaymentStatus.PAID,
            shipping_full_name="Jonas Multi",
            country_code="PL",
            currency="PLN",
            total_gross=Decimal("200.00"),
        )
        Order.objects.create(
            shop=pl_shop,
            user=self.non_staff_user,
            status=Order.Status.PROCESSING,
            payment_status=Order.PaymentStatus.UNPAID,
            shipping_full_name="Jonas Multi",
            country_code="PL",
            currency="PLN",
            total_gross=Decimal("999.00"),
        )

        self._set_auth_cookie(self.staff_user)
        expected = [
            {"currency": "EUR", "amount": "50.00"},
            {"currency": "PLN", "amount": "200.00"},
        ]

        list_res = self.client.get(
            "/api/v1/ops/customers",
            {"q": self.non_staff_user.email},
            HTTP_HOST="ops.local",
        )
        self.assertEqual(list_res.status_code, 200)
        row = next(r for r in list_res.json()["results"] if r["id"] == self.non_staff_user.id)
        self.assertEqual(row["total_spent_by_currency"], expected)
        self.assertEqual(row["total_spent"], "")

        detail_res = self.client.get(
            f"/api/v1/ops/customers/{self.non_staff_user.id}",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(detail_res.status_code, 200)
        self.assertEqual(detail_res.json()["total_spent_by_currency"], expected)
        self.assertEqual(detail_res.json()["total_spent"], "")

        order_res = self.client.get(
            f"/api/v1/ops/orders/{eur_order.id}",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(order_res.status_code, 200)
        self.assertEqual(order_res.json()["customer_stats"]["total_spent_by_currency"], expected)
        self.assertEqual(order_res.json()["customer_stats"]["total_spent"], "")

    def test_non_staff_is_forbidden(self):
        self._set_auth_cookie(self.non_staff_user)
        res = self.client.get("/api/v1/ops/orders", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 403)

    def test_ops_order_actions_and_jobs(self):
        self._set_auth_cookie(self.staff_user)
        assign_res = self.client.post(
            f"/api/v1/ops/orders/{self.order.id}/actions/assign",
            data={"assignee": "operator-1", "note": "assign"},
            content_type="application/json",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(assign_res.status_code, 200)

        bulk_res = self.client.post(
            "/api/v1/ops/orders/actions/bulk",
            data={"action": "move_to_picking", "selected_ids": [self.order.id], "note": "bulk"},
            content_type="application/json",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(bulk_res.status_code, 200)
        payload = bulk_res.json()
        self.assertIn(payload["status"], ["success", "failed"])
        self.assertTrue(OpsJob.objects.filter(id=payload["id"]).exists())

    def test_ops_refund_inbank_cancels_contract(self):
        from unittest.mock import patch

        from payments.inbank import InbankError
        self._set_auth_cookie(self.staff_user)
        self.payment.provider = PaymentIntent.Provider.INBANK
        self.payment.status = PaymentIntent.Status.SUCCEEDED
        self.payment.raw_response = {"contract_uuid": "contract-9"}
        self.payment.save(update_fields=["provider", "status", "raw_response"])
        url = f"/api/v1/ops/payments/{self.payment.id}/refund"

        with patch("payments.inbank.cancel_contract",
                   side_effect=InbankError("boom")):
            res = self.client.post(url, data={"note": "x"},
                                   content_type="application/json",
                                   HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 502)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentIntent.Status.SUCCEEDED)

        with patch("payments.inbank.cancel_contract",
                   return_value={"status": "cancelled"}) as cancel:
            res = self.client.post(url, data={"note": "x"},
                                   content_type="application/json",
                                   HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        cancel.assert_called_once_with("contract-9")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentIntent.Status.CANCELLED)
        self.assertEqual(
            self.payment.raw_response["contract_cancel"]["contract_uuid"],
            "contract-9")
        detail = self.client.get(
            f"/api/v1/ops/payments/{self.payment.id}", HTTP_HOST="ops.local").json()
        self.assertEqual(detail["contract_uuid"], "contract-9")

    def test_ops_refund_inbank_missing_pos_session_is_409(self):
        from unittest.mock import patch

        from payments.inbank import InbankError
        self._set_auth_cookie(self.staff_user)
        self.payment.provider = PaymentIntent.Provider.INBANK
        self.payment.status = PaymentIntent.Status.SUCCEEDED
        self.payment.external_id = "pos-1"
        self.payment.raw_response = {}
        self.payment.save(update_fields=[
            "provider", "status", "external_id", "raw_response"])
        url = f"/api/v1/ops/payments/{self.payment.id}/refund"

        with patch("payments.inbank.get_pos_session",
                   side_effect=InbankError("nf", status=404)), \
                patch("payments.inbank.cancel_contract") as cancel:
            res = self.client.post(url, data={"note": "x"},
                                   content_type="application/json",
                                   HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 409)
        cancel.assert_not_called()

        with patch("payments.inbank.get_pos_session",
                   side_effect=InbankError("down", status=500)):
            res = self.client.post(url, data={"note": "x"},
                                   content_type="application/json",
                                   HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 502)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentIntent.Status.SUCCEEDED)

    def test_ops_payments_inventory_and_catalog_endpoints(self):
        self._set_auth_cookie(self.staff_user)

        list_payments = self.client.get("/api/v1/ops/payments", HTTP_HOST="ops.local")
        self.assertEqual(list_payments.status_code, 200)
        self.assertGreaterEqual(list_payments.json()["total_count"], 1)

        self.payment.raw_response = {"last_webhook": {
            "paymentProviderName": "Swedbank", "senderIban": "LT123"}}
        self.payment.save(update_fields=["raw_response"])
        detail = self.client.get(
            f"/api/v1/ops/payments/{self.payment.id}", HTTP_HOST="ops.local").json()
        self.assertEqual(detail["bank_name"], "Swedbank")
        self.assertEqual(detail["payer_iban"], "LT123")
        self.assertTrue(detail["provider_label"])

        mark_paid = self.client.post(
            f"/api/v1/ops/payments/{self.payment.id}/mark-paid",
            data={"note": "manual paid"},
            content_type="application/json",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(mark_paid.status_code, 200)
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentIntent.Status.SUCCEEDED)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)

        adjust = self.client.post(
            f"/api/v1/ops/inventory/items/{self.inventory_item.id}/adjust",
            data={"delta": 1, "reason_code": "restock", "comment": "test", "confirm_remote": True},
            content_type="application/json",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(adjust.status_code, 200)
        self.inventory_item.refresh_from_db()
        self.assertEqual(self.inventory_item.qty_on_hand, 11)

        toggle = self.client.post(
            f"/api/v1/ops/catalog/products/{self.product.id}/toggle-active",
            data={},
            content_type="application/json",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(toggle.status_code, 200)
        self.product.refresh_from_db()
        self.assertFalse(self.product.is_active)

        upd_price = self.client.post(
            f"/api/v1/ops/catalog/variants/{self.variant.id}/update-price",
            data={"price_eur": "12.50"},
            content_type="application/json",
            HTTP_HOST="ops.local",
        )
        self.assertEqual(upd_price.status_code, 200)
        self.variant.refresh_from_db()
        self.assertEqual(str(self.variant.price_eur), "12.50")

    def test_order_line_without_order_raises_integrity_not_related_object_error(self):
        line = OrderLine(
            variant=self.variant,
            sku="",
            name="",
            unit_net="10.00",
            vat_rate=None,
            unit_vat="0.00",
            unit_gross="0.00",
            qty=1,
            total_net="0.00",
            total_vat="0.00",
            total_gross="0.00",
        )
        with self.assertRaises(IntegrityError):
            line.save()

    def test_order_line_autofills_unit_net_from_variant_price(self):
        line = OrderLine(
            order=self.order,
            variant=self.variant,
            sku="",
            name="",
            unit_net=None,
            vat_rate=None,
            unit_vat="0.00",
            unit_gross="0.00",
            qty=1,
            total_net="0.00",
            total_vat="0.00",
            total_gross="0.00",
        )
        line.save()
        self.assertEqual(str(line.unit_net), str(self.variant.price_eur))
        self.assertEqual(line.sku, self.variant.sku)
        self.assertEqual(line.name, self.variant.product.name)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OrderStatusLabelsTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.shop = Shop.objects.create(
            code="sl",
            name="Status Shop",
            primary_domain="sl.local",
            default_language_code="lt",
            default_country_code="LT",
            currency="EUR",
            is_active=True,
        )
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True, is_default=True, sort_order=0)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="en", is_active=True, is_default=False, sort_order=1)

        self.user = User.objects.create_user(
            email="status@example.com", password="pass1234")

        self.order = Order.objects.create(
            user=self.user,
            shop=self.shop,
            status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            delivery_status=Order.DeliveryStatus.IN_TRANSIT,
            fulfillment_mode=Order.FulfillmentMode.STOCK,
            shipping_method="dpd_pickup",
            country_code="LT",
            currency="EUR",
        )
        PaymentIntent.objects.create(
            order=self.order,
            provider=PaymentIntent.Provider.BANK_TRANSFER,
            status=PaymentIntent.Status.PENDING,
            currency="EUR",
            amount_gross="12.10",
        )

        token = issue_access_token(user_id=self.user.id)
        self.client.cookies["access_token"] = token

    def test_statuses_endpoint_returns_localized_labels(self):
        res = self.client.get("/api/v1/checkout/statuses", HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 200)
        data = res.json()

        self.assertIn("order_status", data)
        self.assertIn("delivery_status", data)
        self.assertIn("payment_status", data)

        order_statuses = {o["code"]: o["label"] for o in data["order_status"]}
        self.assertEqual(order_statuses["processing"], "Vykdomas")
        self.assertEqual(order_statuses["pending"], "Laukiama apmokėjimo")

        delivery_statuses = {o["code"]: o["label"] for o in data["delivery_status"]}
        self.assertEqual(delivery_statuses["in_transit"], "Siunta kelyje")
        self.assertEqual(delivery_statuses["at_pickup_point"], "Pristatyta į paštomatą")

    def test_statuses_endpoint_respects_lang_param(self):
        res = self.client.get("/api/v1/checkout/statuses?lang=en", HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 200)
        order_statuses = {o["code"]: o["label"] for o in res.json()["order_status"]}
        self.assertEqual(order_statuses["processing"], "Processing")

    def test_orders_endpoint_returns_localized_labels(self):
        res = self.client.get("/api/v1/checkout/orders", HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 200)
        orders = res.json()
        self.assertEqual(len(orders), 1)

        o = orders[0]
        self.assertEqual(o["status"], "processing")
        self.assertEqual(o["status_label"], "Vykdomas")
        self.assertEqual(o["delivery_status"], "in_transit")
        self.assertEqual(o["delivery_status_label"], "Siunta kelyje")
        self.assertEqual(o["payment_provider_label"], "Bankinis pavedimas")
        self.assertEqual(o["payment_status_label"], "Apmokėta")

    def test_orders_endpoint_localizes_to_en(self):
        res = self.client.get("/api/v1/checkout/orders?lang=en", HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 200)
        o = res.json()[0]
        self.assertEqual(o["status_label"], "Processing")
        self.assertEqual(o["delivery_status_label"], "Parcel in transit")
        self.assertEqual(o["payment_status_label"], "Paid")

    def test_order_lookup_by_id_requires_auth_and_ownership(self):
        # Unauthed → rejected.
        self.client.cookies.pop("access_token", None)
        res = self.client.get(
            f"/api/v1/checkout/orders/lookup?order_id={self.order.id}",
            HTTP_HOST="sl.local")
        self.assertNotEqual(res.status_code, 200)

        # Authed → own order.
        self.client.cookies["access_token"] = issue_access_token(user_id=self.user.id)
        res = self.client.get(
            f"/api/v1/checkout/orders/lookup?order_id={self.order.id}",
            HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["id"], self.order.id)

        # Other user's order → 404 (not a leak).
        other = User.objects.create_user(email="o@example.com", password="x")
        self.client.cookies["access_token"] = issue_access_token(user_id=other.id)
        res = self.client.get(
            f"/api/v1/checkout/orders/lookup?order_id={self.order.id}",
            HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 404)

    @override_settings(MONTONIO_SECRET_KEY="test-montonio-secret")
    def test_order_lookup_by_montonio_token(self):
        import jwt
        from payments import montonio as montonio_svc

        # Switch PI to montonio with an external_id (uuid).
        pi = self.order.payment_intent
        pi.provider = PaymentIntent.Provider.MONTONIO
        pi.external_id = "uuid-confirm-1"
        pi.save(update_fields=["provider", "external_id"])

        token = jwt.encode(
            {
                "uuid": "uuid-confirm-1",
                "accessKey": "ak",
                "merchantReference": str(self.order.id),
                "paymentStatus": "PAID",
                "grandTotal": 12.10,
                "currency": "EUR",
            },
            "test-montonio-secret", algorithm="HS256")
        del montonio_svc  # silence

        # No auth — token itself is the capability.
        self.client.cookies.pop("access_token", None)
        res = self.client.get(
            f"/api/v1/checkout/orders/lookup?order_token={token}",
            HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["id"], self.order.id)
        self.assertEqual(res.json()["payment_provider"], "montonio")

        # Garbage token → 404.
        res = self.client.get(
            "/api/v1/checkout/orders/lookup?order_token=notajwt",
            HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 404)

        # Token for unknown uuid → 404.
        other = jwt.encode(
            {"uuid": "nope", "merchantReference": "99999"},
            "test-montonio-secret", algorithm="HS256")
        res = self.client.get(
            f"/api/v1/checkout/orders/lookup?order_token={other}",
            HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 404)

    def test_order_lookup_jwt_wins_over_admin_session(self):
        # Browser carries sessionid (admin login, different user) AND the
        # storefront JWT (order owner). JWT must win — cookies are
        # domain-scoped and leak across ports.
        admin = User.objects.create_user(
            email="admin-x@example.com", password="x", is_staff=True)
        self.client.force_login(admin)
        self.client.cookies["access_token"] = issue_access_token(
            user_id=self.user.id)
        res = self.client.get(
            f"/api/v1/checkout/orders/lookup?order_id={self.order.id}",
            HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["id"], self.order.id)

    def test_order_lookup_by_inbank_session_uuid(self):
        pi = self.order.payment_intent
        pi.provider = PaymentIntent.Provider.INBANK
        pi.external_id = "a1b2c3d4-1111-2222-3333-444455556666"
        pi.save(update_fields=["provider", "external_id"])

        self.client.cookies.pop("access_token", None)
        res = self.client.get(
            "/api/v1/checkout/orders/lookup"
            "?session_uuid=a1b2c3d4-1111-2222-3333-444455556666",
            HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["id"], self.order.id)

        res = self.client.get(
            "/api/v1/checkout/orders/lookup?session_uuid=deadbeef-0000",
            HTTP_HOST="sl.local")
        self.assertEqual(res.status_code, 404)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OpsShipmentsAndOrderManagementTests(TestCase):
    def setUp(self):
        from catalog.models import TaxRate
        from shipping.models import ShippingMethod, ShippingRate
        from checkout.models import Shipment, Surcharge  # noqa: F401

        self.client = Client()
        self.shop = Shop.objects.create(
            code="ops", name="Ops Shop", primary_domain="ops.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True,
        )
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)

        self.staff = User.objects.create_user(
            email="staff@example.com", password="pass1234", is_staff=True)
        self.customer = User.objects.create_user(
            email="cust@example.com", password="pass1234")

        tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        import datetime
        TaxRate.objects.create(
            tax_class=tax, country_code="LT", rate="0.21",
            valid_from=datetime.date(2020, 1, 1), is_active=True)

        self.local_wh = Warehouse.objects.create(
            code="main", name="Main WH", country_code="LT", is_active=True)
        self.remote_wh = Warehouse.objects.create(
            code="sup1", name="Supplier WH", country_code="PL",
            kind="remote", is_active=True)

        suffix = self._testMethodName.lower()
        cat = Category.objects.create(
            name="C", slug=f"c-{suffix}", is_active=True)
        product = Product.objects.create(
            sku="P-1", name="Drill", slug=f"p-{suffix}",
            tax_class=tax, category=cat, is_active=True)
        self.variant = Variant.objects.create(
            product=product, sku="V-1", name="v1",
            price_eur="10.00", is_active=True)
        self.variant2 = Variant.objects.create(
            product=product, sku="V-2", name="v2",
            price_eur="20.00", is_active=True)
        self.local_offer = InventoryItem.objects.create(
            variant=self.variant, warehouse=self.local_wh, qty_on_hand=10)
        self.remote_offer = InventoryItem.objects.create(
            variant=self.variant2, warehouse=self.remote_wh, qty_on_hand=5)

        sm_locker, _ = ShippingMethod.objects.get_or_create(
            code="dpd_locker", defaults={
                "name": "DPD locker", "carrier_code": "dpd",
                "requires_pickup_point": True, "is_active": True})
        sm_courier, _ = ShippingMethod.objects.get_or_create(
            code="dpd_courier", defaults={
                "name": "DPD courier", "carrier_code": "dpd",
                "is_active": True})
        sm_locker.is_active = True
        sm_locker.save()
        sm_courier.is_active = True
        sm_courier.save()
        ShippingRate.objects.update_or_create(
            method=sm_locker, country_code="LT",
            defaults={"net_eur": "2.00", "is_active": True})
        ShippingRate.objects.update_or_create(
            method=sm_courier, country_code="LT",
            defaults={"net_eur": "5.00", "is_active": True})

        self.order = Order.objects.create(
            user=self.customer, shop=self.shop,
            status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            shipping_method="dpd_locker", country_code="LT",
        )
        OrderLine.objects.create(
            order=self.order, variant=self.variant, offer=self.local_offer,
            sku="V-1", name="Drill", unit_net="10.00", vat_rate="0.21",
            qty=1, total_net="10.00", total_vat="2.10", total_gross="12.10")
        self.order.recalculate_totals()
        self.order.save()

    def _auth(self):
        self.client.cookies["access_token"] = issue_access_token(
            user_id=self.staff.id)

    def test_fulfillment_mode_auto_local(self):
        self.order.refresh_from_db()
        self.assertEqual(self.order.fulfillment_mode, "stock")

    def test_fulfillment_mode_mixed_and_remote(self):
        from checkout.models import Shipment  # noqa
        OrderLine.objects.create(
            order=self.order, variant=self.variant2, offer=self.remote_offer,
            sku="V-2", name="Drill2", unit_net="20.00", vat_rate="0.21",
            qty=1, total_net="20.00", total_vat="4.20", total_gross="24.20")
        self.order.refresh_from_db()
        self.assertEqual(self.order.fulfillment_mode, "mixed")

        o2 = Order.objects.create(user=self.customer, shop=self.shop,
                                  status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID)
        OrderLine.objects.create(
            order=o2, variant=self.variant2, offer=self.remote_offer,
            sku="V-2", name="x", unit_net="20.00", vat_rate="0.21",
            qty=1, total_net="20.00", total_vat="4.20", total_gross="24.20")
        o2.refresh_from_db()
        self.assertEqual(o2.fulfillment_mode, "remote")

    def test_shipment_create_registry_search_and_update(self):
        self._auth()
        res = self.client.post(
            f"/api/v1/ops/orders/{self.order.id}/shipments",
            data={"kind": "outbound", "tracking_number": "ABC123"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        sid = res.json()["id"]
        self.assertEqual(res.json()["tracking_number"], "ABC123")

        res = self.client.get(
            "/api/v1/ops/shipments/registry",
            {"tracking": "abc12"}, HTTP_HOST="ops.local")
        self.assertEqual(len(res.json()["results"]), 1)
        self.assertEqual(res.json()["results"][0]["id"], sid)

        res = self.client.post(
            f"/api/v1/ops/orders/{self.order.id}/shipments",
            data={"kind": "return", "tracking_number": "RET999",
                  "notes": "customer return"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.json()["kind"], "return")

        res = self.client.patch(
            f"/api/v1/ops/shipments/{sid}",
            data={"carrier_code": "dpd", "status": "in_transit"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.tracking_number, "ABC123")
        self.assertEqual(self.order.delivery_status, "in_transit")

    def test_shipment_too_long_values_return_clear_400(self):
        self._auth()
        res = self.client.post(
            f"/api/v1/ops/orders/{self.order.id}/shipments",
            data={"kind": "outbound", "tracking_number": "X" * 98},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)
        self.assertIn("Sekimo nr. per ilgas: daugiausia 64", res.json()["detail"])

        res = self.client.post(
            f"/api/v1/ops/orders/{self.order.id}/shipments",
            data={"kind": "outbound", "tracking_number": "X" * 64},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        sid = res.json()["id"]

        res = self.client.patch(
            f"/api/v1/ops/shipments/{sid}",
            data={"tracking_number": "Y" * 98},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)
        self.assertIn("įvesta 98", res.json()["detail"])
        from checkout.models import Shipment
        self.assertEqual(Shipment.objects.get(id=sid).tracking_number, "X" * 64)

    def test_registry_lists_all_shipments_per_order(self):
        """The /siuntos list is Shipment-based: every parcel of an order must
        appear as its own row (outbound + return + cancelled forks)."""
        self._auth()
        from checkout.models import Shipment
        out1 = Shipment.objects.create(order=self.order, kind="outbound",
                                       status="delivered", tracking_number="T1")
        out2 = Shipment.objects.create(order=self.order, kind="outbound",
                                       status="pending", tracking_number="T2")
        ret = Shipment.objects.create(order=self.order, kind="return",
                                      status="in_transit", tracking_number="R1")

        res = self.client.get(
            "/api/v1/ops/shipments/registry",
            {"order_id": self.order.id}, HTTP_HOST="ops.local")
        body = res.json()
        self.assertEqual(body["total_count"], 3)
        self.assertEqual({r["id"] for r in body["results"]},
                         {out1.id, out2.id, ret.id})

        res = self.client.get(
            "/api/v1/ops/shipments/registry",
            {"order_id": self.order.id, "kind": "return"}, HTTP_HOST="ops.local")
        self.assertEqual([r["id"] for r in res.json()["results"]], [ret.id])

        res = self.client.get(
            "/api/v1/ops/shipments/registry",
            {"order_id": self.order.id, "page_size": 2}, HTTP_HOST="ops.local")
        body = res.json()
        self.assertEqual(body["total_count"], 3)
        self.assertEqual(len(body["results"]), 2)
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 2)

    def test_aggregate_delivery_status(self):
        from checkout.models import Shipment, aggregate_delivery_status
        Shipment.objects.create(order=self.order, kind="outbound",
                                status="in_transit")
        s2 = Shipment.objects.create(order=self.order, kind="outbound",
                                     status="delivered")
        self.assertEqual(aggregate_delivery_status(self.order), "in_transit")
        s2.status = "delivered"
        s2.save()
        Shipment.objects.filter(order=self.order).update(status="delivered")
        self.assertEqual(aggregate_delivery_status(self.order), "delivered")

    def test_update_order_shipping_price_delta(self):
        self._auth()
        res = self.client.patch(
            f"/api/v1/ops/orders/{self.order.id}/shipping",
            data={"shipping_method": "dpd_courier"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        # locker 2.00 net vs courier 5.00 net -> delta = 3.63 gross (21%)
        self.assertEqual(payload["shipping_method"], "dpd_courier")
        self.assertEqual(payload["price_delta_gross"], "3.63")

    def test_surcharge_bank_transfer(self):
        self._auth()
        res = self.client.post(
            f"/api/v1/ops/orders/{self.order.id}/surcharges",
            data={"amount_gross": "3.63", "reason": "carrier change",
                  "method": "bank_transfer", "send_email": False},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertEqual(payload["status"], "pending")
        self.assertEqual(payload["amount_gross"], "3.63")

        from checkout.models import Surcharge
        s = Surcharge.objects.get(id=payload["id"])
        self.assertEqual(s.reference, f"{self.order.id}-sur-{s.id}")

    def test_ops_create_order(self):
        self._auth()
        res = self.client.post(
            "/api/v1/ops/orders",

            data={
                "user_email": "newcustomer@example.com",
                "shipping_method": "dpd_courier",
                "shipping_full_name": "Jonas Jonaitis",
                "shipping_line1": "Gatve 1",
                "shipping_city": "Kaunas",
                "shipping_postal_code": "44000",
                "shipping_country_code": "LT",
                "lines": [{"variant_id": self.variant.id, "qty": 2}],
            },
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertEqual(payload["totals"]["items_gross"], "24.20")
        # dpd_courier shipping = 5.00 net * 1.21 = 6.05 gross
        self.assertEqual(payload["totals"]["shipping_gross"], "6.05")

    def test_ops_merge_orders(self):
        self._auth()
        o2 = Order.objects.create(
            user=self.customer, shop=self.shop,
            status=Order.Status.PENDING,
            shipping_method="dpd_locker", country_code="LT")
        OrderLine.objects.create(
            order=o2, variant=self.variant2, offer=self.remote_offer,
            sku="V-2", name="Drill2", unit_net="20.00", vat_rate="0.21",
            qty=1, total_net="20.00", total_vat="4.20", total_gross="24.20")
        o2.recalculate_totals()
        o2.save()

        res = self.client.post(
            "/api/v1/ops/orders/actions/merge",
            data={"primary_order_id": self.order.id,
                  "merged_order_ids": [o2.id]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)

        o2.refresh_from_db()
        self.assertEqual(o2.status, Order.Status.CANCELLED)
        self.order.refresh_from_db()
        self.assertEqual(self.order.lines.count(), 2)
        # 12.10 + 24.20 = 36.30 items gross
        self.assertEqual(str(self.order.items_gross), "36.30")


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OpsOrderEditingBalanceTests(TestCase):
    """Order line editing + automatic charge/refund balance on paid orders."""

    def _mk_paid_order(self):
        from checkout.models import PaymentIntent
        order = Order.objects.create(
            user=self.customer, shop=self.shop,
            status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            shipping_method="dpd_locker", country_code="LT")
        OrderLine.objects.create(
            order=order, variant=self.variant, offer=self.local_offer,
            sku="V-1", name="Drill", unit_net="10.00", vat_rate="0.21",
            qty=1, total_net="10.00", total_vat="2.10", total_gross="12.10")
        order.recalculate_totals()
        order.save()
        PaymentIntent.objects.create(
            order=order, provider="montonio",
            status=PaymentIntent.Status.SUCCEEDED,
            amount_gross=order.total_gross)
        return order

    def setUp(self):
        from catalog.models import TaxRate
        from shipping.models import ShippingMethod, ShippingRate

        self.client = Client()
        self.shop = Shop.objects.create(
            code="opsx", name="Ops2", primary_domain="ops.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)
        self.staff = User.objects.create_user(
            email="staff2@example.com", password="pass1234", is_staff=True)
        self.customer = User.objects.create_user(
            email="cust2@example.com", password="pass1234")

        tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        import datetime
        TaxRate.objects.get_or_create(
            tax_class=tax, country_code="LT",
            defaults={"rate": "0.21",
                      "valid_from": datetime.date(2020, 1, 1),
                      "is_active": True})

        self.local_wh = Warehouse.objects.create(
            code="main2", name="Main WH2", country_code="LT", is_active=True)
        cat = Category.objects.create(
            name="C", slug=f"c2-{self._testMethodName.lower()}", is_active=True)
        product = Product.objects.create(
            sku="P-2", name="Drill", slug=f"p2-{self._testMethodName.lower()}",
            tax_class=tax, category=cat, is_active=True)
        self.variant = Variant.objects.create(
            product=product, sku="V-10", name="v1",
            price_eur="10.00", is_active=True)
        self.variant2 = Variant.objects.create(
            product=product, sku="V-20", name="v2",
            price_eur="20.00", is_active=True)
        self.local_offer = InventoryItem.objects.create(
            variant=self.variant, warehouse=self.local_wh, qty_on_hand=10)
        self.local_offer2 = InventoryItem.objects.create(
            variant=self.variant2, warehouse=self.local_wh, qty_on_hand=10)

        for code, name, net in [("dpd_locker", "DPD locker", "2.00"),
                                ("dpd_courier", "DPD courier", "5.00")]:
            sm, _ = ShippingMethod.objects.get_or_create(
                code=code, defaults={
                    "name": name, "carrier_code": "dpd", "is_active": True})
            sm.is_active = True
            sm.save()
            ShippingRate.objects.update_or_create(
                method=sm, country_code="LT",
                defaults={"net_eur": net, "is_active": True})

    def _auth(self):
        self.client.cookies["access_token"] = issue_access_token(
            user_id=self.staff.id)

    def test_line_add_paid_order_creates_pending_charge(self):
        from checkout.models import PaymentIntent, Surcharge
        order = self._mk_paid_order()
        self._auth()

        res = self.client.post(
            f"/api/v1/ops/orders/{order.id}/lines",
            data={"variant_id": self.variant2.id, "qty": 1},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()["matched_lines"]), 2)

        order.refresh_from_db()
        # total = 12.10 + 24.20 + shipping 2.42 = 38.72
        self.assertEqual(str(order.total_gross), "38.72")

        s = order.surcharges.get()
        self.assertEqual(s.direction, "charge")
        self.assertEqual(s.source, "auto")
        self.assertEqual(s.status, "pending")
        self.assertEqual(str(s.amount_gross), "24.20")
        self.assertEqual(s.method, "")
        self.assertEqual(res.json()["totals"]["balance_due"], "24.20")
        self.assertEqual(res.json()["totals"]["paid_gross"], str(
            PaymentIntent.objects.get(order=order).amount_gross))

    def test_line_remove_paid_order_creates_pending_refund(self):
        order = self._mk_paid_order()
        line = order.lines.get()
        self._auth()

        res = self.client.patch(
            f"/api/v1/ops/orders/{order.id}/lines/{line.id}",
            data={"qty": 0},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()["matched_lines"]), 0)

        order.refresh_from_db()
        # items 0, shipping 2.42 -> total 2.42; paid was 14.52 -> refund 12.10
        self.assertEqual(str(order.total_gross), "2.42")
        s = order.surcharges.get()
        self.assertEqual(s.direction, "refund")
        self.assertEqual(str(s.amount_gross), "12.10")

    def test_line_qty_reduce_updates_pending_balance(self):
        order = self._mk_paid_order()
        line = order.lines.get()
        self._auth()

        # increase qty 1 -> 3: +2 * 12.10 = +24.20 charge
        res = self.client.patch(
            f"/api/v1/ops/orders/{order.id}/lines/{line.id}",
            data={"qty": 3},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        s = order.surcharges.get()
        self.assertEqual(str(s.amount_gross), "24.20")

        # reduce back to 1: balance clears -> pending row cancelled
        res = self.client.patch(
            f"/api/v1/ops/orders/{order.id}/lines/{line.id}",
            data={"qty": 1},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        s.refresh_from_db()
        self.assertEqual(s.status, "cancelled")

    def test_line_add_unpaid_order_no_surcharge(self):
        order = Order.objects.create(
            user=self.customer, shop=self.shop,
            status=Order.Status.PENDING,
            shipping_method="dpd_locker", country_code="LT")
        OrderLine.objects.create(
            order=order, variant=self.variant, offer=self.local_offer,
            sku="V-1", name="Drill", unit_net="10.00", vat_rate="0.21",
            qty=1, total_net="10.00", total_vat="2.10", total_gross="12.10")
        order.recalculate_totals()
        order.save()
        self._auth()

        res = self.client.post(
            f"/api/v1/ops/orders/{order.id}/lines",
            data={"variant_id": self.variant2.id, "qty": 1},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(order.surcharges.count(), 0)

    def test_shipping_change_new_shipment_and_auto_charge(self):
        from checkout.models import Shipment
        order = self._mk_paid_order()
        self._auth()

        # first change: creates an outbound shipment
        res = self.client.patch(
            f"/api/v1/ops/orders/{order.id}/shipping",
            data={"shipping_method": "dpd_courier"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertTrue(payload["new_shipment_id"])
        self.assertEqual(payload["balance_due"], "3.63")
        s1 = Shipment.objects.get(id=payload["new_shipment_id"])
        self.assertEqual(s1.shipping_method, "dpd_courier")
        self.assertEqual(s1.status, "pending")

        s = order.surcharges.get()
        self.assertEqual(s.direction, "charge")
        self.assertEqual(str(s.amount_gross), "3.63")

        # second change back to locker: another new shipment, old cancelled,
        # balance clears -> pending charge cancelled
        res = self.client.patch(
            f"/api/v1/ops/orders/{order.id}/shipping",
            data={"shipping_method": "dpd_locker"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        s1.refresh_from_db()
        self.assertEqual(s1.status, "cancelled")
        self.assertEqual(order.shipments.filter(
            status="pending", kind="outbound").count(), 1)
        s.refresh_from_db()
        self.assertEqual(s.status, "cancelled")

    def test_variant_search_picker(self):
        self._auth()
        res = self.client.get(
            "/api/v1/ops/catalog/variants/search",
            {"q": "V-20"}, HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        rows = res.json()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["variant_id"], self.variant2.id)
        self.assertEqual(rows[0]["unit_gross"], "24.20")
        self.assertEqual(rows[0]["stock_available"], 10)

        res = self.client.get(
            "/api/v1/ops/catalog/variants/search",
            {"q": "drill"}, HTTP_HOST="ops.local")
        self.assertEqual(len(res.json()), 2)

    def test_order_address_picker_and_snapshot_fallback(self):
        from accounts.models import UserAddress
        from checkout.services import order_shipping_snapshot

        order = Order.objects.create(
            user=self.customer, shop=self.shop,
            status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            shipping_method="dpd_courier", country_code="LT")
        addr = UserAddress.objects.create(
            user=self.customer, full_name="Jonas Jonaitis",
            line1="Strazdu 1", city="Kaunas", postal_code="53454",
            country_code="LT", phone="+37060000001",
            is_default_shipping=True)

        # Label-layer snapshot falls back to the saved address.
        snap = order_shipping_snapshot(order)
        self.assertEqual(snap["line1"], "Strazdu 1")
        self.assertEqual(snap["phone"], "+37060000001")

        self._auth()
        # List customer addresses for the picker.
        res = self.client.get(
            f"/api/v1/ops/orders/{order.id}/addresses",
            HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()), 1)

        # Apply the saved address.
        res = self.client.patch(
            f"/api/v1/ops/orders/{order.id}/address",
            data={"user_address_id": addr.id},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.shipping_line1, "Strazdu 1")
        self.assertEqual(order.shipping_city, "Kaunas")

        # Manual address entry saved to the customer profile.
        res = self.client.patch(
            f"/api/v1/ops/orders/{order.id}/address",
            data={"line1": "Gedimino 5", "city": "Vilnius",
                  "postal_code": "01103", "country_code": "lt",
                  "phone": "+37060000002", "save_to_customer": True,
                  "set_default_shipping": True},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.shipping_line1, "Gedimino 5")
        new_addr = order.user.addresses.get(is_default_shipping=True)
        self.assertEqual(new_addr.line1, "Gedimino 5")
        addr.refresh_from_db()
        self.assertFalse(addr.is_default_shipping)

    def test_dpd_ensure_shipment_writes_model_fields(self):
        from unittest.mock import MagicMock, patch
        from checkout.models import Shipment
        from dpd.labels import ensure_dpd_shipment

        order = Order.objects.create(
            user=self.customer, shop=self.shop,
            status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            shipping_method="dpd_courier", country_code="LT")
        shipment = Shipment.objects.create(
            order=order, kind="outbound", status="pending",
            shipping_method="dpd_courier")

        client = MagicMock()
        client.create_shipments.return_value = [
            {"id": "SH-X", "parcelNumbers": ["0581999"]}]
        with patch("dpd.labels.build_shipment_dto", return_value={}), \
                patch("dpd.labels._get_shipment_cfg", return_value=MagicMock()):
            sid, parcel = ensure_dpd_shipment(
                order, client=client, shipment=shipment)

        self.assertEqual(sid, "SH-X")
        self.assertEqual(parcel, "0581999")
        shipment.refresh_from_db()
        self.assertEqual(shipment.carrier_code, "dpd")
        self.assertEqual(shipment.carrier_shipment_id, "SH-X")
        self.assertEqual(shipment.tracking_number, "0581999")
        order.refresh_from_db()
        self.assertEqual(order.tracking_number, "0581999")

    def test_preferred_pickup_point_fallback(self):
        from accounts.models import UserPickupPoint
        from checkout.services import preferred_pickup_point

        order = Order.objects.create(
            user=self.customer, shop=self.shop,
            status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            shipping_method="dpd_locker", country_code="LT")
        self.assertIsNone(preferred_pickup_point(order))

        UserPickupPoint.objects.create(
            user=self.customer, shipping_method_code="dpd_locker",
            pickup_point_id="LT99999", pickup_point_name="Test locker",
            country_code="LT")
        pref = preferred_pickup_point(order)
        self.assertEqual(pref["pickup_point_id"], "LT99999")

        # Different method -> not applied.
        order.shipping_method = "unisend_pickup"
        self.assertIsNone(preferred_pickup_point(order))

    def test_shipment_locker_populates_pudo_id(self):
        from dpd.models import DpdLocker
        locker = DpdLocker.objects.create(
            locker_id="LT11111", name="Test locker", city="Vilnius",
            country_code="LT", is_active=True)
        order = self._mk_paid_order()
        self._auth()
        res = self.client.post(
            f"/api/v1/ops/orders/{order.id}/shipments",
            data={"kind": "outbound", "shipping_method": "dpd_locker",
                  "pickup_locker_id": locker.id},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["pickup_point_id"], "LT11111")

        res = self.client.patch(
            f"/api/v1/ops/orders/{order.id}/shipping",
            data={"shipping_method": "dpd_locker",
                  "pickup_locker_id": locker.id},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.pickup_point_id, "LT11111")

    def test_label_regen_forks_shipment(self):
        from unittest.mock import patch
        from django.utils import timezone
        from checkout.models import Shipment

        order = self._mk_paid_order()
        shipment = Shipment.objects.create(
            order=order, kind="outbound", status="packed",
            shipping_method="dpd_locker", carrier_code="dpd",
            tracking_number="OLD123", carrier_shipment_id="SHIP-OLD",
            label_generated_at=timezone.now())
        self._auth()

        with patch(
            "dpd.labels.generate_a6_label_pdf_for_order"
        ) as gen:
            res = self.client.post(
                f"/api/v1/ops/shipments/id/{shipment.id}/label",
                content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        gen.assert_called_once()
        new_id = res.json()["updated_ids"][0]
        self.assertNotEqual(new_id, shipment.id)

        shipment.refresh_from_db()
        self.assertEqual(shipment.status, "cancelled")
        self.assertEqual(shipment.tracking_number, "OLD123")
        fresh = Shipment.objects.get(id=new_id)
        self.assertEqual(fresh.status, "pending")
        self.assertEqual(fresh.tracking_number, "")
        order.refresh_from_db()
        self.assertEqual(order.tracking_number, "")


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OpsInventoryReservationTests(TestCase):
    """Admin order management must keep warehouse reservations in sync:
    create/add/qty/remove/merge -> InventoryAllocation + offer + supplier flag."""

    def setUp(self):
        from catalog.models import TaxRate
        from shipping.models import ShippingMethod, ShippingRate

        self.client = Client()
        self.shop = Shop.objects.create(
            code="opsr", name="OpsR", primary_domain="ops.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)
        self.staff = User.objects.create_user(
            email="staffr@example.com", password="pass1234", is_staff=True)
        self.customer = User.objects.create_user(
            email="custr@example.com", password="pass1234")

        tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        import datetime
        TaxRate.objects.get_or_create(
            tax_class=tax, country_code="LT",
            defaults={"rate": "0.21",
                      "valid_from": datetime.date(2020, 1, 1),
                      "is_active": True})

        self.local_wh = Warehouse.objects.create(
            code="locwh", name="Local WH", country_code="LT",
            kind=Warehouse.Kind.LOCAL, sort_order=0, is_active=True)
        self.remote_wh = Warehouse.objects.create(
            code="suppx", name="Supplier X", country_code="PL",
            kind=Warehouse.Kind.REMOTE, sort_order=10, is_active=True)

        cat = Category.objects.create(
            name="C", slug=f"c3-{self._testMethodName.lower()}", is_active=True)
        product = Product.objects.create(
            sku="P-3", name="Reel", slug=f"p3-{self._testMethodName.lower()}",
            tax_class=tax, category=cat, is_active=True)
        self.variant = Variant.objects.create(
            product=product, sku="V-100", name="v1",
            price_eur="10.00", is_active=True)
        self.variant_remote = Variant.objects.create(
            product=product, sku="V-200", name="v2",
            price_eur="20.00", is_active=True)
        self.variant_nostock = Variant.objects.create(
            product=product, sku="V-300", name="v3",
            price_eur="5.00", is_active=True)
        self.local_offer = InventoryItem.objects.create(
            variant=self.variant, warehouse=self.local_wh, qty_on_hand=10)
        self.remote_offer = InventoryItem.objects.create(
            variant=self.variant_remote, warehouse=self.remote_wh,
            qty_on_hand=50)

        sm, _ = ShippingMethod.objects.get_or_create(
            code="dpd_locker", defaults={
                "name": "DPD locker", "carrier_code": "dpd",
                "is_active": True})
        ShippingRate.objects.update_or_create(
            method=sm, country_code="LT",
            defaults={"net_eur": "2.00", "is_active": True})

    def _auth(self):
        self.client.cookies["access_token"] = issue_access_token(
            user_id=self.staff.id)

    def _create_order(self, variant_id, qty=1):
        return self.client.post(
            "/api/v1/ops/orders",
            data={
                "user_id": self.customer.id,
                "shipping_method": "dpd_locker",
                "lines": [{"variant_id": variant_id, "qty": qty}],
            },
            content_type="application/json", HTTP_HOST="ops.local")

    def test_create_order_reserves_stock_and_sets_offer(self):
        from checkout.models import InventoryAllocation
        self._auth()
        res = self._create_order(self.variant.id, qty=3)
        self.assertEqual(res.status_code, 200, res.content[:300])

        self.local_offer.refresh_from_db()
        self.assertEqual(int(self.local_offer.qty_reserved), 3)

        line = OrderLine.objects.get(sku="V-100")
        self.assertEqual(line.offer_id, self.local_offer.id)
        alloc = InventoryAllocation.objects.get(order_line=line)
        self.assertEqual(alloc.status, "reserved")
        self.assertEqual(int(alloc.qty), 3)
        self.assertEqual(alloc.inventory_item_id, self.local_offer.id)

        out = res.json()
        m = out["matched_lines"][0]
        self.assertEqual(m["warehouse_code"], "locwh")
        self.assertEqual(m["warehouse_kind"], "local")
        self.assertEqual(m["allocated_qty"], 3)
        self.assertEqual(m["unallocated_qty"], 0)
        self.assertFalse(m["is_gift_card"])

        order = Order.objects.get(id=out["id"])
        self.assertEqual(order.supplier_reservation_status, "not_needed")

    def test_remote_item_reserves_and_needs_ordering(self):
        """Remote-warehouse stock is reserved internally and the order gets a
        to_order fulfillment part; supplier_reservation_status is its projection."""
        self._auth()
        res = self._create_order(self.variant_remote.id, qty=2)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.remote_offer.refresh_from_db()
        self.assertEqual(int(self.remote_offer.qty_reserved), 2)

        order = Order.objects.get(id=res.json()["id"])
        self.assertEqual(order.supplier_reservation_status, "pending")
        self.assertEqual(order.fulfillment_status, "to_order")
        m = res.json()["matched_lines"][0]
        self.assertEqual(m["warehouse_code"], "suppx")
        self.assertEqual(m["warehouse_kind"], "remote")

    def test_unstocked_item_stays_unallocated(self):
        self._auth()
        res = self._create_order(self.variant_nostock.id, qty=1)
        self.assertEqual(res.status_code, 200, res.content[:300])
        order = Order.objects.get(id=res.json()["id"])
        # No stock anywhere — it has to be ordered from a supplier.
        self.assertEqual(order.supplier_reservation_status, "pending")
        self.assertEqual(order.fulfillment_status, "to_order")
        m = res.json()["matched_lines"][0]
        self.assertEqual(m["unallocated_qty"], 1)
        self.assertEqual(m["warehouse_code"], "")

    def test_line_add_qty_change_and_remove_adjust_reservation(self):
        self._auth()
        res = self._create_order(self.variant.id, qty=2)
        oid = res.json()["id"]
        line_id = res.json()["matched_lines"][0]["order_line_id"]

        self.local_offer.refresh_from_db()
        self.assertEqual(int(self.local_offer.qty_reserved), 2)

        # increase to 5
        res = self.client.patch(
            f"/api/v1/ops/orders/{oid}/lines/{line_id}",
            data={"qty": 5}, content_type="application/json",
            HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.local_offer.refresh_from_db()
        self.assertEqual(int(self.local_offer.qty_reserved), 5)

        # decrease to 1
        res = self.client.patch(
            f"/api/v1/ops/orders/{oid}/lines/{line_id}",
            data={"qty": 1}, content_type="application/json",
            HTTP_HOST="ops.local")
        self.local_offer.refresh_from_db()
        self.assertEqual(int(self.local_offer.qty_reserved), 1)

        # remove entirely
        res = self.client.patch(
            f"/api/v1/ops/orders/{oid}/lines/{line_id}",
            data={"qty": 0}, content_type="application/json",
            HTTP_HOST="ops.local")
        self.local_offer.refresh_from_db()
        self.assertEqual(int(self.local_offer.qty_reserved), 0)
        from checkout.models import InventoryAllocation
        self.assertFalse(
            InventoryAllocation.objects.filter(
                order_line_id=line_id).exists())

    def test_add_line_reserves_new_line(self):
        self._auth()
        res = self._create_order(self.variant.id, qty=1)
        oid = res.json()["id"]

        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/lines",
            data={"variant_id": self.variant_remote.id, "qty": 2},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.remote_offer.refresh_from_db()
        self.assertEqual(int(self.remote_offer.qty_reserved), 2)
        order = Order.objects.get(id=oid)
        self.assertEqual(order.supplier_reservation_status, "pending")
        self.assertEqual(order.fulfillment_parts.count(), 2)


    def test_supplier_patch_sets_status_and_reference(self):
        self._auth()
        res = self._create_order(self.variant_remote.id, qty=1)
        oid = res.json()["id"]

        res = self.client.patch(
            f"/api/v1/ops/orders/{oid}/supplier",
            data={"supplier_reservation_status": "reserved",
                  "supplier_reference": "PO-777",
                  "supplier_notes": "confirmed by supplier"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        order = Order.objects.get(id=oid)
        # Neapmokėtas užsakymas į tiekėjo krepšelį nepatenka; „Užsakyta“ – tik per PO.
        self.assertEqual(order.supplier_reservation_status, "pending")
        self.assertEqual(order.supplier_reference, "PO-777")
        self.assertEqual(order.supplier_notes, "confirmed by supplier")

    def test_merge_moves_allocations_to_primary(self):
        from checkout.models import InventoryAllocation
        self._auth()
        res1 = self._create_order(self.variant.id, qty=1)
        res2 = self._create_order(self.variant_remote.id, qty=1)
        oid1, oid2 = res1.json()["id"], res2.json()["id"]

        res = self.client.post(
            "/api/v1/ops/orders/actions/merge",
            data={"primary_order_id": oid1, "merged_order_ids": [oid2]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            set(InventoryAllocation.objects.filter(
                order_id=oid1).values_list("qty", flat=True)),
            {1, 1})
        self.assertFalse(
            InventoryAllocation.objects.filter(order_id=oid2).exists())
        order = Order.objects.get(id=oid1)
        self.assertEqual(order.supplier_reservation_status, "pending")
        self.assertEqual(
            sorted(order.fulfillment_parts.values_list("route", flat=True)),
            ["own_stock", "via_local"])

    def test_supplier_code_filter_matches_allocations(self):
        self._auth()
        res = self._create_order(self.variant_remote.id, qty=1)
        oid = res.json()["id"]
        res = self.client.get(
            "/api/v1/ops/orders",
            {"supplier_code": "suppx"}, HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        ids = [r["id"] for r in res.json()["results"]]
        self.assertIn(oid, ids)

    def test_supplier_status_and_barcode_filters(self):
        self._auth()
        res = self._create_order(self.variant_remote.id, qty=1)
        oid = res.json()["id"]

        # manager marks the order manually after ordering at the supplier
        self.client.patch(
            f"/api/v1/ops/orders/{oid}/supplier",
            data={"supplier_reservation_status": "pending"},
            content_type="application/json", HTTP_HOST="ops.local")

        res = self.client.get(
            "/api/v1/ops/orders",
            {"supplier_status": "pending"}, HTTP_HOST="ops.local")
        ids = [r["id"] for r in res.json()["results"]]
        self.assertIn(oid, ids)

        res = self.client.get(
            "/api/v1/ops/orders",
            {"supplier_status": "reserved"}, HTTP_HOST="ops.local")
        ids = [r["id"] for r in res.json()["results"]]
        self.assertNotIn(oid, ids)

        # barcode (EAN) lookup through product_q — scanner input
        self.variant_remote.barcode = "4770000000000"
        self.variant_remote.save(update_fields=["barcode"])
        res = self.client.get(
            "/api/v1/ops/orders",
            {"product_q": "4770000000000"}, HTTP_HOST="ops.local")
        ids = [r["id"] for r in res.json()["results"]]
        self.assertIn(oid, ids)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OpsLineEditDiscountTests(TestCase):
    """Order line editing (qty/price/name) and order discounts
    (percent/amount/coupon) with balance reconciliation."""

    def setUp(self):
        from catalog.models import TaxRate
        from shipping.models import ShippingMethod, ShippingRate

        self.client = Client()
        self.shop = Shop.objects.create(
            code="opsd", name="OpsD", primary_domain="ops.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)
        self.staff = User.objects.create_user(
            email="staffd@example.com", password="pass1234", is_staff=True)
        self.customer = User.objects.create_user(
            email="custd@example.com", password="pass1234")

        tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        import datetime
        TaxRate.objects.get_or_create(
            tax_class=tax, country_code="LT",
            defaults={"rate": "0.21",
                      "valid_from": datetime.date(2020, 1, 1),
                      "is_active": True})

        self.local_wh = Warehouse.objects.create(
            code="locwh", name="Local WH", country_code="LT",
            kind=Warehouse.Kind.LOCAL, sort_order=0, is_active=True)

        cat = Category.objects.create(
            name="C", slug=f"c4-{self._testMethodName.lower()}", is_active=True)
        product = Product.objects.create(
            sku="P-4", name="Reel", slug=f"p4-{self._testMethodName.lower()}",
            tax_class=tax, category=cat, is_active=True)
        self.variant = Variant.objects.create(
            product=product, sku="V-400", name="v1",
            price_eur="10.00", is_active=True)
        InventoryItem.objects.create(
            variant=self.variant, warehouse=self.local_wh, qty_on_hand=10)

        sm, _ = ShippingMethod.objects.get_or_create(
            code="dpd_locker", defaults={
                "name": "DPD locker", "carrier_code": "dpd",
                "is_active": True})
        ShippingRate.objects.update_or_create(
            method=sm, country_code="LT",
            defaults={"net_eur": "2.00", "is_active": True})

    def _auth(self):
        self.client.cookies["access_token"] = issue_access_token(
            user_id=self.staff.id)

    def _create_order(self, qty=2):
        res = self.client.post(
            "/api/v1/ops/orders",
            data={
                "user_id": self.customer.id,
                "shipping_method": "dpd_locker",
                "lines": [{"variant_id": self.variant.id, "qty": qty}],
            },
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()["id"]

    def _line(self, oid):
        res = self.client.get(
            f"/api/v1/ops/orders/{oid}", HTTP_HOST="ops.local")
        return res.json()["matched_lines"][0]

    def test_line_price_edit_gross(self):
        from decimal import Decimal as D
        self._auth()
        oid = self._create_order(qty=2)
        line = self._line(oid)

        res = self.client.patch(
            f"/api/v1/ops/orders/{oid}/lines/{line['order_line_id']}",
            data={"unit_gross": "9.50"}, content_type="application/json",
            HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])

        m = self._line(oid)
        self.assertEqual(m["unit_gross"], "9.50")
        self.assertEqual(m["line_total_gross"], "19.00")
        order = Order.objects.get(id=oid)
        # shipping 2.00 net * 1.21 = 2.42
        self.assertEqual(order.total_gross, D("21.42"))

    def test_line_qty_and_name_edit(self):
        self._auth()
        oid = self._create_order(qty=2)
        line = self._line(oid)

        res = self.client.patch(
            f"/api/v1/ops/orders/{oid}/lines/{line['order_line_id']}",
            data={"qty": 3, "name": "Custom name"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        m = self._line(oid)
        self.assertEqual(m["qty"], 3)
        self.assertEqual(m["name"], "Custom name")

        res = self.client.patch(
            f"/api/v1/ops/orders/{oid}/lines/{line['order_line_id']}",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

    def test_percent_discount_reduces_total(self):
        from decimal import Decimal as D
        self._auth()
        oid = self._create_order(qty=2)  # items net 20.00

        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/discount",
            data={"kind": "percent", "value": "10"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])

        out = res.json()
        self.assertEqual(out["discounts"][0]["kind"], "manual")
        self.assertEqual(out["discounts"][0]["gross"], "2.42")
        order = Order.objects.get(id=oid)
        self.assertEqual(order.total_gross, D("24.20") + D("2.42") - D("2.42"))

    def test_no_ops_discount_on_gift_card_lines(self):
        from promotions.models import Coupon
        self._auth()
        oid = self._create_order(qty=2)
        self.variant.product.is_gift_card = True
        self.variant.product.save(update_fields=["is_gift_card"])
        Coupon.objects.create(code="gcx", percent_off=10, is_active=True)
        for data in ({"kind": "percent", "value": "10"},
                     {"kind": "amount", "value": "5.00"},
                     {"kind": "coupon", "code": "gcx"}):
            res = self.client.post(
                f"/api/v1/ops/orders/{oid}/discount", data=data,
                content_type="application/json", HTTP_HOST="ops.local")
            self.assertEqual(res.status_code, 400, (data, res.content[:300]))
        self.assertFalse(Order.objects.get(id=oid).discounts.exists())

    def test_amount_discount_capped_at_items(self):
        from decimal import Decimal as D
        self._auth()
        oid = self._create_order(qty=1)  # items gross 12.10

        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/discount",
            data={"kind": "amount", "value": "5.00", "name": "Apology"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        d = res.json()["discounts"][0]
        self.assertEqual(d["name"], "Apology")
        self.assertEqual(d["gross"], "5.00")

        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/discount",
            data={"kind": "amount", "value": "999.00"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        order = Order.objects.get(id=oid)
        # capped: discounts cover items only; shipping still due
        self.assertGreater(order.total_gross, D("0.00"))
        self.assertEqual(order.total_gross, order.shipping_gross)

    def test_coupon_discount_applies_and_reserves(self):
        from promotions.models import Coupon, CouponRedemption
        self._auth()
        Coupon.objects.create(
            code="sale10", name="Sale 10%", percent_off=10, is_active=True)
        oid = self._create_order(qty=2)  # items net 20.00 -> -2.00 net

        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/discount",
            data={"kind": "coupon", "code": "SALE10"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        d = res.json()["discounts"][0]
        self.assertEqual(d["kind"], "coupon")
        self.assertEqual(d["code"], "sale10")
        self.assertEqual(d["net"], "2.00")
        self.assertTrue(
            CouponRedemption.objects.filter(order_id=oid).exists())

        # second coupon rejected
        Coupon.objects.create(code="x5", percent_off=5, is_active=True)
        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/discount",
            data={"kind": "coupon", "code": "x5"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 409)

    def test_coupon_invalid_and_remove_releases(self):
        from promotions.models import Coupon, CouponRedemption
        self._auth()
        oid = self._create_order(qty=1)

        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/discount",
            data={"kind": "coupon", "code": "nope"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

        coupon = Coupon.objects.create(
            code="ok5", percent_off=5, is_active=True)
        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/discount",
            data={"kind": "coupon", "code": "ok5"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        did = res.json()["discounts"][0]["id"]
        coupon.refresh_from_db()
        self.assertEqual(int(coupon.times_redeemed), 1)

        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/discounts/{did}/remove",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["discounts"], [])
        self.assertFalse(
            CouponRedemption.objects.filter(order_id=oid).exists())
        coupon.refresh_from_db()
        self.assertEqual(int(coupon.times_redeemed), 0) 


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OpsInvoiceEndpointsTests(OpsLineEditDiscountTests):
    """Invoice issue / credit / cancel ops endpoints."""

    def test_issue_credit_cancel_flow(self):
        from billing.models import Invoice
        self._auth()
        oid = self._create_order(qty=2)

        # no invoice yet -> issue manually
        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/invoice",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        inv = res.json()
        self.assertEqual(inv["kind"], "sales")
        self.assertEqual(inv["status"], "issued")
        self.assertTrue(inv["number"].startswith("SF-"))

        # full credit
        res = self.client.post(
            f"/api/v1/ops/invoices/{inv['id']}/credit",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        credit = res.json()
        self.assertEqual(credit["kind"], "credit")
        self.assertTrue(credit["number"].startswith("KRF-"))
        self.assertEqual(credit["credit_of_number"], inv["number"])
        self.assertTrue(credit["total_gross"].startswith("-"))

        # second full credit rejected (lines already fully credited)
        res = self.client.post(
            f"/api/v1/ops/invoices/{inv['id']}/credit",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

        # cancel the credit
        res = self.client.post(
            f"/api/v1/ops/invoices/{credit['id']}/cancel",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "cancelled")

        # after cancelling, crediting works again
        res = self.client.post(
            f"/api/v1/ops/invoices/{inv['id']}/credit",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)

        self.assertEqual(
            Invoice.objects.filter(order_id=oid, kind="credit").count(), 2)

    def test_invoice_list_scoped_to_order(self):
        self._auth()
        oid = self._create_order(qty=1)
        self.client.post(
            f"/api/v1/ops/orders/{oid}/invoice",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        res = self.client.get(
            "/api/v1/ops/invoices", {"order_id": oid}, HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()), 1)
        self.assertEqual(res.json()[0]["order_id"], oid)


class OpsReturnTests(OpsLineEditDiscountTests):
    """RMA lifecycle: create -> approve -> receive -> credit."""

    def _deliver(self, oid, days_ago=1):
        from django.utils import timezone
        order = Order.objects.get(id=oid)
        order.delivered_at = timezone.now() - timezone.timedelta(
            days=days_ago)
        order.save(update_fields=["delivered_at"])

    def _create_return(self, oid, line, qty=1, **extra):
        payload = {
            "lines": [{"order_line_id": line["order_line_id"], "qty": qty}],
            **extra,
        }
        return self.client.post(
            f"/api/v1/ops/orders/{oid}/returns",
            data=payload, content_type="application/json",
            HTTP_HOST="ops.local")

    def test_return_full_lifecycle(self):
        self._auth()
        oid = self._create_order(qty=2)
        self._deliver(oid)
        line = self._line(oid)

        res = self._create_return(oid, line, qty=1, approve=False)
        self.assertEqual(res.status_code, 200, res.content[:300])
        ret = res.json()
        self.assertEqual(ret["status"], "pending")
        self.assertTrue(ret["number"].startswith("RMA-"))

        res = self.client.post(
            f"/api/v1/ops/returns/{ret['id']}/status/approved",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["status"], "approved")

        # return shipment with tracking
        res = self.client.post(
            f"/api/v1/ops/returns/{ret['id']}/shipment",
            data={"carrier_code": "dpd", "tracking_number": "R123"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["tracking_number"], "R123")

        # receive goods
        rl = res.json()["lines"][0]
        res = self.client.post(
            f"/api/v1/ops/returns/{ret['id']}/receive",
            data={"lines": [{"return_line_id": rl["id"], "qty": 1}]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["status"], "received")
        self.assertEqual(res.json()["lines"][0]["received_qty"], 1)

        # credit requires a sales invoice first
        res = self.client.post(
            f"/api/v1/ops/returns/{ret['id']}/credit",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)
        self.client.post(
            f"/api/v1/ops/orders/{oid}/invoice",
            data={}, content_type="application/json", HTTP_HOST="ops.local")

        res = self.client.post(
            f"/api/v1/ops/returns/{ret['id']}/credit",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        out = res.json()
        self.assertEqual(out["status"], "completed")
        self.assertEqual(out["lines"][0]["credited_qty"], 1)
        self.assertTrue(out["credit_invoice_number"].startswith("KRF-"))

    def test_return_qty_and_window_validation(self):
        from django.utils import timezone
        self._auth()
        oid = self._create_order(qty=2)
        self._deliver(oid)
        line = self._line(oid)

        res = self._create_return(oid, line, qty=5)
        self.assertEqual(res.status_code, 400)

        res = self._create_return(oid, line, qty=2)
        self.assertEqual(res.status_code, 200)
        # cumulative: a second return for the same line is capped
        res = self._create_return(oid, line, qty=1)
        self.assertEqual(res.status_code, 400)

        # expired window: delivered 30d ago, default 14d
        oid2 = self._create_order(qty=1)
        self._deliver(oid2, days_ago=30)
        line2 = self._line(oid2)
        res = self._create_return(oid2, line2, qty=1)
        self.assertEqual(res.status_code, 400)
        res = self._create_return(oid2, line2, qty=1, allow_expired=True)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_non_returnable_product_blocked(self):
        self._auth()
        p = self.variant.product
        p.returnable = False
        p.save(update_fields=["returnable"])
        oid = self._create_order(qty=1)
        self._deliver(oid)
        line = self._line(oid)
        res = self._create_return(oid, line, qty=1)
        self.assertEqual(res.status_code, 400)

    def test_fully_received_return_emails_customer_once(self):
        from notifications.models import OutboundEmail

        self._auth()
        oid = self._create_order(qty=1)
        self._deliver(oid)
        ret = self._create_return(oid, self._line(oid), qty=1).json()
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(
                f"/api/v1/ops/returns/{ret['id']}/receive",
                data={"lines": [{"return_line_id": ret["lines"][0]["id"], "qty": 1}]},
                content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        mail = OutboundEmail.objects.get(template_key="return_received")
        self.assertIn(ret["number"], mail.subject)

    def test_partial_receive_then_status_received_lists_received_qty(self):
        from unittest import mock

        self._auth()
        oid = self._create_order(qty=2)
        self._deliver(oid)
        ret = self._create_return(oid, self._line(oid), qty=2).json()
        res = self.client.post(
            f"/api/v1/ops/returns/{ret['id']}/receive",
            data={"lines": [{"return_line_id": ret["lines"][0]["id"], "qty": 1}]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        with mock.patch("checkout.customer_emails._send", return_value=True) as send, \
                self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(f"/api/v1/ops/returns/{ret['id']}/status/received",
                                   HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        key, ctx = send.call_args.args[1], send.call_args.args[2]
        self.assertEqual(key, "return_received")
        self.assertEqual([ln["qty"] for ln in ctx["return_lines"]], [1])

    def test_receive_restocks_inventory(self):
        self._auth()
        oid = self._create_order(qty=2)
        self._deliver(oid)
        line = self._line(oid)
        before = InventoryItem.objects.get(
            variant=self.variant, warehouse=self.local_wh).qty_on_hand

        res = self._create_return(oid, line, qty=1)
        ret = res.json()
        rl = ret["lines"][0]
        res = self.client.post(
            f"/api/v1/ops/returns/{ret['id']}/receive",
            data={
                "lines": [{"return_line_id": rl["id"], "qty": 1}],
                "restock_warehouse_id": self.local_wh.id,
            },
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        after = InventoryItem.objects.get(
            variant=self.variant, warehouse=self.local_wh).qty_on_hand
        self.assertEqual(after, before + 1)

        # receiving more than requested is rejected
        res = self.client.post(
            f"/api/v1/ops/returns/{ret['id']}/receive",
            data={"lines": [{"return_line_id": rl["id"], "qty": 1}]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

    def test_return_reject_and_cancel(self):
        self._auth()
        oid = self._create_order(qty=1)
        self._deliver(oid)
        line = self._line(oid)

        res = self._create_return(oid, line, qty=1, approve=False)
        rid = res.json()["id"]
        res = self.client.post(
            f"/api/v1/ops/returns/{rid}/status/rejected",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        # rejected is terminal
        res = self.client.post(
            f"/api/v1/ops/returns/{rid}/status/approved",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)
        # rejected returns free up the qty for a new request
        res = self._create_return(oid, line, qty=1)
        self.assertEqual(res.status_code, 200)


class OpsCustomersAndDocumentsTests(OpsLineEditDiscountTests):
    """Customer detail regression + invoices registry endpoint."""

    def test_customer_detail_returns_stats(self):
        self._auth()
        self._create_order(qty=1)
        res = self.client.get(
            f"/api/v1/ops/customers/{self.customer.id}",
            HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        j = res.json()
        self.assertEqual(j["email"], self.customer.email)
        self.assertEqual(j["orders_count"], 1)
        self.assertEqual(len(j["orders"]), 1)

    def test_invoices_registry_filters(self):
        self._auth()
        oid = self._create_order(qty=1)
        self.client.post(
            f"/api/v1/ops/orders/{oid}/invoice",
            data={}, content_type="application/json", HTTP_HOST="ops.local")

        res = self.client.get(
            "/api/v1/ops/invoices/registry", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        j = res.json()
        self.assertEqual(j["total_count"], 1)
        inv = j["results"][0]
        self.assertEqual(inv["kind"], "sales")
        self.assertEqual(inv["order_id"], oid)
        self.assertEqual(inv["buyer_email"], self.customer.email)

        # kind filter excludes sales
        res = self.client.get(
            "/api/v1/ops/invoices/registry", {"kind": "credit"},
            HTTP_HOST="ops.local")
        self.assertEqual(res.json()["total_count"], 0)

        # q matches invoice number / buyer email
        res = self.client.get(
            "/api/v1/ops/invoices/registry", {"q": inv["number"]},
            HTTP_HOST="ops.local")
        self.assertEqual(res.json()["total_count"], 1)
        res = self.client.get(
            "/api/v1/ops/invoices/registry", {"q": "nomatch"},
            HTTP_HOST="ops.local")
        self.assertEqual(res.json()["total_count"], 0)

    def test_products_and_inventory_have_thumbnails(self):
        self._auth()
        res = self.client.get(
            "/api/v1/ops/catalog/products", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertIn("thumbnail_url", res.json()["results"][0])
        res = self.client.get(
            "/api/v1/ops/inventory/items", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        item = res.json()["results"][0]
        self.assertIn("thumbnail_url", item)
        self.assertIn("product_id", item)


class OpsInvoiceExportTests(OpsLineEditDiscountTests):
    """Bulk invoice export: PDF zip + CSV."""

    def _issue_invoice(self, oid):
        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/invoice",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()

    def test_csv_export(self):
        self._auth()
        oid = self._create_order(qty=1)
        inv = self._issue_invoice(oid)

        res = self.client.post(
            "/api/v1/ops/invoices/export",
            data={"format": "csv", "invoice_ids": [inv["id"]]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertIn("text/csv", res["Content-Type"])
        body = b"".join(res.streaming_content).decode("utf-8-sig")
        rows = [r for r in body.strip().split("\r\n")]
        self.assertEqual(len(rows), 2)
        self.assertIn("number;kind;status", rows[0])
        self.assertIn(inv["number"], rows[1])
        self.assertIn(self.customer.email, rows[1])

    def test_zip_export_and_limits(self):
        self._auth()
        oid = self._create_order(qty=1)
        inv = self._issue_invoice(oid)

        res = self.client.post(
            "/api/v1/ops/invoices/export",
            data={"format": "pdf_zip", "invoice_ids": [inv["id"]]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], "application/zip")
        import io, zipfile
        zf = zipfile.ZipFile(io.BytesIO(b"".join(res.streaming_content)))
        self.assertEqual(zf.namelist(), [f"{inv['number']}.pdf"])
        self.assertTrue(zf.read(zf.namelist()[0]).startswith(b"%PDF"))

        # no documents -> 404; bad format -> 400
        res = self.client.post(
            "/api/v1/ops/invoices/export",
            data={"format": "csv", "invoice_ids": [99999]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 404)
        res = self.client.post(
            "/api/v1/ops/invoices/export",
            data={"format": "xlsx", "invoice_ids": [inv["id"]]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

        # filter-based export (no ids) uses registry filters
        res = self.client.post(
            "/api/v1/ops/invoices/export",
            data={"format": "csv", "kind": "credit"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 404)
        res = self.client.post(
            "/api/v1/ops/invoices/export",
            data={"format": "csv", "kind": "sales"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)


class OpsRefundFlowTests(OpsLineEditDiscountTests):
    """Montonio refunds: credit -> pending refund -> submit -> webhook."""

    def _paid_order(self):
        oid = self._create_order(qty=2)
        order = Order.objects.get(id=oid)
        order.payment_status = Order.PaymentStatus.PAID
        order.save(update_fields=["payment_status"])
        PaymentIntent.objects.create(
            order=order,
            provider=PaymentIntent.Provider.MONTONIO,
            status=PaymentIntent.Status.SUCCEEDED,
            amount_gross=order.total_gross,
            currency="EUR",
            external_id="order-uuid-1",
        )
        return oid, order

    def _credit_order(self, oid):
        inv = self.client.post(
            f"/api/v1/ops/orders/{oid}/invoice",
            data={}, content_type="application/json", HTTP_HOST="ops.local"
        ).json()
        res = self.client.post(
            f"/api/v1/ops/invoices/{inv['id']}/credit",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()

    def test_credit_creates_pending_refund(self):
        from checkout.models import Surcharge
        from checkout.surcharges import balance_due
        self._auth()
        oid, order = self._paid_order()
        credit = self._credit_order(oid)

        order.refresh_from_db()
        self.assertLess(balance_due(order=order), 0)
        s = order.surcharges.get(
            direction=Surcharge.Direction.REFUND,
            status=Surcharge.Status.PENDING)
        self.assertEqual(
            str(s.amount_gross), credit["total_gross"].lstrip("-"))
        self.assertEqual(s.source, Surcharge.Source.AUTO)
        self.assertFalse(s.external_id)

    def test_refund_submit_and_cancel_guard(self):
        from unittest.mock import patch
        from checkout.models import Surcharge
        self._auth()
        oid, order = self._paid_order()
        self._credit_order(oid)
        s = order.surcharges.get(direction=Surcharge.Direction.REFUND)

        with patch(
            "payments.montonio.create_refund",
            return_value={"uuid": "refund-uuid-1", "status": "PENDING"},
        ):
            res = self.client.post(
                f"/api/v1/ops/surcharges/{s.id}/refund",
                data={}, content_type="application/json",
                HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        out = res.json()
        self.assertEqual(out["status"], "pending")
        self.assertTrue(out["refund_in_flight"])
        s.refresh_from_db()
        self.assertEqual(s.external_id, "refund-uuid-1")
        self.assertTrue(
            s.raw_response.get("idempotency_key"))

        # in-flight rows cannot be cancelled or resubmitted
        res = self.client.post(
            f"/api/v1/ops/surcharges/{s.id}/cancel",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)
        res = self.client.post(
            f"/api/v1/ops/surcharges/{s.id}/refund",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

    def test_refund_requires_montonio_payment(self):
        from checkout.models import Surcharge
        self._auth()
        oid, order = self._paid_order()
        # a bank-transfer paid order has no Montonio intent
        pi = order.payment_intent
        pi.provider = PaymentIntent.Provider.BANK_TRANSFER
        pi.save(update_fields=["provider"])
        self._credit_order(oid)
        s = order.surcharges.get(direction=Surcharge.Direction.REFUND)
        res = self.client.post(
            f"/api/v1/ops/surcharges/{s.id}/refund",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

    def test_second_credit_while_inflight(self):
        from decimal import Decimal
        from unittest.mock import patch
        from checkout.models import Surcharge
        from checkout.surcharges import reconcile_order_balance
        self._auth()
        oid, order = self._paid_order()
        self._credit_order(oid)
        s1 = order.surcharges.get(direction=Surcharge.Direction.REFUND)
        with patch(
            "payments.montonio.create_refund",
            return_value={"uuid": "refund-uuid-1"},
        ):
            self.client.post(
                f"/api/v1/ops/surcharges/{s1.id}/refund",
                data={}, content_type="application/json",
                HTTP_HOST="ops.local")
        s1.refresh_from_db()

        # in-flight row keeps its amount; a new obligation creates a
        # separate pending row
        original_amount = s1.amount_gross
        order.items_gross = "1.00"
        order.total_gross = "10.00"
        order.save(update_fields=["items_gross", "total_gross"])
        reconcile_order_balance(order=order, reason="test")
        s1.refresh_from_db()
        self.assertEqual(s1.amount_gross, original_amount)
        extra = order.surcharges.get(
            direction=Surcharge.Direction.REFUND,
            status=Surcharge.Status.PENDING,
            external_id="")
        self.assertEqual(extra.amount_gross, Decimal("16.62"))


class PaymentMethodsEligibilityTests(OpsLineEditDiscountTests):
    """COD/Inbank provider eligibility + shipping-method scoping."""

    def test_cod_hidden_for_locker_visible_for_courier(self):
        self._auth()
        # dpd_locker requires a parcel terminal -> no COD
        res = self.client.get(
            "/api/v1/checkout/payment-options?country_code=LT"
            "&shipping_method=dpd_locker", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        ids = [o["id"] for o in res.json()]
        self.assertNotIn("cod", ids)
        self.assertIn("inbank", ids)
        self.assertIn("bank_transfer", ids)

        # courier and store pickup -> COD allowed
        for sm in ("dpd_courier", "store_pickup"):
            res = self.client.get(
                f"/api/v1/checkout/payment-options?country_code=LT"
                f"&shipping_method={sm}", HTTP_HOST="ops.local")
            ids = [o["id"] for o in res.json()]
            self.assertIn("cod", ids, sm)

    def test_cod_country_scoped_lt_only(self):
        self._auth()
        res = self.client.get(
            "/api/v1/checkout/payment-options?country_code=LV"
            "&shipping_method=dpd_courier", HTTP_HOST="ops.local")
        ids = [o["id"] for o in res.json()]
        self.assertNotIn("cod", ids)
        self.assertNotIn("inbank", ids)

    def test_inbank_option_exposes_calculator_url(self):
        self._auth()
        res = self.client.get(
            "/api/v1/checkout/payment-options?country_code=LT",
            HTTP_HOST="ops.local")
        for o in res.json():
            if o["id"] == "inbank":
                self.assertIn(
                    "calculation", o["payload"].get("calculator_url", ""))
                return
        self.fail("inbank option missing")

    def test_resolver_rejects_cod_for_locker(self):
        from checkout.api.shared import _resolve_checkout_payment_method
        from ninja.errors import HttpError
        from checkout.models import PaymentIntent
        provider, pm = _resolve_checkout_payment_method(
            code="cod", country_code="LT", shipping_method="dpd_courier")
        self.assertEqual(provider, PaymentIntent.Provider.COD)
        with self.assertRaises(HttpError):
            _resolve_checkout_payment_method(
                code="cod", country_code="LT", shipping_method="dpd_locker")
        with self.assertRaises(HttpError):
            _resolve_checkout_payment_method(
                code="cod", country_code="LV",
                shipping_method="dpd_courier")

    def test_cod_order_never_expires(self):
        from datetime import timedelta
        from django.utils import timezone
        from checkout.models import Order, PaymentIntent
        from checkout.services import expire_pending_payment_reservations
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_user(
            email="cod-test@example.com", password="x")
        order = Order.objects.create(
            user=u,
            status=Order.Status.PENDING,
            total_gross="10.00", currency="EUR", country_code="LT",
        )
        PaymentIntent.objects.create(
            order=order, provider=PaymentIntent.Provider.COD,
            status=PaymentIntent.Status.PENDING,
            amount_gross="10.00", currency="EUR")
        order.created_at = timezone.now() - timedelta(days=400)
        order.save(update_fields=["created_at"])
        expired = expire_pending_payment_reservations()
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)


@override_settings(
    ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True,
    SHOP_CONTEXT_STRICT=True)
class CheckoutProviderConfirmTests(TestCase):
    """End-to-end checkout confirm for cod / inbank providers."""

    def setUp(self):
        from accounts.jwt_utils import issue_access_token
        from accounts.models import UserAddress
        from catalog.models import (
            Brand, Category, InventoryItem, Product, TaxClass, Variant,
            Warehouse)
        from checkout.models import Cart, CartItem

        self.shop = Shop.objects.create(
            code="s", name="S", primary_domain="ops.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)

        self.user = User.objects.create_user(
            email="buyer@example.com", password="x")
        self.client.cookies["access_token"] = issue_access_token(
            user_id=self.user.id)
        self.addr = UserAddress.objects.create(
            user=self.user, full_name="Pirkėjas Vardenis",
            line1="Gatvė 1", city="Vilnius", postal_code="01100",
            country_code="LT")

        tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        import datetime
        from catalog.models import TaxRate
        TaxRate.objects.create(
            tax_class=tax, country_code="LT", rate="0.21",
            valid_from=datetime.date(2020, 1, 1), is_active=True)
        cat = Category.objects.create(
            name="C", slug="c-confirm", is_active=True)
        brand = Brand.objects.create(
            name="B", slug="b-confirm", is_active=True)
        product = Product.objects.create(
            sku="P-C", name="Prekė", slug="preke-confirm",
            tax_class=tax, brand=brand, category=cat, is_active=True)
        self.variant = Variant.objects.create(
            product=product, sku="SKU-C", name="Vnt",
            price_eur="10.00", is_active=True)
        wh = Warehouse.objects.create(
            code="lt_wh", name="LT", kind="local", country_code="LT",
            is_active=True)
        InventoryItem.objects.create(
            variant=self.variant, warehouse=wh,
            qty_on_hand=10, qty_reserved=0)
        cart = Cart.objects.create(user=self.user, shop=self.shop)
        CartItem.objects.create(cart=cart, variant=self.variant, qty=1)

    def _confirm(self, payment_method: str, shipping_method="store_pickup"):
        import json
        return self.client.post(
            "/api/v1/checkout/confirm",
            data=json.dumps({
                "shipping_address_id": self.addr.id,
                "shipping_method": shipping_method,
                "payment_method": payment_method,
                "consents": [
                    {"kind": "terms", "document_version": "v1"},
                    {"kind": "privacy", "document_version": "v1"},
                ],
            }),
            content_type="application/json",
            HTTP_HOST="ops.local",
        )

    def test_cod_confirm_creates_pending_intent_with_instructions(self):
        res = self._confirm("cod")
        self.assertEqual(res.status_code, 200, res.content[:400])
        out = res.json()
        self.assertEqual(out["payment_provider"], "cod")
        self.assertEqual(out["payment_status"], "pending")
        self.assertEqual(out["redirect_url"], "")
        self.assertIn("Sumokėsite", out["payment_instructions"])

        from checkout.models import Order
        order = Order.objects.get(id=out["order_id"])
        self.assertEqual(order.status, Order.Status.PROCESSING)
        self.assertEqual(order.payment_status, Order.PaymentStatus.COD)

    def test_cod_rejected_for_locker_shipping(self):
        res = self._confirm("cod", shipping_method="dpd_locker")
        self.assertEqual(res.status_code, 400)

    @override_settings(
        INBANK_API_KEY="k", INBANK_SHOP_UUID="shop-uuid",
        INBANK_PRODUCT_CODE="hp-test")
    def test_inbank_confirm_redirects_to_epos(self):
        from unittest.mock import patch
        from payments.inbank import PosSession

        session = PosSession(
            uuid="sess-1", redirect_url="https://epos.test/s/sess-1",
            status="pending", raw={})
        with patch(
            "payments.inbank.create_pos_session", return_value=session,
        ) as mock_create:
            res = self._confirm("inbank")
        self.assertEqual(res.status_code, 200, res.content[:400])
        out = res.json()
        self.assertEqual(out["payment_provider"], "inbank")
        self.assertEqual(out["payment_status"], "redirected")
        self.assertEqual(out["redirect_url"], "https://epos.test/s/sess-1")
        mock_create.assert_called_once()

        from checkout.models import PaymentIntent
        pi = PaymentIntent.objects.get(order_id=out["order_id"])
        self.assertEqual(pi.external_id, "sess-1")

    @override_settings(INBANK_API_KEY="", INBANK_SHOP_UUID="",
                       INBANK_PRODUCT_CODE="")
    def test_inbank_rejected_when_unconfigured(self):
        res = self._confirm("inbank")
        self.assertEqual(res.status_code, 400)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class FavoritesTests(TestCase):
    """Wishlist: guest session + user, merge on login, idempotent add."""

    def setUp(self):
        self.shop = Shop.objects.create(
            code="s", name="S", primary_domain="ops.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)
        tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        import datetime
        from catalog.models import TaxRate
        TaxRate.objects.create(
            tax_class=tax, country_code="LT", rate="0.21",
            valid_from=datetime.date(2020, 1, 1), is_active=True)
        cat = Category.objects.create(name="C", slug="c-fav", is_active=True)
        brand = Brand.objects.create(name="B", slug="b-fav", is_active=True)
        self.product = Product.objects.create(
            sku="P-F", name="Fav prekė", slug="fav-preke",
            tax_class=tax, brand=brand, category=cat, is_active=True)
        self.variant = Variant.objects.create(
            product=self.product, sku="SKU-F", name="Vnt",
            price_eur="10.00", is_active=True)
        wh = Warehouse.objects.create(
            code="fav_wh", name="WH", kind="local", country_code="LT",
            is_active=True)
        InventoryItem.objects.create(
            variant=self.variant, warehouse=wh,
            qty_on_hand=5, qty_reserved=0)

    def _post(self, client=None):
        import json
        c = client or self.client
        return c.post(
            "/api/v1/checkout/favorites",
            data=json.dumps({"variant_id": self.variant.id}),
            content_type="application/json",
            HTTP_HOST="ops.local")

    def test_guest_add_list_remove(self):
        res = self._post()
        self.assertEqual(res.status_code, 200, res.content[:300])
        out = res.json()
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["variant_ids"], [self.variant.id])
        item = out["items"][0]
        self.assertEqual(item["variant_id"], self.variant.id)
        self.assertEqual(item["product"]["slug"], "fav-preke")
        self.assertTrue(item["variants"][0]["in_stock"])

        # Idempotentus pridėjimas — count lieka 1.
        res = self._post()
        self.assertEqual(res.json()["count"], 1)

        res = self.client.delete(
            f"/api/v1/checkout/favorites/{self.variant.id}",
            HTTP_HOST="ops.local")
        self.assertEqual(res.json()["count"], 0)

    def test_guest_favorites_merge_into_user_on_login(self):
        from checkout.models import Favorite

        res = self._post()
        self.assertEqual(res.json()["count"], 1)

        user = User.objects.create_user(email="fav@example.com", password="x")
        self.client.cookies["access_token"] = issue_access_token(
            user_id=user.id)

        res = self.client.get("/api/v1/checkout/favorites",
                              HTTP_HOST="ops.local")
        out = res.json()
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["variant_ids"], [self.variant.id])
        self.assertTrue(
            Favorite.objects.filter(user=user, variant=self.variant).exists())
        self.assertFalse(
            Favorite.objects.filter(user=None, variant=self.variant).exists())

    def test_user_favorites_are_private(self):
        user = User.objects.create_user(email="fav2@example.com", password="x")
        c2 = Client()
        c2.cookies["access_token"] = issue_access_token(user_id=user.id)
        res = self._post(client=c2)
        self.assertEqual(res.json()["count"], 1)

        # Svečias mato tik savo (tuščią) sąrašą.
        res = Client().get("/api/v1/checkout/favorites", HTTP_HOST="ops.local")
        self.assertEqual(res.json()["count"], 0)

        # Kitas user'is irgi — nieko bendro.
        other = User.objects.create_user(email="other@example.com", password="x")
        c3 = Client()
        c3.cookies["access_token"] = issue_access_token(user_id=other.id)
        res = c3.get("/api/v1/checkout/favorites", HTTP_HOST="ops.local")
        self.assertEqual(res.json()["count"], 0)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class CustomerReturnTests(OpsLineEditDiscountTests):
    """Customer-facing RMA: list/detail/create/cancel scoped to own orders."""

    def _deliver(self, oid, days_ago=1):
        from django.utils import timezone
        order = Order.objects.get(id=oid)
        order.delivered_at = timezone.now() - timezone.timedelta(
            days=days_ago)
        order.save(update_fields=["delivered_at"])

    def _cust_auth(self):
        self.client.cookies["access_token"] = issue_access_token(
            user_id=self.customer.id)

    def test_full_customer_flow(self):
        self._auth()
        oid = self._create_order(qty=2)
        self._deliver(oid)
        line = self._line(oid)
        self._cust_auth()

        res = self.client.post(
            f"/api/v1/checkout/orders/{oid}/returns",
            data={"lines": [{"order_line_id": line["order_line_id"],
                             "qty": 1, "reason": "Broke"}],
                  "note": "Please refund"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        ret = res.json()
        self.assertEqual(ret["status"], "pending")
        self.assertEqual(ret["status_label"], "Laukiama patvirtinimo")
        self.assertTrue(ret["number"].startswith("RMA-"))
        self.assertEqual(ret["order_id"], oid)

        res = self.client.get("/api/v1/checkout/returns",
                              HTTP_HOST="ops.local")
        self.assertEqual(len(res.json()), 1)

        res = self.client.get(f"/api/v1/checkout/returns/{ret['id']}",
                              HTTP_HOST="ops.local")
        out = res.json()
        self.assertEqual(out["lines"][0]["qty"], 1)
        self.assertEqual(out["lines"][0]["reason"], "Broke")

        res = self.client.post(
            f"/api/v1/checkout/returns/{ret['id']}/cancel",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.json()["status"], "cancelled")

        # Terminal state — second cancel rejected.
        res = self.client.post(
            f"/api/v1/checkout/returns/{ret['id']}/cancel",
            data={}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

    def test_visibility_and_validation(self):
        self._auth()
        oid = self._create_order(qty=2)
        self._deliver(oid)
        line = self._line(oid)

        # Unauthenticated — 401.
        anon = Client()
        res = anon.get("/api/v1/checkout/returns", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 401)

        self._cust_auth()

        # Qty above ordered.
        res = self.client.post(
            f"/api/v1/checkout/orders/{oid}/returns",
            data={"lines": [{"order_line_id": line["order_line_id"], "qty": 3}]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

        # Other customer's order — 404.
        other = User.objects.create_user(email="oth@example.com", password="x")
        self.client.cookies["access_token"] = issue_access_token(
            user_id=other.id)
        res = self.client.post(
            f"/api/v1/checkout/orders/{oid}/returns",
            data={"lines": [{"order_line_id": line["order_line_id"], "qty": 1}]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 404)
        res = self.client.get("/api/v1/checkout/returns", HTTP_HOST="ops.local")
        self.assertEqual(res.json(), [])

        # Foreign detail is invisible.
        self._cust_auth()
        res = self.client.post(
            f"/api/v1/checkout/orders/{oid}/returns",
            data={"lines": [{"order_line_id": line["order_line_id"], "qty": 1}]},
            content_type="application/json", HTTP_HOST="ops.local")
        rid = res.json()["id"]
        self.client.cookies["access_token"] = issue_access_token(
            user_id=other.id)
        res = self.client.get(f"/api/v1/checkout/returns/{rid}",
                              HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 404)

    def test_expired_window_and_nonreturnable(self):
        from django.utils import timezone
        self._auth()
        oid = self._create_order(qty=1)
        self._deliver(oid, days_ago=365)
        line = self._line(oid)
        self._cust_auth()
        res = self.client.post(
            f"/api/v1/checkout/orders/{oid}/returns",
            data={"lines": [{"order_line_id": line["order_line_id"], "qty": 1}]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

        # Non-returnable product.
        product = self.variant.product
        product.returnable = False
        product.save(update_fields=["returnable"])
        self._auth()
        oid2 = self._create_order(qty=1)
        self._deliver(oid2)
        line2 = self._line(oid2)
        self._cust_auth()
        res = self.client.post(
            f"/api/v1/checkout/orders/{oid2}/returns",
            data={"lines": [{"order_line_id": line2["order_line_id"], "qty": 1}]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)


class GiftCardCheckoutTests(CheckoutProviderConfirmTests):
    """Gift card as a stored-value payment method at confirm."""

    def setUp(self):
        super().setUp()
        from giftcards.models import GiftCard
        from payments.models import PaymentMethod
        PaymentMethod.objects.create(
            code="gift_card", name="Dovanų kortelė", provider="gift_card",
            is_active=True)
        self.card = GiftCard.objects.create(
            code="TESTCARD1234", initial_amount="100.00", balance="100.00")

    def _confirm_gc(self, code="TESTCARD1234", extra=None):
        import json
        payload = {
            "shipping_address_id": self.addr.id,
            "shipping_method": "store_pickup",
            "payment_method": "gift_card",
            "gift_card_code": code,
            "consents": [
                {"kind": "terms", "document_version": "v1"},
                {"kind": "privacy", "document_version": "v1"},
            ],
            **(extra or {}),
        }
        return self.client.post(
            "/api/v1/checkout/confirm", data=json.dumps(payload),
            content_type="application/json", HTTP_HOST="ops.local")

    def test_paid_with_gift_card(self):
        res = self._confirm_gc()
        self.assertEqual(res.status_code, 200, res.content[:400])
        out = res.json()
        self.assertEqual(out["payment_provider"], "gift_card")
        self.assertEqual(out["payment_status"], "succeeded")

        order = Order.objects.get(id=out["order_id"])
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)

        self.card.refresh_from_db()
        self.assertEqual(
            self.card.balance,
            (Decimal("100.00") - order.total_gross).quantize(Decimal("0.01")))
        self.assertEqual(self.card.owner_id, self.user.id)

        from giftcards.models import GiftCardTransaction
        tx = GiftCardTransaction.objects.get(card=self.card)
        self.assertEqual(tx.kind, "debit")
        self.assertEqual(tx.order_id, order.id)
        self.assertEqual(tx.balance_after, self.card.balance)

    def test_insufficient_balance_rolls_back_order(self):
        self.card.balance = "1.00"
        self.card.save(update_fields=["balance"])
        res = self._confirm_gc()
        self.assertEqual(res.status_code, 400)
        self.assertFalse(Order.objects.filter(user=self.user).exists())
        self.assertFalse(
            PaymentIntent.objects.filter(order__user=self.user).exists())

    def test_unknown_code_and_missing_code(self):
        res = self._confirm_gc("NOSUCHCODE")
        self.assertEqual(res.status_code, 400)
        res = self._confirm_gc("")
        self.assertEqual(res.status_code, 400)

    def test_mine_redeem_check(self):
        # Claim via /redeem then list.
        res = self.client.post(
            "/api/v1/giftcards/redeem",
            data={"code": "testcard1234"}, content_type="application/json",
            HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.card.refresh_from_db()
        self.assertEqual(self.card.owner_id, self.user.id)

        res = self.client.get("/api/v1/giftcards/mine", HTTP_HOST="ops.local")
        out = res.json()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["balance"], "100.00")

        # Someone else's card cannot be claimed/checked.
        other = User.objects.create_user(email="o2@example.com", password="x")
        self.client.cookies["access_token"] = issue_access_token(
            user_id=other.id)
        res = self.client.post(
            "/api/v1/giftcards/check",
            data={"code": "TESTCARD1234"}, content_type="application/json",
            HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

    def _confirm_split(self, *, code, payment_method, extra=None):
        """Gift card code + a REAL payment method (split tender)."""
        import json
        payload = {
            "shipping_address_id": self.addr.id,
            "shipping_method": "store_pickup",
            "payment_method": payment_method,
            "gift_card_code": code,
            "consents": [
                {"kind": "terms", "document_version": "v1"},
                {"kind": "privacy", "document_version": "v1"},
            ],
            **(extra or {}),
        }
        return self.client.post(
            "/api/v1/checkout/confirm", data=json.dumps(payload),
            content_type="application/json", HTTP_HOST="ops.local")

    def test_partial_cover_split_tender_bank_transfer(self):
        """Card covers part; remainder goes to bank transfer PI."""
        self.card.balance = "5.00"
        self.card.save(update_fields=["balance"])
        res = self._confirm_split(code="TESTCARD1234",
                                payment_method="bank_transfer")
        self.assertEqual(res.status_code, 200, res.content[:400])
        out = res.json()
        self.assertEqual(out["payment_provider"], "bank_transfer")
        self.assertEqual(out["payment_status"], "pending")

        order = Order.objects.get(id=out["order_id"])
        pi = order.payment_intent
        self.assertEqual(pi.gift_card_amount, Decimal("5.00"))
        self.assertEqual(
            pi.amount_gross,
            (order.total_gross - Decimal("5.00")).quantize(Decimal("0.01")))

        self.card.refresh_from_db()
        self.assertEqual(self.card.balance, Decimal("0.00"))
        self.assertEqual(self.card.status, "depleted")

    def test_bank_transfer_order_received_email_has_remaining_amount(self):
        from notifications.models import OutboundEmail

        self.card.balance = "5.00"
        self.card.save(update_fields=["balance"])
        res = self._confirm_split(code="TESTCARD1234", payment_method="bank_transfer")
        self.assertEqual(res.status_code, 200, res.content[:400])
        order = Order.objects.get(id=res.json()["order_id"])
        mail = OutboundEmail.objects.get(template_key="order_received")
        remaining = f"{order.payment_intent.amount_gross:.2f}".replace(".", ",")
        self.assertIn(f"Suma: {remaining}", mail.body_text)
        self.assertIn(f"#{order.id}", mail.subject)

    def test_balance_exceeds_total_keeps_remainder(self):
        """Card balance > order total → debits only total, keeps rest."""
        res = self._confirm_split(code="TESTCARD1234",
                                  payment_method="bank_transfer")
        self.assertEqual(res.status_code, 200, res.content[:400])
        out = res.json()
        self.assertEqual(out["payment_provider"], "gift_card")
        self.assertEqual(out["payment_status"], "succeeded")

        order = Order.objects.get(id=out["order_id"])
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)
        pi = order.payment_intent
        self.assertEqual(pi.gift_card_amount, order.total_gross)
        self.assertEqual(pi.amount_gross, order.total_gross)

        self.card.refresh_from_db()
        self.assertEqual(
            self.card.balance,
            (Decimal("100.00") - order.total_gross).quantize(Decimal("0.01")))

    @override_settings(
        INBANK_API_KEY="k", INBANK_SHOP_UUID="shop-uuid",
        INBANK_PRODUCT_CODE="hp-test")
    def test_inbank_cannot_combine_with_gift_card(self):
        res = self._confirm_split(code="TESTCARD1234",
                                  payment_method="inbank")
        self.assertEqual(res.status_code, 400)
        self.assertFalse(Order.objects.filter(user=self.user).exists())

    def test_failed_payment_restores_card_balance(self):
        """Partial debit reversed when order/payment is cancelled."""
        self.card.balance = "5.00"
        self.card.save(update_fields=["balance"])
        res = self._confirm_split(code="TESTCARD1234",
                                  payment_method="bank_transfer")
        self.assertEqual(res.status_code, 200)
        order = Order.objects.get(id=res.json()["order_id"])

        from giftcards.services import restore_card_debits_for_order
        restored = restore_card_debits_for_order(order=order)
        self.assertEqual(restored, Decimal("5.00"))

        self.card.refresh_from_db()
        self.assertEqual(self.card.balance, Decimal("5.00"))
        self.assertEqual(self.card.status, "active")

        # Idempotent — second restore is a no-op.
        restored2 = restore_card_debits_for_order(order=order)
        self.assertEqual(restored2, Decimal("0.00"))
        self.card.refresh_from_db()
        self.assertEqual(self.card.balance, Decimal("5.00"))

    def test_expired_pending_order_restores_card(self):
        from django.utils import timezone
        from checkout.services import expire_pending_payment_reservations
        self.card.balance = "5.00"
        self.card.save(update_fields=["balance"])
        res = self._confirm_split(code="TESTCARD1234",
                                  payment_method="bank_transfer")
        order = Order.objects.get(id=res.json()["order_id"])
        order.created_at = timezone.now() - timezone.timedelta(days=30)
        order.save(update_fields=["created_at"])

        n = expire_pending_payment_reservations()
        self.assertEqual(n, 1)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.card.refresh_from_db()
        self.assertEqual(self.card.balance, Decimal("5.00"))


class GiftCardPurchaseTests(CheckoutProviderConfirmTests):
    """Buying a gift card as a catalog product (is_gift_card=True)."""

    def setUp(self):
        super().setUp()
        from catalog.models import Product, TaxClass, Variant
        from checkout.models import CartItem
        tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        self.gc_product = Product.objects.create(
            sku="GC-50", name="Dovanų kortelė", slug="dovanu-kortele",
            tax_class=tax, is_active=True, is_gift_card=True)
        # 41.32 net × 21% VAT = 50.00 gross face value.
        self.gc_variant = Variant.objects.create(
            product=self.gc_product, sku="GC-50-V", name="50 €",
            price_eur="41.32", is_active=True)

    def _digital_cart(self):
        """Replace the physical cart contents with only gift-card lines."""
        from checkout.models import CartItem
        cart = self.user.carts.get(shop=self.shop)
        CartItem.objects.filter(cart=cart).delete()
        CartItem.objects.create(cart=cart, variant=self.gc_variant, qty=2)

    def _confirm_digital(self, payment_method: str, extra=None):
        import json
        payload = {
            "shipping_method": "digital",
            "payment_method": payment_method,
            "consents": [
                {"kind": "terms", "document_version": "v1"},
                {"kind": "privacy", "document_version": "v1"},
            ],
            **(extra or {}),
        }
        return self.client.post(
            "/api/v1/checkout/confirm", data=json.dumps(payload),
            content_type="application/json", HTTP_HOST="ops.local")

    def test_digital_preview_without_address(self):
        self._digital_cart()
        res = self.client.post(
            "/api/v1/checkout/preview",
            data={"payment_method": "bank_transfer"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:400])
        out = res.json()
        self.assertTrue(out["is_digital"])
        self.assertEqual(out["shipping_total"]["gross"], "0.00")
        self.assertTrue(all(i["is_gift_card"] for i in out["items"]))

    def test_no_discounts_on_gift_cards(self):
        """Nei kuponai, nei akcijos dovanų kortelėms netaikomi."""
        from promotions.models import Coupon, PromoRule
        self._digital_cart()
        PromoRule.objects.create(name="Visoms -50%", percent_off=50, is_active=True)
        Coupon.objects.create(code="gc10", percent_off=10, is_active=True)

        res = self.client.post(
            "/api/v1/checkout/preview",
            data={"payment_method": "bank_transfer"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:400])
        self.assertEqual(res.json()["items"][0]["unit_price"]["gross"], "50.00")

        res = self.client.post(
            "/api/v1/checkout/preview",
            data={"payment_method": "bank_transfer", "coupon_code": "gc10"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400, res.content[:400])

        Coupon.objects.create(code="gcship", free_shipping=True, is_active=True)
        res = self.client.post(
            "/api/v1/checkout/preview",
            data={"payment_method": "bank_transfer", "coupon_code": "gcship"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400, res.content[:400])

    def test_digital_confirm_issues_cards_on_paid(self):
        self._digital_cart()
        res = self._confirm_digital("bank_transfer")
        self.assertEqual(res.status_code, 200, res.content[:400])
        order = Order.objects.get(id=res.json()["order_id"])
        self.assertEqual(order.shipping_method, "digital")
        self.assertEqual(order.shipping_gross, Decimal("0.00"))
        self.assertEqual(order.status, Order.Status.PENDING)

        # Payment completes (ops mark-paid path side-effects).
        from checkout.services import finalize_paid_order
        order.payment_status = Order.PaymentStatus.PAID
        order.save(update_fields=["payment_status"])
        finalize_paid_order(order_id=order.id)

        order.refresh_from_db()
        self.assertEqual(order.delivery_status, Order.DeliveryStatus.DELIVERED)

        from giftcards.models import GiftCard, GiftCardTransaction
        cards = list(order.issued_gift_cards.all())
        self.assertEqual(len(cards), 2)  # qty=2 → dvi kortelės
        for c in cards:
            self.assertEqual(c.initial_amount, Decimal("50.00"))
            self.assertEqual(c.balance, Decimal("50.00"))
            self.assertEqual(c.purchaser_id, self.user.id)
        self.assertEqual(
            GiftCardTransaction.objects.filter(kind="issue").count(), 2)

        # Card email queued for the purchaser.
        from notifications.models import OutboundEmail
        self.assertTrue(
            OutboundEmail.objects.filter(
                to_email="buyer@example.com",
                template_key="gift_card_issued").exists())

        # Idempotent — no double issuance.
        finalize_paid_order(order_id=order.id)
        self.assertEqual(order.issued_gift_cards.count(), 2)

        # Issued card is spendable.
        res = self.client.post(
            "/api/v1/giftcards/check",
            data={"code": cards[0].code}, content_type="application/json",
            HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)

        # Skaitmeninėms eilutėms ETA neskaičiuojama — nei per-line, nei
        # order lygmenyje (fiktiška fizinio pristatymo data erzino).
        res = self.client.get(
            f"/api/v1/checkout/orders/{order.id}", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        detail = res.json()
        self.assertIsNone(detail["delivery_window"])
        self.assertTrue(all(
            ln["delivery_window"] is None for ln in detail["items"]))

    def test_digital_mixed_cart_still_requires_shipping(self):
        from checkout.models import CartItem
        cart = self.user.carts.get(shop=self.shop)
        CartItem.objects.create(cart=cart, variant=self.gc_variant, qty=1)

        res = self.client.post(
            "/api/v1/checkout/preview",
            data={"payment_method": "bank_transfer"},
            content_type="application/json", HTTP_HOST="ops.local")
        # Mixed cart → physical flow: address required.
        self.assertEqual(res.status_code, 404)

    def test_recipient_email_routes_card_delivery(self):
        """gift_card_recipient_email → cards issued to the recipient,
        email sent there instead of the purchaser."""
        self._digital_cart()
        res = self._confirm_digital(
            "bank_transfer",
            extra={"gift_card_recipient_email": "Dovana@Example.com"})
        self.assertEqual(res.status_code, 200, res.content[:400])
        order = Order.objects.get(id=res.json()["order_id"])
        self.assertEqual(order.gift_recipient_email, "dovana@example.com")

        from checkout.services import finalize_paid_order
        order.payment_status = Order.PaymentStatus.PAID
        order.save(update_fields=["payment_status"])
        finalize_paid_order(order_id=order.id)

        for c in order.issued_gift_cards.all():
            self.assertEqual(c.recipient_email, "dovana@example.com")
            self.assertEqual(c.purchaser_id, self.user.id)

        from notifications.models import OutboundEmail
        self.assertTrue(
            OutboundEmail.objects.filter(
                to_email="dovana@example.com",
                template_key="gift_card_issued").exists())
        self.assertFalse(
            OutboundEmail.objects.filter(
                to_email="buyer@example.com",
                template_key="gift_card_issued").exists())

    def test_recipient_email_rejected_without_gc_items(self):
        import json
        res = self.client.post(  # physical cart from parent setUp
            "/api/v1/checkout/confirm",
            data=json.dumps({
                "shipping_address_id": self.addr.id,
                "shipping_method": "store_pickup",
                "payment_method": "bank_transfer",
                "gift_card_recipient_email": "x@example.com",
                "consents": [
                    {"kind": "terms", "document_version": "v1"},
                    {"kind": "privacy", "document_version": "v1"},
                ],
            }),
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)

    def test_recipient_email_validated(self):
        self._digital_cart()
        res = self._confirm_digital(
            "bank_transfer",
            extra={"gift_card_recipient_email": "not-an-email"})
        self.assertEqual(res.status_code, 400)
        self.assertFalse(Order.objects.filter(user=self.user).exists())

    def test_cannot_buy_gift_card_with_gift_card(self):
        import json
        from giftcards.models import GiftCard
        GiftCard.objects.create(
            code="PAYCARD", initial_amount="100.00", balance="100.00")
        self._digital_cart()
        res = self.client.post(
            "/api/v1/checkout/confirm",
            data=json.dumps({
                "payment_method": "bank_transfer",
                "gift_card_code": "PAYCARD",
                "consents": [
                    {"kind": "terms", "document_version": "v1"},
                    {"kind": "privacy", "document_version": "v1"},
                ],
            }),
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)
        self.assertFalse(Order.objects.filter(user=self.user).exists())

    def test_admin_form_keeps_digital_shipping_method(self):
        """Order admin form must keep 'digital' as a choice — otherwise the
        select silently posts the FIRST ShippingMethod (dpd_locker) and
        clean() demands a pickup locker / rewrites the method."""
        self._digital_cart()
        res = self._confirm_digital("bank_transfer")
        self.assertEqual(res.status_code, 200, res.content[:400])
        order = Order.objects.get(id=res.json()["order_id"])

        from checkout.admin import OrderAdmin
        form = OrderAdmin.Form(instance=order)
        codes = [c for c, _ in form.fields["shipping_method"].choices]
        self.assertIn("digital", codes)

        form.cleaned_data = {
            "shipping_method": "digital",
            "carrier_code": "dpd",
            "pickup_locker": None,
            "unisend_terminal": None,
            "pickup_point_id": "LOCKER-1",
            "pickup_point_name": "Locker",
            "pickup_point_raw": {"a": 1},
        }
        cleaned = form.clean()
        self.assertEqual(cleaned["carrier_code"], "")
        self.assertIsNone(cleaned["pickup_locker"])
        self.assertEqual(cleaned["pickup_point_id"], "")
        self.assertEqual(cleaned["pickup_point_name"], "")
        self.assertEqual(cleaned["pickup_point_raw"], {})

    def test_admin_mark_paid_finalizes_digital_order(self):
        """Admin save_model PAID transition runs finalize_paid_order:
        PI succeeded for offline providers, gift cards issued, digital
        order marked delivered."""
        self._digital_cart()
        res = self._confirm_digital("bank_transfer")
        self.assertEqual(res.status_code, 200, res.content[:400])
        order = Order.objects.get(id=res.json()["order_id"])
        self.assertEqual(order.status, Order.Status.PENDING)

        from django.contrib import admin as dj_admin
        from django.test import RequestFactory
        from checkout.admin import OrderAdmin
        from checkout.models import PaymentIntent

        staff = User.objects.create(
            email="admin@example.com", is_staff=True, is_superuser=True)
        req = RequestFactory().post("/admin/")
        req.user = staff

        order.payment_status = Order.PaymentStatus.PAID
        OrderAdmin(Order, dj_admin.site).save_model(
            req, order, form=None, change=True)

        order.refresh_from_db()
        self.assertEqual(order.delivery_status, Order.DeliveryStatus.DELIVERED)
        self.assertEqual(order.issued_gift_cards.count(), 2)
        self.assertEqual(
            order.payment_intent.status, PaymentIntent.Status.SUCCEEDED)

    def test_paid_confirmation_email_sent_once(self):
        """finalize_paid_order queues the order_paid confirmation exactly
        once — repeat finalize calls (webhook + admin save) don't resend."""
        self._digital_cart()
        res = self._confirm_digital("bank_transfer")
        order = Order.objects.get(id=res.json()["order_id"])
        order.payment_status = Order.PaymentStatus.PAID
        order.save(update_fields=["payment_status"])

        from checkout.services import finalize_paid_order
        finalize_paid_order(order_id=order.id)
        finalize_paid_order(order_id=order.id)

        from notifications.models import OutboundEmail
        sent = OutboundEmail.objects.filter(
            to_email="buyer@example.com", template_key="order_paid")
        self.assertEqual(sent.count(), 1)

        order.refresh_from_db()
        self.assertIsNotNone(order.paid_confirmation_sent_at)

    def test_gift_card_lines_not_returnable(self):
        """Digital (is_gift_card) lines are non-returnable: order detail
        marks them returnable=False and RMA creation is rejected."""
        self._digital_cart()
        res = self._confirm_digital("bank_transfer")
        order = Order.objects.get(id=res.json()["order_id"])
        order.payment_status = Order.PaymentStatus.PAID
        order.save(update_fields=["payment_status"])
        from checkout.services import finalize_paid_order
        finalize_paid_order(order_id=order.id)

        res = self.client.get(
            f"/api/v1/checkout/orders/{order.id}", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        for ln in res.json()["items"]:
            self.assertFalse(ln["returnable"])
            self.assertEqual(ln["return_days"], 0)

        line_id = res.json()["items"][0]["id"]
        import json
        res = self.client.post(
            f"/api/v1/checkout/orders/{order.id}/returns",
            data=json.dumps({"lines": [
                {"order_line_id": line_id, "qty": 1}]}),
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)


@override_settings(ALLOWED_HOSTS=["*"])
class NewsletterTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            email="nl@example.com", password="x")

    def test_subscription_is_per_shop(self):
        from api.models import Shop
        from notifications.models import NewsletterSubscriber
        Shop.objects.create(code="nl_main", name="Main", primary_domain="ops.local")
        other = Shop.objects.create(code="nl_other", name="Other", primary_domain="other.local")
        for host in ("ops.local", "other.local"):
            self.client.post("/api/v1/newsletter/subscribe", data={"email": "two@example.com"},
                             content_type="application/json", HTTP_HOST=host)
        self.assertEqual(NewsletterSubscriber.objects.filter(email="two@example.com").count(), 2)

        self.client.post("/api/v1/newsletter/unsubscribe", data={"email": "two@example.com"},
                         content_type="application/json", HTTP_HOST="ops.local")
        self.client.post("/api/v1/newsletter/unsubscribe", data={"email": "two@example.com"},
                         content_type="application/json", HTTP_HOST="other.local")
        self.assertFalse(NewsletterSubscriber.objects.filter(email="two@example.com", is_active=True).exists())
        self.assertFalse(NewsletterSubscriber.objects.get(email="two@example.com", shop=other).is_active)

    def test_subscribe_status_toggle(self):
        res = self.client.post(
            "/api/v1/newsletter/subscribe",
            data={"email": "NL@example.com", "source": "footer"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["subscribed"])

        self.client.cookies["access_token"] = issue_access_token(
            user_id=self.user.id)
        res = self.client.get("/api/v1/newsletter/status",
                              HTTP_HOST="ops.local")
        self.assertTrue(res.json()["subscribed"])

        res = self.client.put(
            "/api/v1/newsletter/preference",
            data={"subscribed": False}, content_type="application/json",
            HTTP_HOST="ops.local")
        self.assertFalse(res.json()["subscribed"])

        from notifications.models import NewsletterSubscriber
        sub = NewsletterSubscriber.objects.get(email="nl@example.com")
        self.assertFalse(sub.is_active)
        self.assertIsNotNone(sub.unsubscribed_at)

        # Re-subscribe reactivates + links the user.
        res = self.client.post(
            "/api/v1/newsletter/subscribe",
            data={"email": "nl@example.com"}, content_type="application/json",
            HTTP_HOST="ops.local")
        self.assertTrue(res.json()["subscribed"])
        sub.refresh_from_db()
        self.assertTrue(sub.is_active)
        self.assertEqual(sub.user_id, self.user.id)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class CmsHubTests(TestCase):
    """Help-center categories, category page listings, store locations."""

    def setUp(self):
        from cms.models import (
            CmsCategory, CmsCategoryTranslation, StoreLocation)
        self.shop = Shop.objects.create(
            code="hub", name="Hub", primary_domain="ops.local",
            default_language_code="lt", is_active=True)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)
        self.cat = CmsCategory.objects.create(
            slug="pristatymas", shop=self.shop, icon="truck")
        CmsCategoryTranslation.objects.create(
            category=self.cat, language_code="lt",
            name="Pristatymas", description="Apie pristatymą")
        page = CmsPage.objects.create(
            slug="dpd-kaip", shop=self.shop, category=self.cat)
        CmsPageTranslation.objects.create(
            cms_page=page, language_code="lt", title="Kaip siunčiama DPD")
        StoreLocation.objects.create(
            shop=self.shop, name="Žvyno parduotuvė", line1="Gatvė 1",
            city="Kaunas", opening_hours={"mon": "9-18"},
            is_pickup_point=True)

    def test_categories_and_pages(self):
        res = self.client.get("/api/v1/cms/categories",
                              HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        cats = res.json()
        self.assertEqual(len(cats), 1)
        self.assertEqual(cats[0]["name"], "Pristatymas")
        self.assertEqual(cats[0]["page_count"], 1)
        self.assertEqual(cats[0]["icon"], "truck")

        res = self.client.get("/api/v1/cms/categories/pristatymas/pages",
                              HTTP_HOST="ops.local")
        pages = res.json()
        self.assertEqual(pages[0]["slug"], "dpd-kaip")
        self.assertEqual(pages[0]["title"], "Kaip siunčiama DPD")

        res = self.client.get("/api/v1/cms/categories/ne/pages",
                              HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 404)

    def test_stores(self):
        res = self.client.get("/api/v1/cms/stores", HTTP_HOST="ops.local")
        stores = res.json()
        self.assertEqual(len(stores), 1)
        self.assertEqual(stores[0]["name"], "Žvyno parduotuvė")
        self.assertTrue(stores[0]["is_pickup_point"])
        self.assertEqual(stores[0]["opening_hours"], {"mon": "9-18"})


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class NavigationTests(TestCase):
    """BE-driven header nav: /cms/navigation resolved tree + promo."""

    def setUp(self):
        Shop.objects.create(
            code="hub", name="Hub", primary_domain="ops.local",
            default_language_code="lt", is_active=True)

    def test_seeded_header_menu_resolves(self):
        # 0010 seed migration: header + promo menus exist globally.
        res = self.client.get("/api/v1/cms/navigation",
                              HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        out = res.json()

        self.assertIn("Nemokamas pristatymas", out["promo"]["label"])
        labels = {i["label"]: i for i in out["items"]}
        self.assertIn("Nuolaidos", labels)
        self.assertEqual(
            labels["Nuolaidos"]["url"], "/katalogas?sort=discounted")
        self.assertTrue(labels["Nuolaidos"]["highlight"])
        self.assertEqual(labels["Nuolaidos"]["badge"], "Akcija")
        self.assertEqual(labels["Nuolaidos"]["icon"], "percent")
        # 0013 trim: generic catalog entries + Puslapiai removed —
        # categories live in the catalog menu, pages in the footer.
        self.assertNotIn("Visos kategorijos", labels)
        self.assertNotIn("Visos prekės", labels)
        self.assertNotIn("Puslapiai", labels)
        self.assertIn("Pagalba", labels)

    def test_seeded_info_pages_resolve_with_global_fallback(self):
        # 0011 seed: info pages reachable via global fallback; the
        # header dropdown was dropped in 0013 (footer links remain).
        res = self.client.get("/api/v1/cms/navigation",
                              HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        footer_urls = [
            c["url"] for f in res.json()["footers"]
            for c in f["children"]]
        self.assertIn("/info/pristatymas", footer_urls)
        self.assertIn("/info/duk", footer_urls)

        page = self.client.get("/api/v1/cms/pages/pristatymas",
                               HTTP_HOST="ops.local")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.json()["title"], "Pristatymas")
        self.assertTrue(page.json()["content_blocks"])

    def test_footer_menus_and_bottom_links(self):
        res = self.client.get("/api/v1/cms/navigation",
                              HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        out = res.json()
        cols = {c["label"]: c for c in out["footers"]}
        self.assertIn("Pagalba", cols)
        self.assertIn("Katalogas", cols)
        # Stulpelio vaikai turi išrezuol'intus URL'us.
        help_urls = [c["url"] for c in cols["Pagalba"]["children"]]
        self.assertIn("/pagalba", help_urls)
        self.assertIn("/info/duk", help_urls)
        bottom = {b["label"]: b["url"] for b in out["bottom_links"]}
        self.assertEqual(bottom.get("Taisyklės"), "/info/taisykles")
        self.assertEqual(bottom.get("Privatumas"), "/info/privatumas")

    def test_nested_children_and_category_item(self):
        from catalog.models import Category
        from cms.models import Menu, MenuItem, MenuItemTranslation

        menu = Menu.objects.get(code="header", shop=None)
        cat = Category.objects.create(
            name="Žvejybos prekės", slug="zvejybos", is_active=True)
        parent = MenuItem.objects.create(
            menu=menu, kind="category", category=cat, icon="layers")
        child = MenuItem.objects.create(
            menu=menu, parent=parent, kind="link",
            link_url="/info/pristatymas")
        MenuItemTranslation.objects.create(
            item=child, language_code="lt", title="Pristatymas")

        res = self.client.get("/api/v1/cms/navigation",
                              HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        items = {i["id"]: i for i in res.json()["items"]}
        p = items[parent.id]
        self.assertEqual(p["kind"], "category")
        self.assertEqual(p["url"], "/k/zvejybos")
        self.assertEqual(p["label"], "Žvejybos prekės")
        self.assertEqual(len(p["children"]), 1)
        self.assertEqual(p["children"][0]["label"], "Pristatymas")
        self.assertEqual(p["children"][0]["url"], "/info/pristatymas")

    def test_cache_invalidates_on_item_save(self):
        from cms.models import Menu, MenuItem, MenuItemTranslation
        res = self.client.get("/api/v1/cms/navigation",
                              HTTP_HOST="ops.local")
        self.assertFalse(any(
            i["label"] == "TESTNAV" for i in res.json()["items"]))

        menu = Menu.objects.get(code="header", shop=None)
        it = MenuItem.objects.create(
            menu=menu, kind="link", link_url="/testnav")
        MenuItemTranslation.objects.create(
            item=it, language_code="lt", title="TESTNAV")

        res = self.client.get("/api/v1/cms/navigation",
                              HTTP_HOST="ops.local")
        self.assertTrue(any(
            i["label"] == "TESTNAV" for i in res.json()["items"]))

    def test_categories_follow_tree_order_not_alphabet(self):
        """Admin drag (MPTT tree_id/lft) controls the mega-menu order —
        not alphabetical. Swap tree order manually and assert the
        endpoint honours it."""
        from catalog.models import Category, Product, TaxClass
        tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        a = Category.objects.create(name="AAA", slug="aaa-t", is_active=True)
        m = Category.objects.create(name="MMM", slug="mmm-t", is_active=True)
        z = Category.objects.create(name="ZZZ", slug="zzz-t", is_active=True)
        # Kategorijos be produktų išfiltruojamos — pririšk po vieną.
        for i, c in enumerate([a, m, z]):
            Product.objects.create(
                sku=f"TP-{i}", name="T", slug=f"t-{i}", category=c,
                tax_class=tax, is_active=True)
        # Iškeičiam medžio tvarką: ZZZ pirmiausia (ne abėcėlinė).
        Category.objects.filter(pk=z.pk).update(tree_id=1)
        Category.objects.filter(pk=a.pk).update(tree_id=3)

        res = self.client.get("/api/v1/catalog/categories",
                              HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        names = [c["name"] for c in res.json()
                 if c["name"] in {"AAA", "ZZZ", "MMM"}]
        self.assertEqual(names, ["ZZZ", "MMM", "AAA"])

@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class PromoRuleScopeTests(TestCase):
    """Catalog-level promo rules: MPTT subtree category match + shop scoping."""

    def setUp(self):
        self.shop = Shop.objects.create(
            code="s", name="S", primary_domain="ops.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)
        self.shop2 = Shop.objects.create(
            code="s2", name="S2", primary_domain="other.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True)

        self.tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        import datetime
        from catalog.models import TaxRate
        TaxRate.objects.get_or_create(
            tax_class=self.tax, country_code="LT",
            defaults={"rate": "0.21",
                      "valid_from": datetime.date(2020, 1, 1),
                      "is_active": True})

        self.parent = Category.objects.create(
            name="Tėvinė", slug="parent-p", is_active=True)
        self.child = Category.objects.create(
            name="Vaikinė", slug="child-p", parent=self.parent,
            is_active=True)
        self.brand = Brand.objects.create(
            name="B", slug="b-promo", is_active=True)
        self.product = Product.objects.create(
            sku="P-PR", name="Promo prekė", slug="promo-preke",
            tax_class=self.tax, brand=self.brand, category=self.child,
            is_active=True)
        self.variant = Variant.objects.create(
            product=self.product, sku="SKU-PR", name="Vnt",
            price_eur="10.00", is_active=True)
        wh = Warehouse.objects.create(
            code="promo_wh", name="WH", kind="local", country_code="LT",
            is_active=True)
        InventoryItem.objects.create(
            variant=self.variant, warehouse=wh,
            qty_on_hand=5, qty_reserved=0)

    def _make_rule(self, *, shop=None, percent="10"):
        from promotions.models import (
            PromoRule, PromoRuleCondition, PromoRuleConditionGroup)
        rule = PromoRule.objects.create(
            name="Akcija", is_active=True, priority=5,
            percent_off=percent, shop=shop)
        group = PromoRuleConditionGroup.objects.create(
            promo_rule=rule, name="G", sort_order=0)
        PromoRuleCondition.objects.create(
            group=group, kind="category", category=self.parent)
        return rule

    def test_parent_category_condition_covers_child_products(self):
        """User bug: taisyklė ant tėvinės kategorijos — prekės vaikinėse
        be nuolaidų. Dabar MPTT subtree match."""
        from promotions.services import find_best_promo_rule
        self._make_rule()
        rule = find_best_promo_rule(
            channel="normal", category_id=self.child.id,
            brand_id=self.brand.id, product_id=self.product.id,
            variant_id=self.variant.id, customer_group_id=None,
            shop_id=self.shop.id)
        self.assertIsNotNone(rule)
        self.assertEqual(rule.name, "Akcija")

    def test_shop_scoped_rule_only_applies_to_own_shop(self):
        from promotions.services import find_best_promo_rule
        self._make_rule(shop=self.shop2)
        # Kito shop'o taisyklė nematoma:
        self.assertIsNone(find_best_promo_rule(
            channel="normal", category_id=self.child.id,
            brand_id=self.brand.id, product_id=self.product.id,
            variant_id=self.variant.id, customer_group_id=None,
            shop_id=self.shop.id))
        # Savo shop'e — veikia:
        self.assertIsNotNone(find_best_promo_rule(
            channel="normal", category_id=self.child.id,
            brand_id=self.brand.id, product_id=self.product.id,
            variant_id=self.variant.id, customer_group_id=None,
            shop_id=self.shop2.id))

    def test_global_rule_applies_to_all_shops(self):
        from promotions.services import find_best_promo_rule
        self._make_rule(shop=None)
        for sid in (self.shop.id, self.shop2.id):
            self.assertIsNotNone(find_best_promo_rule(
                channel="normal", category_id=self.child.id,
                brand_id=self.brand.id, product_id=self.product.id,
                variant_id=self.variant.id, customer_group_id=None,
                shop_id=sid))

    def test_legacy_scope_category_covers_subtree(self):
        """Taisyklė be condition groups (legacy scope=category) — irgi
        subtree match, ir neturi mesti NameError."""
        from promotions.models import PromoRule
        from promotions.services import find_best_promo_rule
        PromoRule.objects.create(
            name="Legacy", is_active=True, priority=5,
            percent_off="10", scope=PromoRule.Scope.CATEGORY,
            category=self.parent)
        rule = find_best_promo_rule(
            channel="normal", category_id=self.child.id,
            brand_id=self.brand.id, product_id=self.product.id,
            variant_id=self.variant.id, customer_group_id=None,
            shop_id=self.shop.id)
        self.assertIsNotNone(rule)
        self.assertEqual(rule.name, "Legacy")

    def test_condition_groups_override_default_scope_all(self):
        """Bug: rule su condition groups + default scope=ALL match'ino
        visas prekes (legacy OR). Grupės turi vyrauti."""
        from promotions.services import find_best_promo_rule
        self._make_rule()
        other_cat = Category.objects.create(
            name="Kita", slug="kita-p", is_active=True)
        other_brand = Brand.objects.create(
            name="KitaB", slug="kitab-p", is_active=True)
        other_product = Product.objects.create(
            sku="P-OTH", name="Kita prekė", slug="kita-preke",
            tax_class=self.tax, brand=other_brand, category=other_cat,
            is_active=True)
        other_variant = Variant.objects.create(
            product=other_product, sku="SKU-OTH", name="Vnt",
            price_eur="10.00", is_active=True)
        self.assertIsNone(find_best_promo_rule(
            channel="normal", category_id=other_cat.id,
            brand_id=other_brand.id, product_id=other_product.id,
            variant_id=other_variant.id, customer_group_id=None,
            shop_id=self.shop.id))

    def test_catalog_listing_shows_promo_discount(self):
        """End-to-end per API: katalogo sąraše prekė turi compare_at kainą."""
        self._make_rule()
        res = self.client.get("/api/v1/catalog/products",
                              HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        item = next(
            i for i in res.json()["items"] if i["slug"] == "promo-preke")
        self.assertIsNotNone(item.get("compare_at_price"),
                             msg=str(item)[:400])
        self.assertLess(
            Decimal(item["price"]["net"]),
            Decimal(item["compare_at_price"]["net"]))

    def test_suggest_shows_promo_discount(self):
        """Paieškos pasiūlymuose: akcijos kaina, compare_at ir nuolaidos %."""
        from unittest.mock import patch

        self._make_rule()
        with patch("search.services.search_suggest", return_value=None):
            res = self.client.get("/api/v1/catalog/suggest",
                                  {"q": "Promo"}, HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        item = next(i for i in res.json() if i["slug"] == "promo-preke")
        self.assertIsNotNone(item["compare_at_price"], msg=str(item)[:400])
        self.assertGreater(item["discount_percent"], 0)
        self.assertLess(
            Decimal(item["price"]["net"]),
            Decimal(item["compare_at_price"]["net"]))


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class ReverseChargeCheckoutTests(TestCase):
    """PVM: pagal šalį visada, išskyrus B2B su PVM kodu ne LT → 0."""

    def setUp(self):
        from accounts.models import UserAddress
        from checkout.models import Cart, CartItem

        self.shop = Shop.objects.create(
            code="s", name="S", primary_domain="ops.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)

        self.user = User.objects.create_user(
            email="b2b@example.com", password="x")
        self.client.cookies["access_token"] = issue_access_token(
            user_id=self.user.id)

        self.addr_lt = UserAddress.objects.create(
            user=self.user, full_name="UAB Lietuva",
            line1="Gatvė 1", city="Vilnius", postal_code="01100",
            country_code="LT", company_vat_no="LT123456789")
        self.addr_de = UserAddress.objects.create(
            user=self.user, full_name="GmbH",
            line1="Str 1", city="Berlin", postal_code="10115",
            country_code="DE", company_vat_no="DE123456789")
        self.addr_de_b2c = UserAddress.objects.create(
            user=self.user, full_name="Privatus",
            line1="Str 2", city="Berlin", postal_code="10115",
            country_code="DE", company_vat_no="")

        self.tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        import datetime
        from catalog.models import TaxRate
        TaxRate.objects.create(
            tax_class=self.tax, country_code="LT", rate="0.21",
            valid_from=datetime.date(2020, 1, 1), is_active=True)
        TaxRate.objects.create(
            tax_class=self.tax, country_code="DE", rate="0.19",
            valid_from=datetime.date(2020, 1, 1), is_active=True)

        cat = Category.objects.create(
            name="C", slug="c-rc", is_active=True)
        product = Product.objects.create(
            sku="P-RC", name="Prekė", slug="preke-rc",
            tax_class=self.tax, category=cat, is_active=True)
        variant = Variant.objects.create(
            product=product, sku="SKU-RC", name="Vnt",
            price_eur="10.00", is_active=True)
        wh = Warehouse.objects.create(
            code="rc_wh", name="WH", kind="local", country_code="LT",
            is_active=True)
        InventoryItem.objects.create(
            variant=variant, warehouse=wh,
            qty_on_hand=10, qty_reserved=0)
        cart = Cart.objects.create(user=self.user, shop=self.shop)
        CartItem.objects.create(cart=cart, variant=variant, qty=1)

        from shipping.models import ShippingMethod, ShippingRate
        method, _ = ShippingMethod.objects.get_or_create(
            code="store_pickup", defaults={"name": "Store pickup"})
        for cc in ("LT", "DE"):
            ShippingRate.objects.get_or_create(
                method=method, country_code=cc,
                defaults={"net_eur": "2.00"})

    def _preview(self, addr):
        import json
        return self.client.post(
            "/api/v1/checkout/preview",
            data=json.dumps({
                "shipping_address_id": addr.id,
                "shipping_method": "store_pickup",
                "payment_method": "bank_transfer",
            }),
            content_type="application/json",
            HTTP_HOST="ops.local")

    def _confirm(self, addr):
        import json
        return self.client.post(
            "/api/v1/checkout/confirm",
            data=json.dumps({
                "shipping_address_id": addr.id,
                "shipping_method": "store_pickup",
                "payment_method": "bank_transfer",
                "consents": [
                    {"kind": "terms", "document_version": "v1"},
                    {"kind": "privacy", "document_version": "v1"},
                ],
            }),
            content_type="application/json",
            HTTP_HOST="ops.local")

    def test_b2b_lt_gets_normal_vat(self):
        res = self._preview(self.addr_lt)
        self.assertEqual(res.status_code, 200, res.content[:400])
        item = res.json()["items"][0]
        self.assertEqual(Decimal(str(item["line_total"]["vat"])),
                         Decimal("2.10"))

    def test_b2b_foreign_is_reverse_charge(self):
        """DE + PVM kodas → PVM=0 visur: eilutės, siuntimas, suma."""
        res = self._preview(self.addr_de)
        self.assertEqual(res.status_code, 200, res.content[:400])
        out = res.json()
        self.assertEqual(Decimal(str(out["items_total"]["vat"])), Decimal("0"))
        self.assertEqual(Decimal(str(out["shipping_total"]["vat"])), Decimal("0"))
        self.assertEqual(Decimal(str(out["order_total"]["vat"])), Decimal("0"))

        # Preview jau įrašė begin_checkout event'ą (idempotency key) —
        # confirm viduje kartoja preview, todėl išvalome prieš confirm.
        from analytics.models import AnalyticsEvent
        AnalyticsEvent.objects.all().delete()

        res = self._confirm(self.addr_de)
        self.assertEqual(res.status_code, 200, res.content[:400])
        order = Order.objects.get(id=res.json()["order_id"])
        self.assertTrue(order.reverse_charge)
        self.assertEqual(order.customer_vat_no, "DE123456789")
        self.assertEqual(order.total_vat, Decimal("0"))
        line = order.lines.first()
        self.assertEqual(line.vat_rate, Decimal("0"))

        # recalculate_totals lieka deterministinis (PVM neatsiranda iš naujo):
        order.recalculate_totals()
        self.assertEqual(order.shipping_vat, Decimal("0"))
        self.assertEqual(order.total_vat, Decimal("0"))

    def test_b2c_foreign_gets_country_vat(self):
        """DE be PVM kodo → DE 19% tarifas."""
        res = self._preview(self.addr_de_b2c)
        self.assertEqual(res.status_code, 200, res.content[:400])
        item = res.json()["items"][0]
        self.assertEqual(Decimal(str(item["line_total"]["vat"])),
                         Decimal("1.90"))


class FacetsEngineFallbackTests(TestCase):
    """Typesense facet counts kelias: tušti counts + ne tuščias ORM -> fallback."""

    def setUp(self):
        from catalog.models import Feature, FeatureValue, ProductFeatureValue
        self.product = Product.objects.create(
            sku="F-1", name="F", slug="f-1", is_active=True,
        )
        Variant.objects.create(
            product=self.product, sku="F-1-A", price_eur="9.99",
            is_active=True,
        )
        self.feature = Feature.objects.create(
            code="weight", name="Weight", is_active=True, is_filterable=True,
        )
        self.fv = FeatureValue.objects.create(feature=self.feature, value="85-g")
        ProductFeatureValue.objects.create(
            product=self.product, feature=self.feature, feature_value=self.fv,
        )

    def _facets(self):
        return self.client.get("/api/v1/catalog/products/facets")

    def test_empty_engine_counts_fall_back_to_orm(self):
        """Indeksas atsilikęs/tuščias, bet ORM turi prekių -> ORM facetai."""
        from unittest.mock import patch
        from django.core.cache import cache
        cache.clear()
        empty = {
            "brand_id": {}, "category_ids": {},
            "group_id": {}, "feature_facets": {},
        }
        with patch(
            "search.services.search_facet_counts", return_value=empty
        ):
            res = self._facets()
        self.assertEqual(res.status_code, 200, res.content[:400])
        codes = {f["code"] for f in res.json()["features"]}
        self.assertIn("weight", codes)

    def test_engine_counts_drive_features(self):
        from unittest.mock import patch
        from django.core.cache import cache
        cache.clear()
        counts = {
            "brand_id": {},
            "category_ids": {},
            "group_id": {},
            "feature_facets": {"weight:85-g": 1, "ghost:zz": 2},
        }
        with patch(
            "search.services.search_facet_counts", return_value=counts
        ):
            res = self._facets()
        self.assertEqual(res.status_code, 200, res.content[:400])
        features = res.json()["features"]
        codes = {f["code"] for f in features}
        self.assertEqual(codes, {"weight"})
        vals = {v["value"] for f in features for v in f["values"]}
        self.assertEqual(vals, {"85-g"})

    def test_none_engine_counts_orm_path(self):
        """Search nepasiekiamas -> ORM facetai kaip anksčiau."""
        from unittest.mock import patch
        from django.core.cache import cache
        cache.clear()
        with patch(
            "search.services.search_facet_counts", return_value=None
        ):
            res = self._facets()
        self.assertEqual(res.status_code, 200, res.content[:400])
        codes = {f["code"] for f in res.json()["features"]}
        self.assertIn("weight", codes)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class ShopConfigEndpointTests(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.client = Client()
        self.shop = Shop.objects.create(
            code="a",
            name="Shop A",
            primary_domain="a.local",
            default_language_code="lt",
            default_country_code="LT",
            currency="EUR",
            is_active=True,
        )

    def test_config_without_shopconfig_row(self):
        res = self.client.get("/api/v1/shop/config", HTTP_HOST="a.local")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["code"], "a")
        self.assertEqual(body["name"], "Shop A")
        self.assertIsNone(body["logo_url"])
        self.assertIsNone(body["favicon_url"])

    def test_config_reflects_saved_changes(self):
        from api.models import ShopConfig

        self.client.get("/api/v1/shop/config", HTTP_HOST="a.local")
        ShopConfig.objects.create(shop=self.shop, site_name="Site A", default_title="Title A")
        body = self.client.get("/api/v1/shop/config", HTTP_HOST="a.local").json()
        self.assertEqual(body["site_name"], "Site A")
        self.assertEqual(body["default_title"], "Title A")

    def test_clean_strips_scheme_and_path_from_domain(self):
        s = Shop(code="u", name="U", primary_domain=" HTTPS://Pl.Example.com/foo ", default_language_code="pl", default_country_code="PL", currency="PLN")
        s.clean()
        self.assertEqual(s.primary_domain, "pl.example.com")

    def test_locales_single_shop_empty(self):
        body = self.client.get("/api/v1/shop/config", HTTP_HOST="a.local").json()
        self.assertEqual(body["locales"], [])

    def test_locales_lists_language_domains(self):
        self.client.get("/api/v1/shop/config", HTTP_HOST="a.local")
        Shop.objects.create(code="pl", name="PL", primary_domain="pl.local", default_language_code="pl", is_active=True)
        Shop.objects.create(code="pl2", name="PL2", primary_domain="pl2.local", default_language_code="pl", is_active=True)
        Shop.objects.create(code="en", name="EN", primary_domain="en.local", default_language_code="en", is_active=False)
        body = self.client.get("/api/v1/shop/config", HTTP_HOST="a.local").json()
        self.assertEqual(
            body["locales"],
            [
                {"language_code": "lt", "url": "https://a.local/", "current": True},
                {"language_code": "pl", "url": "https://pl.local/", "current": False},
            ],
        )


class RequestLanguageShopDefaultTests(TestCase):
    def test_no_accept_language_uses_shop_default(self):
        from types import SimpleNamespace

        from django.test import RequestFactory, override_settings

        shop = SimpleNamespace(default_language_code="pl", languages=None)
        req = RequestFactory().get("/x")
        req.META.pop("HTTP_ACCEPT_LANGUAGE", None)
        req.shop = shop
        with override_settings(LANGUAGE_CODE="lt", LANGUAGES=[("lt", "LT"), ("pl", "PL")], SUPPORTED_LANGUAGE_CODES=["lt", "pl"]):
            self.assertEqual(get_request_language_code(req), "pl")


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OpsFulfillmentPartTests(TestCase):
    """Order split into fulfillment parts per source warehouse, part actions,
    order-level projections and work queues."""

    setUp = OpsInventoryReservationTests.setUp
    _auth = OpsInventoryReservationTests._auth

    def _create_order(self, lines):
        return self.client.post(
            "/api/v1/ops/orders",
            data={
                "user_id": self.customer.id,
                "shipping_method": "dpd_locker",
                "status": "paid",
                "lines": [{"variant_id": v, "qty": q} for v, q in lines],
            },
            content_type="application/json", HTTP_HOST="ops.local")

    def _action(self, oid, part_id, action, **data):
        return self.client.post(
            f"/api/v1/ops/orders/{oid}/fulfillment-parts/{part_id}/actions/{action}",
            data=data, content_type="application/json", HTTP_HOST="ops.local")

    def _detail(self, oid):
        return self.client.get(f"/api/v1/ops/orders/{oid}", HTTP_HOST="ops.local").json()

    def _parts_by_route(self, detail):
        return {p["route"]: p for p in detail["fulfillment_parts"]}

    def _queues(self):
        return self.client.get("/api/v1/ops/orders/queues", HTTP_HOST="ops.local").json()

    def test_mixed_order_waits_until_remote_part_received(self):
        self._auth()
        res = self._create_order([(self.variant.id, 1), (self.variant_remote.id, 3)])
        self.assertEqual(res.status_code, 200, res.content[:300])
        oid = res.json()["id"]

        detail = self._detail(oid)
        self.assertEqual(detail["fulfillment_status"], "to_order")
        self.assertEqual(detail["delivery_status"], "awaiting_stock")
        parts = self._parts_by_route(detail)
        self.assertEqual(parts["own_stock"]["status"], "in_warehouse")
        remote = parts["via_local"]
        self.assertEqual(remote["status"], "to_order")
        self.assertEqual(remote["warehouse_code"], "suppx")
        self.assertEqual(remote["next_actions"][0], "add_to_cart")
        self.assertEqual(self._queues()["to_order"], 1)

        res = self._action(oid, remote["id"], "mark-ordered",
                           supplier_reference="PO-1", expected_date="2030-01-10")
        self.assertEqual(res.status_code, 200, res.content[:300])
        detail = res.json()
        remote = self._parts_by_route(detail)["via_local"]
        self.assertEqual(remote["status"], "ordered")
        self.assertEqual(remote["supplier_reference"], "PO-1")
        self.assertEqual(detail["fulfillment_status"], "awaiting_supplier")
        self.assertEqual(detail["supplier_reservation_status"], "reserved")
        self.assertEqual(self._queues()["awaiting_supplier"], 1)

        line_id = remote["lines"][0]["order_line_id"]
        res = self._action(oid, remote["id"], "receive",
                           lines=[{"order_line_id": line_id, "qty": 2}])
        self.assertEqual(res.status_code, 200, res.content[:300])
        remote = self._parts_by_route(res.json())["via_local"]
        self.assertEqual(remote["status"], "partially_received")
        self.assertEqual(remote["lines"][0]["qty_received"], 2)
        self.assertEqual(res.json()["delivery_status"], "awaiting_stock")

        # Over-receiving is rejected — surplus goes to stock in the PO flow.
        res = self._action(oid, remote["id"], "receive",
                           lines=[{"order_line_id": line_id, "qty": 5}])
        self.assertEqual(res.status_code, 409)

        res = self._action(oid, remote["id"], "receive")
        self.assertEqual(res.status_code, 200, res.content[:300])
        detail = res.json()
        self.assertEqual(self._parts_by_route(detail)["via_local"]["status"], "in_warehouse")
        self.assertEqual(detail["fulfillment_status"], "ready")
        self.assertEqual(detail["delivery_status"], "pending")
        q = self._queues()
        self.assertEqual(q["ready_to_pack"], 1)
        self.assertEqual(q["awaiting_supplier"], 0)

        names = list(OrderEvent.objects.filter(order_id=oid, kind="fulfillment")
                     .values_list("name", flat=True))
        for name in ("part_created", "part_ordered", "part_received"):
            self.assertIn(name, names)

    def test_local_only_order_is_ready(self):
        self._auth()
        oid = self._create_order([(self.variant.id, 2)]).json()["id"]
        detail = self._detail(oid)
        self.assertEqual(detail["fulfillment_status"], "ready")
        self.assertEqual(detail["supplier_reservation_status"], "not_needed")
        self.assertEqual(detail["fulfillment_parts"][0]["next_actions"], ["set_route"])
        res = self.client.get("/api/v1/ops/orders", {"queue": "ready_to_pack"},
                              HTTP_HOST="ops.local")
        self.assertIn(oid, [r["id"] for r in res.json()["results"]])

    def test_invalid_transition_returns_409(self):
        self._auth()
        oid = self._create_order([(self.variant.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        self.assertEqual(self._action(oid, part["id"], "mark-ordered").status_code, 409)
        self.assertEqual(self._action(oid, part["id"], "receive").status_code, 409)
        self.assertEqual(self._action(oid, part["id"], "nope").status_code, 400)

    def test_problem_and_resolve(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        res = self._action(oid, part["id"], "report-problem", note="x" * 300)
        self.assertEqual(res.status_code, 400)
        self.assertIn("Problemos priežastis per ilgas", res.json()["detail"])
        res = self._action(oid, part["id"], "report-problem", reason="Out of stock at supplier")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["fulfillment_status"], "problem")
        self.assertEqual(res.json()["supplier_reservation_status"], "failed")
        self.assertEqual(self._queues()["problem"], 1)
        res = self._action(oid, part["id"], "resolve-problem")
        self.assertEqual(res.json()["fulfillment_parts"][0]["status"], "to_order")
        self.assertEqual(res.json()["fulfillment_status"], "to_order")

    def test_overdue_part_is_in_problem_queue(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        res = self._action(oid, part["id"], "mark-ordered", expected_date="2020-01-01")
        self.assertTrue(res.json()["fulfillment_parts"][0]["is_overdue"])
        self.assertEqual(self._queues()["problem"], 1)

    def test_route_override_supplier_direct(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        res = self._action(oid, part["id"], "set-route", route="supplier_own_carrier")
        self.assertEqual(res.status_code, 200, res.content[:300])
        part = res.json()["fulfillment_parts"][0]
        self.assertTrue(part["route_overridden"])
        self.assertEqual(part["next_actions"][0], "add_to_cart")
        self.assertEqual(self._action(oid, part["id"], "receive").status_code, 409)
        res = self._action(oid, part["id"], "mark-shipped")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["fulfillment_parts"][0]["status"], "shipped")
        self.assertEqual(res.json()["fulfillment_status"], "ready")

    def _partial(self, oid, lines):
        return self.client.post(
            f"/api/v1/ops/orders/{oid}/shipments/partial",
            data={"lines": [{"order_line_id": lid, "qty": q} for lid, q in lines]},
            content_type="application/json", HTTP_HOST="ops.local")

    def _line_ids(self, detail):
        return {p["route"]: p["lines"][0]["order_line_id"] for p in detail["fulfillment_parts"]}

    def test_supplier_own_carrier_order_goes_to_shipped(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 2)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        self._action(oid, part["id"], "set-route", route="supplier_own_carrier")
        res = self._action(oid, part["id"], "mark-shipped",
                           tracking_number=" TRK-1 ", carrier_code="gls")
        self.assertEqual(res.status_code, 200, res.content[:300])
        detail = res.json()
        self.assertEqual(detail["delivery_status"], "picked_up")
        self.assertEqual(detail["tracking_number"], "TRK-1")
        self.assertEqual(len(detail["shipments"]), 1)
        sh = detail["shipments"][0]
        self.assertEqual(sh["fulfillment_part_id"], part["id"])
        self.assertEqual(sh["carrier_code"], "gls")
        self.assertEqual([ln["qty"] for ln in sh["lines"]], [2])
        p = detail["fulfillment_parts"][0]
        self.assertEqual(p["shipment_tracking_number"], "TRK-1")
        self.assertEqual(p["lines"][0]["qty_shipped"], 2)
        q = self._queues()
        self.assertEqual(q["shipped"], 1)
        self.assertEqual(q["ready_to_pack"], 0)

    def test_order_mark_shipped_after_supplier_shipped_everything(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        self._action(oid, part["id"], "set-route", route="supplier_own_carrier")
        self._action(oid, part["id"], "mark-shipped", tracking_number="TRK-1")
        res = self.client.post(f"/api/v1/ops/shipments/{oid}/mark-shipped", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 409, res.content[:300])
        detail = self._detail(oid)
        self.assertEqual(len(detail["shipments"]), 1)
        self.assertEqual(detail["tracking_number"], "TRK-1")

    def test_order_mark_shipped_skips_units_not_received(self):
        from checkout.models import Shipment

        self._auth()
        oid = self._create_order([(self.variant.id, 2), (self.variant_remote.id, 2)]).json()["id"]
        local = self._line_ids(self._detail(oid))["own_stock"]
        sid = self._partial(oid, [(local, 1)]).json()["id"]
        self.client.patch(f"/api/v1/ops/shipments/{sid}", data={"status": "picked_up"},
                          content_type="application/json", HTTP_HOST="ops.local")
        res = self.client.post(f"/api/v1/ops/shipments/{oid}/mark-shipped", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        detail = self._detail(oid)
        last = max(detail["shipments"], key=lambda s: s["id"])
        self.assertEqual([(ln["order_line_id"], ln["qty"]) for ln in last["lines"]], [(local, 1)])
        self.assertEqual(detail["delivery_status"], "awaiting_stock")
        self.assertEqual(self._queues()["shipped"], 0)
        Shipment.objects.filter(id=last["id"]).update(status="delivered")
        res = self.client.post(f"/api/v1/ops/shipments/{oid}/mark-shipped", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 409, res.content[:300])
        self.assertEqual(Shipment.objects.get(id=last["id"]).status, "delivered")

    def test_supplier_label_config_error_is_readable(self):
        from unittest import mock

        from dpd.labels import DpdLabelConfigError

        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        self._action(oid, part["id"], "set-route", route="supplier_our_label")
        with mock.patch("dpd.labels.generate_a6_label_pdf_for_order",
                        side_effect=DpdLabelConfigError("Trūksta konfigūracijos: DPD_SENDER_NAME")):
            res = self._action(oid, part["id"], "supplier-label")
        self.assertEqual(res.status_code, 400, res.content[:300])
        self.assertIn("DPD_SENDER_NAME", res.json()["detail"])

    def test_mixed_order_supplier_direct_then_our_parcel(self):
        self._auth()
        oid = self._create_order([(self.variant.id, 1), (self.variant_remote.id, 2)]).json()["id"]
        parts = self._parts_by_route(self._detail(oid))
        remote = parts["via_local"]
        self._action(oid, remote["id"], "set-route", route="supplier_own_carrier")
        detail = self._action(oid, remote["id"], "mark-shipped", tracking_number="TRK-S").json()
        # Tiekėjas išsiuntė savo dalį – mūsų dalis dar laukia pakavimo.
        self.assertEqual(detail["fulfillment_status"], "ready")
        self.assertEqual(detail["delivery_status"], "pending")
        self.assertEqual(self._queues()["ready_to_pack"], 1)
        local_line = self._line_ids(detail)["own_stock"]
        own = self._parts_by_route(detail)["own_stock"]
        self.assertEqual(own["lines"][0]["qty_shippable"], 1)

        res = self.client.post(f"/api/v1/ops/shipments/{oid}/mark-shipped", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        detail = self._detail(oid)
        self.assertEqual(detail["delivery_status"], "picked_up")
        ours = [s for s in detail["shipments"] if s["fulfillment_part_id"] is None]
        self.assertEqual(len(ours), 1)
        self.assertEqual([(ln["order_line_id"], ln["qty"]) for ln in ours[0]["lines"]],
                         [(local_line, 1)])
        self.assertEqual(self._queues()["shipped"], 1)

    def test_partial_shipment_now(self):
        self._auth()
        oid = self._create_order([(self.variant.id, 2), (self.variant_remote.id, 1)]).json()["id"]
        detail = self._detail(oid)
        ids = self._line_ids(detail)
        local, remote = ids["own_stock"], ids["via_local"]
        self.assertEqual(self._parts_by_route(detail)["own_stock"]["lines"][0]["qty_shippable"], 2)

        self.assertEqual(self._partial(oid, [(remote, 1)]).status_code, 409)
        self.assertEqual(self._partial(oid, [(local, 3)]).status_code, 409)
        self.assertEqual(self._partial(oid, []).status_code, 409)
        res = self._partial(oid, [(local, 1)])
        self.assertEqual(res.status_code, 200, res.content[:300])
        sid = res.json()["id"]
        self.assertEqual([(ln["order_line_id"], ln["qty"]) for ln in res.json()["lines"]],
                         [(local, 1)])
        self.assertEqual(self._detail(oid)["delivery_status"], "pending")

        res = self.client.patch(f"/api/v1/ops/shipments/{sid}", data={"status": "picked_up"},
                                content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        detail = self._detail(oid)
        # Likusios prekės dar laukia tiekėjo.
        self.assertEqual(detail["delivery_status"], "awaiting_stock")
        own_line = self._parts_by_route(detail)["own_stock"]["lines"][0]
        self.assertEqual((own_line["qty_shipped"], own_line["qty_shippable"]), (1, 1))
        self.assertEqual(self._queues()["shipped"], 0)

        part = self._parts_by_route(detail)["via_local"]
        self._action(oid, part["id"], "mark-ordered")
        detail = self._action(oid, part["id"], "receive").json()
        self.assertEqual(detail["fulfillment_status"], "ready")
        self.assertEqual(detail["delivery_status"], "pending")
        self.assertEqual(self._queues()["ready_to_pack"], 1)

        self.client.post(f"/api/v1/ops/shipments/{oid}/mark-shipped", HTTP_HOST="ops.local")
        detail = self._detail(oid)
        self.assertEqual(detail["delivery_status"], "picked_up")
        last = max(detail["shipments"], key=lambda s: s["id"])
        self.assertEqual(sorted((ln["order_line_id"], ln["qty"]) for ln in last["lines"]),
                         sorted([(local, 1), (remote, 1)]))

    def test_partial_shipment_blocked_by_combined_shipment(self):
        self._auth()
        oid = self._create_order([(self.variant.id, 2)]).json()["id"]
        res = self.client.post(f"/api/v1/ops/orders/{oid}/shipments", data={},
                               content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        line = self._detail(oid)["fulfillment_parts"][0]["lines"][0]
        self.assertEqual(line["qty_shippable"], 0)
        self.assertEqual(self._partial(oid, [(line["order_line_id"], 1)]).status_code, 409)

    def test_partial_shipment_limited_to_reserved_stock(self):
        self._auth()
        oid = self._create_order([(self.variant.id, 12), (self.variant_remote.id, 1)]).json()["id"]
        line = self._parts_by_route(self._detail(oid))["own_stock"]["lines"][0]
        self.assertEqual(line["qty_shippable"], 10)
        self.assertEqual(self._partial(oid, [(line["order_line_id"], 11)]).status_code, 409)

    def test_dispatched_line_shipment_is_protected(self):
        from django.utils import timezone

        from checkout.models import Shipment

        self._auth()
        oid = self._create_order([(self.variant.id, 2), (self.variant_remote.id, 1)]).json()["id"]
        local = self._line_ids(self._detail(oid))["own_stock"]
        sid = self._partial(oid, [(local, 1)]).json()["id"]
        Shipment.objects.filter(id=sid).update(
            status="picked_up", label_generated_at=timezone.now())
        res = self.client.patch(f"/api/v1/ops/orders/{oid}/lines/{local}", data={"qty": 0},
                                content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 409, res.content[:300])
        res = self.client.patch(f"/api/v1/ops/orders/{oid}/lines/{local}", data={"qty": 1},
                                content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        res = self.client.post(f"/api/v1/ops/shipments/id/{sid}/label", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 409, res.content[:300])
        self.assertEqual(Shipment.objects.filter(order_id=oid).count(), 1)

    def test_supplier_label_creates_part_shipment(self):
        from unittest import mock

        from django.utils import timezone

        def fake_label(order, *, store_on_order=False, shipment=None, **kw):
            shipment.tracking_number = "DPD-1"
            shipment.status = "packed"
            shipment.label_generated_at = timezone.now()
            shipment.save(update_fields=["tracking_number", "status", "label_generated_at"])
            shipment.apply_to_order_projection()
            return b"%PDF"

        self._auth()
        oid = self._create_order([(self.variant.id, 1), (self.variant_remote.id, 1)]).json()["id"]
        remote = self._parts_by_route(self._detail(oid))["via_local"]
        self._action(oid, remote["id"], "set-route", route="supplier_our_label")
        with mock.patch("dpd.labels.generate_a6_label_pdf_for_order", side_effect=fake_label) as m:
            res = self._action(oid, remote["id"], "supplier-label")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(m.call_count, 1)
        detail = res.json()
        part = self._parts_by_route(detail)["supplier_our_label"]
        self.assertEqual(part["shipment_tracking_number"], "DPD-1")
        # Tiekėjo etiketė nekeičia mūsų dalies būsenos.
        self.assertEqual(detail["delivery_status"], "awaiting_stock")
        local = self._parts_by_route(detail)["own_stock"]
        self.assertEqual(self._action(oid, local["id"], "supplier-label").status_code, 409)

        detail = self._action(oid, part["id"], "mark-shipped").json()
        direct = [s for s in detail["shipments"] if s["fulfillment_part_id"] == part["id"]]
        self.assertEqual([(s["status"], s["tracking_number"]) for s in direct],
                         [("picked_up", "DPD-1")])
        self.assertEqual(detail["delivery_status"], "pending")

    def test_warehouse_route_default_applies_to_new_parts(self):
        self._auth()
        res = self.client.patch(
            f"/api/v1/ops/warehouses/{self.remote_wh.id}",
            data={"fulfillment_route": "supplier_our_label",
                  "supplier_search_url": "https://b2b.example.com/search?q={code}"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["effective_fulfillment_route"], "supplier_our_label")
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        self.assertEqual(part["route"], "supplier_our_label")
        self.assertFalse(part["route_overridden"])
        self.assertEqual(part["supplier_search_url"], "https://b2b.example.com/search?q={code}")

    def test_warehouse_search_url_validation(self):
        self._auth()
        for url in ("javascript:alert(1)//{code}", "https://b2b.example.com/search"):
            res = self.client.patch(
                f"/api/v1/ops/warehouses/{self.remote_wh.id}",
                data={"supplier_search_url": url},
                content_type="application/json", HTTP_HOST="ops.local")
            self.assertEqual(res.status_code, 400)

    def test_qty_increase_reopens_received_part(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        self._action(oid, part["id"], "receive")
        line_id = part["lines"][0]["order_line_id"]
        res = self.client.patch(
            f"/api/v1/ops/orders/{oid}/lines/{line_id}",
            data={"qty": 3}, content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        detail = self._detail(oid)
        self.assertEqual(detail["fulfillment_parts"][0]["status"], "partially_received")
        self.assertEqual(detail["fulfillment_status"], "awaiting_supplier")

    def test_cancel_order_cancels_open_parts(self):
        from checkout.order_state import mark_order_cancelled
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        mark_order_cancelled(Order.objects.get(id=oid))
        order = Order.objects.get(id=oid)
        self.assertEqual(set(order.fulfillment_parts.values_list("status", flat=True)),
                         {"cancelled"})
        self.assertEqual(order.fulfillment_status, "")

    def test_part_details_patch(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        res = self.client.patch(
            f"/api/v1/ops/orders/{oid}/fulfillment-parts/{part['id']}",
            data={"supplier_reference": "INV-9", "expected_date": "2030-02-01",
                  "notes": "skambinti"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        p = res.json()["fulfillment_parts"][0]
        self.assertEqual((p["supplier_reference"], p["expected_date"], p["notes"]),
                         ("INV-9", "2030-02-01", "skambinti"))

    def test_partial_local_stock_flags_problem(self):
        self._auth()
        oid = self._create_order([(self.variant.id, 12)]).json()["id"]  # 10 on hand
        detail = self._detail(oid)
        part = detail["fulfillment_parts"][0]
        self.assertEqual(part["route"], "own_stock")
        self.assertEqual(part["status"], "problem")
        self.assertTrue(part["problem_reason"].startswith("Trūksta likučio"))
        self.assertEqual(detail["fulfillment_status"], "problem")
        res = self._action(oid, part["id"], "resolve-problem")
        self.assertIn(res.status_code, (400, 409))
        line_id = part["lines"][0]["order_line_id"]
        self.client.patch(
            f"/api/v1/ops/orders/{oid}/lines/{line_id}",
            data={"qty": 10}, content_type="application/json", HTTP_HOST="ops.local")
        detail = self._detail(oid)
        self.assertEqual(detail["fulfillment_parts"][0]["status"], "in_warehouse")
        self.assertEqual(detail["fulfillment_status"], "ready")

    def test_line_added_after_ordering_gets_new_part(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        self._action(oid, part["id"], "set-route", route="supplier_own_carrier")
        self._action(oid, part["id"], "mark-shipped")
        res = self.client.post(
            f"/api/v1/ops/orders/{oid}/lines",
            data={"variant_id": self.variant_remote.id, "qty": 1},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        statuses = sorted(p["status"] for p in self._detail(oid)["fulfillment_parts"])
        self.assertEqual(statuses, ["shipped", "to_order"])
        self.assertEqual(self._detail(oid)["fulfillment_status"], "to_order")

    def test_merge_keeps_distinct_parts_per_warehouse(self):
        self._auth()
        oid1 = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        oid2 = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        p2 = self._detail(oid2)["fulfillment_parts"][0]
        self._action(oid2, p2["id"], "set-route", route="supplier_own_carrier")
        self._action(oid2, p2["id"], "mark-shipped")
        res = self.client.post(
            "/api/v1/ops/orders/actions/merge",
            data={"primary_order_id": oid1, "merged_order_ids": [oid2]},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        parts = {(p["route"], p["status"]) for p in self._detail(oid1)["fulfillment_parts"]}
        self.assertEqual(parts, {("via_local", "to_order"), ("supplier_own_carrier", "shipped")})

    def test_revived_order_reopens_ordered_part(self):
        from checkout.order_state import mark_order_cancelled, mark_order_paid
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        self._action(oid, part["id"], "mark-ordered")
        mark_order_cancelled(Order.objects.get(id=oid))
        mark_order_paid(Order.objects.get(id=oid))
        detail = self._detail(oid)
        self.assertEqual(detail["fulfillment_parts"][0]["status"], "ordered")
        self.assertEqual(detail["fulfillment_status"], "awaiting_supplier")

    def test_legacy_supplier_cancel_keeps_order_waiting(self):
        self._auth()
        oid = self._create_order([(self.variant.id, 1), (self.variant_remote.id, 1)]).json()["id"]
        self.client.patch(
            f"/api/v1/ops/orders/{oid}/supplier",
            data={"supplier_reservation_status": "cancelled"},
            content_type="application/json", HTTP_HOST="ops.local")
        detail = self._detail(oid)
        self.assertEqual(detail["fulfillment_status"], "problem")
        self.assertEqual(detail["delivery_status"], "awaiting_stock")

    def test_received_line_moved_to_new_part_keeps_received_status(self):
        from checkout.fulfillment import sync_fulfillment_parts
        from checkout.models import FulfillmentPart
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        self._action(oid, part["id"], "mark-ordered")
        line_id = part["lines"][0]["order_line_id"]
        self._action(oid, part["id"], "receive", lines=[{"order_line_id": line_id, "qty": 1}])
        # Simulate the line's source warehouse changing away from the part.
        FulfillmentPart.objects.filter(id=part["id"]).update(warehouse=self.local_wh)
        sync_fulfillment_parts(Order.objects.get(id=oid))
        detail = self._detail(oid)
        moved = [p for p in detail["fulfillment_parts"] if p["lines"]]
        self.assertEqual(len(moved), 1)
        self.assertNotEqual(moved[0]["id"], part["id"])
        self.assertEqual(moved[0]["status"], "in_warehouse")
        self.assertNotEqual(detail["fulfillment_status"], "to_order")

    def test_supplier_reset_after_partial_receipt_stays_to_order(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 2)]).json()["id"]
        part = self._detail(oid)["fulfillment_parts"][0]
        line_id = part["lines"][0]["order_line_id"]
        self._action(oid, part["id"], "mark-ordered")
        self._action(oid, part["id"], "receive", lines=[{"order_line_id": line_id, "qty": 1}])
        self._action(oid, part["id"], "report-problem", reason="Tiekėjas neturi")
        self.client.patch(
            f"/api/v1/ops/orders/{oid}/supplier",
            data={"supplier_reservation_status": "pending"},
            content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(self._detail(oid)["fulfillment_parts"][0]["status"], "to_order")
        self.client.patch(
            f"/api/v1/ops/orders/{oid}/lines/{line_id}",
            data={"qty": 3}, content_type="application/json", HTTP_HOST="ops.local")
        detail = self._detail(oid)
        self.assertEqual(detail["fulfillment_parts"][0]["status"], "to_order")
        self.assertEqual(detail["fulfillment_status"], "to_order")
        res = self._action(oid, part["id"], "mark-ordered")
        self.assertEqual(res.status_code, 200, res.content[:300])


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class CustomerTrackingTests(TestCase):
    """Kliento užsakymo sekimas: etapas, progresas, siuntos ir laiškai."""

    setUp = OpsInventoryReservationTests.setUp
    _auth = OpsInventoryReservationTests._auth
    _create_order = OpsFulfillmentPartTests._create_order
    _action = OpsFulfillmentPartTests._action
    _detail = OpsFulfillmentPartTests._detail
    _parts_by_route = OpsFulfillmentPartTests._parts_by_route

    def _customer_order(self, oid):
        c = Client()
        c.cookies["access_token"] = issue_access_token(user_id=self.customer.id)
        res = c.get(f"/api/v1/checkout/orders/{oid}", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res

    def _emails(self, key):
        from notifications.models import OutboundEmail
        return OutboundEmail.objects.filter(template_key=key, to_email=self.customer.email)

    def test_partner_shipment_progress_and_email(self):
        self._auth()
        oid = self._create_order([(self.variant.id, 1), (self.variant_remote.id, 2)]).json()["id"]
        data = self._customer_order(oid).json()
        self.assertEqual(data["customer_stage"], "ordered_from_partner")
        self.assertEqual(data["customer_stage_label"], "Užsakytas iš partnerio")
        self.assertEqual(data["progress"],
                         {"items_total": 3, "items_ready": 1, "items_shipped": 0})
        self.assertEqual([s["code"] for s in data["timeline"]],
                         ["accepted", "paid", "ordered_from_partner", "in_warehouse",
                          "shipped", "delivered"])
        self.assertEqual(data["shipments"], [])

        remote = self._parts_by_route(self._detail(oid))["via_local"]
        self._action(oid, remote["id"], "set-route", route="supplier_own_carrier")
        with self.captureOnCommitCallbacks(execute=True):
            res = self._action(oid, remote["id"], "mark-shipped",
                               tracking_number="TRK-S", carrier_code="gls")
        self.assertEqual(res.status_code, 200, res.content[:300])
        mail = self._emails("order_shipped").get()
        self.assertIn("TRK-S", mail.body_text)
        self.assertIn("GLS", mail.body_text)
        self.assertIn("dalį užsakymo", mail.body_text)

        res = self._customer_order(oid)
        data = res.json()
        self.assertEqual(data["customer_stage"], "partially_shipped")
        self.assertEqual(data["progress"],
                         {"items_total": 3, "items_ready": 3, "items_shipped": 2})
        [sh] = data["shipments"]
        self.assertEqual((sh["source"], sh["source_label"]),
                         ("partner", "Iš partnerio sandėlio"))
        self.assertEqual((sh["tracking_number"], sh["carrier"]), ("TRK-S", "GLS"))
        self.assertEqual([i["qty"] for i in sh["items"]], [2])
        self.assertTrue(sh["dispatched_at"])
        self.assertNotIn(b"Supplier X", res.content)
        self.assertNotIn(b"suppx", res.content)

    def test_extra_parcels_without_lines_do_not_double_count(self):
        from checkout.customer_tracking import _order_url, build_customer_tracking
        from checkout.models import Order, Shipment

        self._auth()
        oid = self._create_order([(self.variant.id, 2)]).json()["id"]
        order = Order.objects.get(id=oid)
        for trk in ("P1", "P2"):
            Shipment.objects.create(order=order, kind=Shipment.Kind.OUTBOUND,
                                    status=Shipment.Status.IN_TRANSIT, tracking_number=trk)
        data = build_customer_tracking(Order.objects.get(id=oid), "lt")
        self.assertEqual(data["progress"]["items_shipped"], 2)
        self.assertEqual([sum(i["qty"] for i in sh["items"]) for sh in data["shipments"]], [2, 0])
        self.assertEqual(data["customer_stage"], "shipped")
        self.assertEqual(_order_url(order), f"https://ops.local/paskyra/uzsakymai/{oid}")

    def test_shipped_and_arrival_emails_sent_once(self):
        from checkout.models import Shipment

        self._auth()
        oid = self._create_order([(self.variant.id, 2)]).json()["id"]
        self.assertEqual(self._customer_order(oid).json()["customer_stage"], "preparing")
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(f"/api/v1/ops/shipments/{oid}/mark-shipped",
                                   HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        sid = Shipment.objects.get(order_id=oid).id
        for status in ("in_transit", "at_pickup_point", "delivered"):
            with self.captureOnCommitCallbacks(execute=True):
                res = self.client.patch(f"/api/v1/ops/shipments/{sid}", data={"status": status},
                                        content_type="application/json", HTTP_HOST="ops.local")
            self.assertEqual(res.status_code, 200, res.content[:300])
            if status == "at_pickup_point":
                data = self._customer_order(oid).json()
                self.assertEqual(data["customer_stage"], "at_pickup_point")
        self.assertEqual(self._emails("order_shipped").count(), 1)
        arrived = self._emails("order_arrived").get()
        self.assertIn("paštomate", arrived.subject)
        data = self._customer_order(oid).json()
        self.assertEqual(data["customer_stage"], "delivered")
        self.assertTrue(all(s["done"] for s in data["timeline"]))
        self.assertTrue(OrderEvent.objects.filter(order_id=oid, name="customer_email").exists())

    def test_delay_warning_when_partner_eta_misses_promise(self):
        import datetime

        from django.utils import timezone

        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        today = timezone.localdate()
        Order.objects.filter(id=oid).update(delivery_max_date=today + datetime.timedelta(days=3))
        part = self._detail(oid)["fulfillment_parts"][0]
        late = (today + datetime.timedelta(days=5)).isoformat()
        with self.captureOnCommitCallbacks(execute=True):
            self._action(oid, part["id"], "mark-ordered", expected_date=late)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.patch(f"/api/v1/ops/orders/{oid}/fulfillment-parts/{part['id']}",
                              data={"expected_date": late}, content_type="application/json",
                              HTTP_HOST="ops.local")
        mail = self._emails("order_delayed").get()
        eta = (today + datetime.timedelta(days=7)).isoformat()
        self.assertIn(eta, mail.body_text)
        data = self._customer_order(oid).json()
        self.assertTrue(data["delayed"])
        self.assertEqual(data["eta_date"], eta)

    def test_no_delay_warning_when_on_time(self):
        import datetime

        from django.utils import timezone

        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        today = timezone.localdate()
        Order.objects.filter(id=oid).update(delivery_max_date=today + datetime.timedelta(days=6))
        part = self._detail(oid)["fulfillment_parts"][0]
        with self.captureOnCommitCallbacks(execute=True):
            self._action(oid, part["id"], "mark-ordered",
                         expected_date=(today + datetime.timedelta(days=2)).isoformat())
        self.assertFalse(self._emails("order_delayed").exists())
        self.assertFalse(self._customer_order(oid).json()["delayed"])

    def test_daily_scan_warns_once_when_goods_still_missing(self):
        import datetime

        from django.utils import timezone

        from checkout.customer_tracking import notify_delays

        self._auth()
        oid = self._create_order([(self.variant_remote.id, 1)]).json()["id"]
        own = self._create_order([(self.variant.id, 1)]).json()["id"]
        tomorrow = timezone.localdate() + datetime.timedelta(days=1)
        Order.objects.filter(id__in=[oid, own]).update(delivery_max_date=tomorrow)
        self.assertEqual(notify_delays(), 1)
        self.assertEqual(notify_delays(), 0)
        self.assertEqual(self._emails("order_delayed").count(), 1)
        self.assertIsNotNone(Order.objects.get(id=oid).delay_notified_at)
        self.assertIsNone(Order.objects.get(id=own).delay_notified_at)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OpsPurchaseOrderTests(TestCase):
    """Užsakymai tiekėjams: „Reikia užsakyti“, PO, priėmimas ir paskirstymas."""

    setUp = OpsInventoryReservationTests.setUp
    _auth = OpsInventoryReservationTests._auth

    def _create_order(self, lines, status="paid"):
        data = {
            "user_id": self.customer.id,
            "shipping_method": "dpd_locker",
            "lines": [{"variant_id": v, "qty": q} for v, q in lines],
        }
        if status:
            data["status"] = status
        res = self.client.post("/api/v1/ops/orders", data=data,
                               content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()["id"]

    def _get(self, path, **params):
        return self.client.get(f"/api/v1/ops{path}", params, HTTP_HOST="ops.local")

    def _post(self, path, **data):
        return self.client.post(f"/api/v1/ops{path}", data=data,
                                content_type="application/json", HTTP_HOST="ops.local")

    def _patch(self, path, **data):
        return self.client.patch(f"/api/v1/ops{path}", data=data,
                                 content_type="application/json", HTTP_HOST="ops.local")

    def _remote_part(self, oid):
        detail = self._get(f"/orders/{oid}").json()
        return next(p for p in detail["fulfillment_parts"] if p["route"] == "via_local"), detail

    def _to_order(self):
        return self._get("/purchasing/to-order").json()["groups"]

    def _two_orders(self):
        self.variant_remote.supplier_code = "AB-200"
        self.variant_remote.trade_pack_qty = 10
        self.variant_remote.cost_eur = "7.50"
        self.variant_remote.save()
        self.remote_wh.supplier_search_url = "https://b2b.example/search?q={code}"
        self.remote_wh.save()
        o1 = self._create_order([(self.variant_remote.id, 2)])
        o2 = self._create_order([(self.variant.id, 1), (self.variant_remote.id, 3)])
        return o1, o2

    def test_to_order_grouped_by_supplier(self):
        self._auth()
        o1, o2 = self._two_orders()
        self._create_order([(self.variant_remote.id, 4)], status="")  # neapmokėtas
        groups = self._to_order()
        self.assertEqual(len(groups), 1)
        g = groups[0]
        self.assertEqual(g["warehouse_code"], "suppx")
        self.assertEqual(g["qty_total"], 5)
        self.assertEqual(g["copy_text"], "AB-200\t5")
        item = g["items"][0]
        self.assertEqual(item["sku"], "V-200")
        self.assertEqual(item["trade_pack_qty"], 10)
        self.assertEqual(item["search_url"], "https://b2b.example/search?q=AB-200")
        self.assertEqual(item["unit_cost_eur"], "7.50")
        self.assertEqual([o["order_id"] for o in item["orders"]], [o1, o2])

    def test_po_from_demand_receive_allocates_oldest_paid_first(self):
        from catalog.models import InventoryAdjustment
        self._auth()
        o1, o2 = self._two_orders()
        wh = self.remote_wh.id
        res = self._post("/purchase-orders", warehouse_id=wh)
        self.assertEqual(res.status_code, 200, res.content[:300])
        po = res.json()
        self.assertEqual(po["status"], "draft")
        self.assertTrue(po["number"].startswith("PO-"))
        line = po["lines"][0]
        self.assertEqual(line["qty_ordered"], 5)  # pagal poreikį, be apvalinimo iki 10
        self.assertEqual(line["qty_for_orders"], 5)
        self.assertEqual(sorted(po["order_ids"]), [o1, o2])
        # Jau įtraukta į PO juodraštį – nebėra „Reikia užsakyti“.
        self.assertEqual(self._to_order(), [])

        # Kiekis ranka: 12 (2 vnt. atsargoms).
        res = self._patch(f"/purchase-orders/{po['id']}/lines/{line['id']}", qty=12)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["lines"][0]["qty_for_stock"], 7)
        self.assertEqual(res.json()["copy_text"], "AB-200\t12")

        res = self._post(f"/purchase-orders/{po['id']}/actions/mark-ordered",
                         supplier_reference="SUP-77", expected_date="2030-01-10")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["status"], "ordered")
        part, detail = self._remote_part(o1)
        self.assertEqual(part["status"], "ordered")
        self.assertEqual(part["supplier_reference"], "SUP-77")
        self.assertEqual(part["expected_date"], "2030-01-10")
        self.assertEqual(detail["fulfillment_status"], "awaiting_supplier")

        res = self._post(f"/purchase-orders/{po['id']}/receive",
                         lines=[{"line_id": line["id"], "qty": 4}],
                         receive_warehouse_id=self.local_wh.id)
        self.assertEqual(res.status_code, 200, res.content[:300])
        body = res.json()
        self.assertEqual(body["purchase_order"]["status"], "partially_received")
        self.assertEqual([(a["order_id"], a["qty"]) for a in body["allocated"]], [(o1, 2), (o2, 2)])
        self.assertEqual(body["to_stock"], [])
        part, detail = self._remote_part(o1)
        self.assertEqual(part["status"], "in_warehouse")
        self.assertEqual(detail["fulfillment_status"], "ready")
        part, detail = self._remote_part(o2)
        self.assertEqual(part["status"], "partially_received")

        res = self._post(f"/purchase-orders/{po['id']}/receive",
                         lines=[{"line_id": line["id"], "qty": 8}],
                         receive_warehouse_id=self.local_wh.id)
        body = res.json()
        self.assertEqual(body["purchase_order"]["status"], "received")
        self.assertEqual([(a["order_id"], a["qty"]) for a in body["allocated"]], [(o2, 1)])
        self.assertEqual(body["to_stock"], [{"sku": "V-200", "qty": 7, "warehouse_code": "locwh"}])
        part, detail = self._remote_part(o2)
        self.assertEqual(part["status"], "in_warehouse")
        self.assertEqual(detail["fulfillment_status"], "ready")
        item = InventoryItem.objects.get(variant=self.variant_remote, warehouse=self.local_wh)
        self.assertEqual(int(item.qty_on_hand), 7)
        adj = InventoryAdjustment.objects.get(inventory_item=item)
        self.assertEqual(adj.reason_code, "purchase_receipt")
        self.assertEqual(adj.comment, po["number"])

    def test_stock_replenishment_po_without_orders(self):
        self._auth()
        res = self._post("/purchase-orders", warehouse_id=self.remote_wh.id,
                         lines=[{"variant_id": self.variant_nostock.id, "qty": 6}])
        self.assertEqual(res.status_code, 200, res.content[:300])
        po = res.json()
        self.assertEqual(po["lines"][0]["qty_for_stock"], 6)
        res = self._post(f"/purchase-orders/{po['id']}/receive",
                         lines=[{"line_id": po["lines"][0]["id"], "qty": 6}],
                         receive_warehouse_id=self.local_wh.id)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["purchase_order"]["status"], "received")
        item = InventoryItem.objects.get(variant=self.variant_nostock, warehouse=self.local_wh)
        self.assertEqual(int(item.qty_on_hand), 6)

    def test_receive_requires_target_when_several_local_warehouses(self):
        self._auth()
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id,
                        lines=[{"variant_id": self.variant_nostock.id, "qty": 1}]).json()
        res = self._post(f"/purchase-orders/{po['id']}/receive",
                         lines=[{"line_id": po["lines"][0]["id"], "qty": 1}])
        self.assertEqual(res.status_code, 409)
        res = self._post(f"/purchase-orders/{po['id']}/receive",
                         lines=[{"line_id": po["lines"][0]["id"], "qty": 1}],
                         receive_warehouse_id=self.remote_wh.id)
        self.assertEqual(res.status_code, 409)
        Warehouse.objects.filter(kind="local").exclude(id=self.local_wh.id).update(is_active=False)
        res = self._post(f"/purchase-orders/{po['id']}/receive",
                         lines=[{"line_id": po["lines"][0]["id"], "qty": 1}])
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["to_stock"][0]["warehouse_code"], "locwh")

    def test_scan_ean_and_pack_barcode(self):
        self._auth()
        self.variant_remote.barcode = "4770000000017"
        self.variant_remote.pack_barcode = "4770000000024"
        self.variant_remote.trade_pack_qty = 10
        self.variant_remote.save()
        oid = self._create_order([(self.variant_remote.id, 3)])
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id).json()
        self._post(f"/purchase-orders/{po['id']}/actions/mark-ordered")
        res = self._post(f"/purchase-orders/{po['id']}/scan", code="4770000000017",
                         receive_warehouse_id=self.local_wh.id)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["qty"], 1)
        self.assertEqual(res.json()["allocated"][0]["order_id"], oid)
        res = self._post(f"/purchase-orders/{po['id']}/scan", code="4770000000024",
                         receive_warehouse_id=self.local_wh.id)
        body = res.json()
        self.assertEqual(body["qty"], 10)
        self.assertEqual(body["allocated"][0]["qty"], 2)
        self.assertEqual(body["to_stock"][0]["qty"], 8)
        self.assertEqual(self._remote_part(oid)[0]["status"], "in_warehouse")
        res = self._post(f"/purchase-orders/{po['id']}/scan", code="nope")
        self.assertEqual(res.status_code, 404)

    def test_cancel_po_returns_parts_to_order(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 2)])
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id).json()
        self._post(f"/purchase-orders/{po['id']}/actions/mark-ordered")
        self.assertEqual(self._remote_part(oid)[0]["status"], "ordered")
        res = self._post(f"/purchase-orders/{po['id']}/actions/cancel")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["status"], "cancelled")
        self.assertEqual(self._remote_part(oid)[0]["status"], "to_order")
        self.assertEqual(self._to_order()[0]["qty_total"], 2)

        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id).json()
        self._post(f"/purchase-orders/{po['id']}/receive",
                   lines=[{"line_id": po["lines"][0]["id"], "qty": 1}],
                   receive_warehouse_id=self.local_wh.id)
        res = self._post(f"/purchase-orders/{po['id']}/actions/cancel")
        self.assertEqual(res.status_code, 409)

    def test_reduce_qty_releases_newest_demand(self):
        self._auth()
        o1, o2 = self._two_orders()
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id).json()
        self._post(f"/purchase-orders/{po['id']}/actions/mark-ordered")
        self.assertEqual(self._remote_part(o2)[0]["status"], "ordered")
        res = self._patch(f"/purchase-orders/{po['id']}/lines/{po['lines'][0]['id']}", qty=2)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["order_ids"], [o1])
        self.assertEqual(self._remote_part(o1)[0]["status"], "ordered")
        self.assertEqual(self._remote_part(o2)[0]["status"], "to_order")
        groups = self._to_order()
        self.assertEqual(groups[0]["qty_total"], 3)
        self.assertEqual([o["order_id"] for o in groups[0]["items"][0]["orders"]], [o2])

    def test_overdue_filter_and_validation(self):
        self._auth()
        self._create_order([(self.variant_remote.id, 1)])
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id).json()
        res = self._post(f"/purchase-orders/{po['id']}/actions/mark-ordered",
                         expected_date="2020-01-01")
        self.assertTrue(res.json()["is_overdue"])
        res = self._get("/purchase-orders", overdue="true")
        self.assertEqual([r["id"] for r in res.json()["results"]], [po["id"]])
        res = self._get("/purchase-orders", status="open")
        self.assertEqual(res.json()["total_count"], 1)
        self.assertEqual(self._post(f"/purchase-orders/{po['id']}/actions/mark-ordered").status_code, 409)
        self.assertEqual(self._post(f"/purchase-orders/{po['id']}/actions/nope").status_code, 400)
        # Vietinis sandėlis nėra tiekėjas; tuščias poreikis – nėra ką užsakyti.
        self.assertEqual(self._post("/purchase-orders", warehouse_id=self.local_wh.id).status_code, 409)
        self.assertEqual(self._post("/purchase-orders", warehouse_id=self.remote_wh.id).status_code, 409)

    def test_partial_cover_receipt_keeps_rest_to_order(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 5)])
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id,
                        lines=[{"variant_id": self.variant_remote.id, "qty": 3}]).json()
        self._post(f"/purchase-orders/{po['id']}/actions/mark-ordered")
        self.assertEqual(self._remote_part(oid)[0]["status"], "to_order")
        res = self._post(f"/purchase-orders/{po['id']}/receive",
                         lines=[{"line_id": po["lines"][0]["id"], "qty": 3}],
                         receive_warehouse_id=self.local_wh.id)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(self._remote_part(oid)[0]["status"], "to_order")
        self.assertEqual(self._to_order()[0]["qty_total"], 2)

    def test_stock_only_po_edits_do_not_take_customer_demand(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 2)])
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id, link_demand=False,
                        lines=[{"variant_id": self.variant_remote.id, "qty": 1}]).json()
        line_id = po["lines"][0]["id"]
        res = self._patch(f"/purchase-orders/{po['id']}/lines/{line_id}", qty=4)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["lines"][0]["qty_for_orders"], 0)
        res = self._post(f"/purchase-orders/{po['id']}/lines",
                         variant_id=self.variant_nostock.id, qty=2)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["order_ids"], [])
        self.assertEqual(self._to_order()[0]["items"][0]["orders"][0]["order_id"], oid)

    def test_scan_code_shared_by_two_lines_is_rejected(self):
        self._auth()
        for v in (self.variant_remote, self.variant_nostock):
            v.supplier_code = "SAME-1"
            v.save()
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id, link_demand=False,
                        lines=[{"variant_id": self.variant_remote.id, "qty": 1},
                               {"variant_id": self.variant_nostock.id, "qty": 1}]).json()
        res = self._post(f"/purchase-orders/{po['id']}/scan", code="SAME-1",
                         receive_warehouse_id=self.local_wh.id)
        self.assertEqual(res.status_code, 409, res.content[:300])
        res = self._post(f"/purchase-orders/{po['id']}/scan", code=self.variant_nostock.sku,
                         receive_warehouse_id=self.local_wh.id)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_receive_on_draft_marks_covered_parts_ordered(self):
        self._auth()
        o1, o2 = self._two_orders()
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id).json()
        res = self._post(f"/purchase-orders/{po['id']}/receive",
                         lines=[{"line_id": po["lines"][0]["id"], "qty": 2}],
                         receive_warehouse_id=self.local_wh.id)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["purchase_order"]["status"], "partially_received")
        self.assertEqual(self._remote_part(o1)[0]["status"], "in_warehouse")
        self.assertEqual(self._remote_part(o2)[0]["status"], "ordered")

    def _queues(self):
        return self._get("/orders/queues").json()

    def _part_action(self, oid, part_id, action, **data):
        return self._post(f"/orders/{oid}/fulfillment-parts/{part_id}/actions/{action}", **data)

    def test_supplier_cart_accumulates_orders_and_release_marks_ordered(self):
        self._auth()
        o1, o2 = self._two_orders()
        self.assertEqual(self._queues()["to_order"], 2)
        part, _ = self._remote_part(o1)
        self.assertEqual(part["next_actions"][0], "add_to_cart")
        self.assertEqual(part["qty_uncovered"], 2)

        # Iš užsakymo kortelės: tik šio užsakymo prekės.
        res = self._part_action(o1, part["id"], "add-to-cart")
        self.assertEqual(res.status_code, 200, res.content[:300])
        part = next(p for p in res.json()["fulfillment_parts"] if p["route"] == "via_local")
        self.assertEqual(part["status"], "to_order")
        self.assertEqual(part["qty_uncovered"], 0)
        self.assertEqual(part["next_actions"][0], "open_cart")
        cart_id = part["cart_po_id"]
        self.assertIsNotNone(cart_id)
        q = self._queues()
        self.assertEqual((q["to_order"], q["awaiting_supplier"]), (1, 1))
        rows = self._get("/orders", queue="awaiting_supplier").json()["results"]
        self.assertEqual([(r["id"], r["in_supplier_cart"]) for r in rows], [(o1, True)])
        groups = self._to_order()
        self.assertEqual(groups[0]["qty_total"], 3)
        self.assertEqual(groups[0]["cart_po_id"], cart_id)
        # Antra kartą tas pats – nėra ką dėti.
        self.assertEqual(self._part_action(o1, part["id"], "add-to-cart").status_code, 409)

        # Iš „Reikia užsakyti“: likęs tiekėjo poreikis į tą patį krepšelį.
        res = self._post("/purchasing/cart", warehouse_id=self.remote_wh.id)
        self.assertEqual(res.status_code, 200, res.content[:300])
        cart = res.json()
        self.assertEqual(cart["id"], cart_id)
        self.assertEqual(cart["status"], "draft")
        self.assertEqual([(ln["qty_ordered"], ln["qty_for_orders"]) for ln in cart["lines"]], [(5, 5)])
        self.assertEqual(sorted(cart["order_ids"]), [o1, o2])
        self.assertEqual(self._to_order(), [])
        self.assertEqual(self._queues()["to_order"], 0)

        res = self._post(f"/purchase-orders/{cart_id}/actions/mark-ordered",
                         supplier_reference="SUP-9")
        self.assertEqual(res.status_code, 200, res.content[:300])
        for oid in (o1, o2):
            part, detail = self._remote_part(oid)
            self.assertEqual(part["status"], "ordered")
            self.assertEqual(part["purchase_orders"][0]["id"], cart_id)
            self.assertEqual(detail["fulfillment_status"], "awaiting_supplier")
        rows = self._get("/orders", queue="awaiting_supplier").json()["results"]
        self.assertFalse(any(r["in_supplier_cart"] for r in rows))

        # Naujas užsakymas – naujas krepšelis (senasis jau paleistas).
        o3 = self._create_order([(self.variant_remote.id, 1)])
        part, _ = self._remote_part(o3)
        res = self._part_action(o3, part["id"], "add-to-cart")
        new_cart = next(p for p in res.json()["fulfillment_parts"])["cart_po_id"]
        self.assertNotEqual(new_cart, cart_id)

    def test_legacy_reserved_adds_to_cart_instead_of_marking_ordered(self):
        self._auth()
        o1, _ = self._two_orders()
        res = self._patch(f"/orders/{o1}/supplier", supplier_reservation_status="reserved")
        self.assertEqual(res.status_code, 200, res.content[:300])
        part, _ = self._remote_part(o1)
        self.assertEqual(part["status"], "to_order")
        self.assertIsNotNone(part["cart_po_id"])
        self.assertEqual(self._to_order()[0]["qty_total"], 3)

    def test_orphan_ordered_parts_command_moves_parts_to_cart(self):
        from io import StringIO

        from django.core.management import call_command
        self._auth()
        o1, _ = self._two_orders()
        part, _ = self._remote_part(o1)
        self._part_action(o1, part["id"], "mark-ordered")
        self.assertEqual(self._to_order()[0]["qty_total"], 3)
        call_command("cart_orphan_ordered_parts", stdout=StringIO())
        self.assertEqual(self._remote_part(o1)[0]["status"], "ordered")
        call_command("cart_orphan_ordered_parts", "--apply", stdout=StringIO())
        part, _ = self._remote_part(o1)
        self.assertEqual(part["status"], "to_order")
        self.assertIsNotNone(part["cart_po_id"])

    def test_problem_part_resolved_after_cart_release_becomes_ordered(self):
        self._auth()
        o1, _ = self._two_orders()
        part, _ = self._remote_part(o1)
        cart_id = self._part_action(o1, part["id"], "add-to-cart").json()["fulfillment_parts"][0]["cart_po_id"]
        self._part_action(o1, part["id"], "report-problem", reason="Tiekėjas vėluoja")
        self._post(f"/purchase-orders/{cart_id}/actions/mark-ordered", supplier_reference="SUP-1")
        self.assertEqual(self._remote_part(o1)[0]["status"], "problem")
        res = self._part_action(o1, part["id"], "resolve-problem")
        self.assertEqual(res.status_code, 200, res.content[:300])
        part, _ = self._remote_part(o1)
        self.assertEqual(part["status"], "ordered")
        self.assertEqual(part["supplier_reference"], "SUP-1")

    def test_reduce_sent_po_after_partial_receipt_returns_rest_to_order(self):
        self._auth()
        oid = self._create_order([(self.variant_remote.id, 3)])
        po = self._post("/purchase-orders", warehouse_id=self.remote_wh.id).json()
        line_id = po["lines"][0]["id"]
        self._post(f"/purchase-orders/{po['id']}/actions/mark-ordered")
        self._post(f"/purchase-orders/{po['id']}/receive", lines=[{"line_id": line_id, "qty": 1}],
                   receive_warehouse_id=self.local_wh.id)
        res = self._patch(f"/purchase-orders/{po['id']}/lines/{line_id}", qty=1)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()["status"], "received")
        part, _ = self._remote_part(oid)
        self.assertEqual(part["status"], "to_order")
        self.assertEqual(part["next_actions"][0], "add_to_cart")
        self.assertEqual(self._to_order()[0]["qty_total"], 2)


class SplitShippingTests(CheckoutProviderConfirmTests):
    """BZ-43: siuntimas kartu / atskirai (local + remote sandėliai)."""

    def setUp(self):
        super().setUp()
        from catalog.models import Product, TaxClass, Variant
        from checkout.models import CartItem
        from shipping.models import ShippingMethod, ShippingRate

        tax = TaxClass.objects.get(code="standard")
        remote_wh = Warehouse.objects.create(
            code="sup_wh", name="Tiekėjas", kind="remote", country_code="LT",
            is_active=True)
        product = Product.objects.create(
            sku="P-R", name="Tiekėjo prekė", slug="tiekejo-preke",
            tax_class=tax, is_active=True)
        self.remote_variant = Variant.objects.create(
            product=product, sku="SKU-R", name="Vnt",
            price_eur="20.00", is_active=True)
        self.remote_offer = InventoryItem.objects.create(
            variant=self.remote_variant, warehouse=remote_wh,
            qty_on_hand=5, qty_reserved=0)
        cart = self.user.carts.get(shop=self.shop)
        self.remote_item = CartItem.objects.create(
            cart=cart, variant=self.remote_variant,
            offer=self.remote_offer, qty=1)
        self.local_item = CartItem.objects.filter(cart=cart).exclude(
            id=self.remote_item.id).get()

        sm, _ = ShippingMethod.objects.get_or_create(
            code="dpd_courier", defaults={
                "name": "DPD courier", "carrier_code": "dpd",
                "is_active": True})
        sm.is_active = True
        sm.save()
        self.rate, _ = ShippingRate.objects.update_or_create(
            method=sm, country_code="LT",
            defaults={"net_eur": "5.00", "is_active": True})

    def _preview(self, **extra):
        import json
        return self.client.post(
            "/api/v1/checkout/preview",
            data=json.dumps({
                "shipping_address_id": self.addr.id,
                "shipping_method": "dpd_courier",
                "payment_method": "bank_transfer",
                **extra,
            }),
            content_type="application/json", HTTP_HOST="ops.local")

    def _confirm_split(self, payment_method="bank_transfer", preference="split"):
        import json
        return self.client.post(
            "/api/v1/checkout/confirm",
            data=json.dumps({
                "shipping_address_id": self.addr.id,
                "shipping_method": "dpd_courier",
                "payment_method": payment_method,
                "shipping_preference": preference,
                "consents": [
                    {"kind": "terms", "document_version": "v1"},
                    {"kind": "privacy", "document_version": "v1"},
                ],
            }),
            content_type="application/json", HTTP_HOST="ops.local")

    def test_cart_lists_groups(self):
        res = self.client.get("/api/v1/checkout/cart", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:400])
        out = res.json()
        self.assertTrue(out["split_available"])
        groups = {g["key"]: g for g in out["shipping_groups"]}
        self.assertEqual(groups["local"]["item_ids"], [self.local_item.id])
        self.assertEqual(groups["remote"]["item_ids"], [self.remote_item.id])
        self.assertEqual(
            groups["remote"]["delivery_window"]["rule_code"], "remote-default")

    def test_preview_together_charges_one_parcel(self):
        res = self._preview()
        self.assertEqual(res.status_code, 200, res.content[:400])
        out = res.json()
        self.assertEqual(out["shipping_preference"], "together")
        self.assertTrue(out["split_available"])
        self.assertEqual(out["shipments_count"], 1)
        self.assertEqual(out["shipping_total"]["net"], "5.00")
        self.assertTrue(all(g["shipping"] is None for g in out["shipping_groups"]))

    def test_preview_split_charges_each_parcel(self):
        out = self._preview(shipping_preference="split").json()
        self.assertEqual(out["shipping_preference"], "split")
        self.assertEqual(out["shipments_count"], 2)
        self.assertEqual(out["shipping_total"]["net"], "10.00")
        self.assertEqual(
            [g["shipping"]["net"] for g in out["shipping_groups"]],
            ["5.00", "5.00"])

    def test_preview_split_non_eur_parcels_sum_to_total(self):
        from datetime import date
        from api.models import CurrencyRate

        CurrencyRate.objects.update_or_create(currency="PLN", defaults={
            "ecb_rate": Decimal("4.333000"), "ecb_rate_date": date(2026, 12, 15),
            "buffer_percent": Decimal("0"), "manual_rate": None,
            "rounding_mode": CurrencyRate.RoundingMode.EXACT, "is_active": True})
        self.shop.currency = "PLN"
        self.shop.save(update_fields=["currency"])
        out = self._preview(shipping_preference="split").json()
        self.assertEqual(out["shipping_total"]["currency"], "PLN")
        groups = [g["shipping"] for g in out["shipping_groups"]]
        self.assertEqual([g["net"] for g in groups], ["21.67", "21.67"])
        for key in ("net", "vat", "gross"):
            self.assertEqual(
                sum(Decimal(g[key]) for g in groups),
                Decimal(out["shipping_total"][key]), key)

    def test_split_parcel_vat_sums_to_total(self):
        self.rate.net_eur = Decimal("5.02")
        self.rate.save()
        out = self._preview(shipping_preference="split").json()
        groups = [g["shipping"] for g in out["shipping_groups"]]
        for key in ("net", "vat", "gross"):
            self.assertEqual(
                sum(Decimal(g[key]) for g in groups),
                Decimal(out["shipping_total"][key]), key)

    def test_free_shipping_coupon_needs_no_rate_with_fixed_prices(self):
        from api.models import CurrencyRate
        from catalog.models import VariantShopPrice
        from promotions.models import Coupon

        CurrencyRate.objects.filter(currency="PLN").delete()
        self.shop.currency = "PLN"
        self.shop.save(update_fields=["currency"])
        for variant in (self.local_item.variant, self.remote_variant):
            VariantShopPrice.objects.create(
                shop=self.shop, variant=variant, net_amount=Decimal("40.00"),
                source=VariantShopPrice.Source.MANUAL)
        Coupon.objects.create(code="ship0", free_shipping=True, is_active=True)
        res = self._preview(shipping_preference="split", coupon_code="ship0")
        self.assertEqual(res.status_code, 200, res.content[:400])
        self.assertEqual(res.json()["shipping_total"]["net"], "0.00")

    def test_free_threshold_split_one_free_parcel(self):
        # Prekės: 10 + 20 neto → 36.30 su PVM ≥ 30.
        self.rate.free_over_gross_eur = Decimal("30.00")
        self.rate.save()
        out = self._preview(shipping_preference="split").json()
        self.assertEqual(out["shipping_total"]["net"], "5.00")
        self.assertEqual(
            [g["shipping"]["net"] for g in out["shipping_groups"]],
            ["0.00", "5.00"])
        together = self._preview().json()
        self.assertEqual(together["shipping_total"]["net"], "0.00")

    def test_free_threshold_not_reached(self):
        self.rate.free_over_gross_eur = Decimal("100.00")
        self.rate.save()
        out = self._preview(shipping_preference="split").json()
        self.assertEqual(out["shipping_total"]["net"], "10.00")

    def test_split_unavailable_falls_back_to_together(self):
        self.remote_item.delete()
        out = self._preview(shipping_preference="split").json()
        self.assertFalse(out["split_available"])
        self.assertEqual(out["shipping_preference"], "together")
        self.assertEqual(out["shipping_total"]["net"], "5.00")

    def test_confirm_split_persists_groups_and_totals(self):
        res = self._confirm_split()
        self.assertEqual(res.status_code, 200, res.content[:400])
        order = Order.objects.get(id=res.json()["order_id"])
        self.assertEqual(order.shipping_preference, "split")
        self.assertEqual(order.shipping_charged_parcels, 2)
        self.assertEqual(order.shipping_net, Decimal("10.00"))
        lines = {ln.sku: ln.id for ln in order.lines.all()}
        self.assertEqual(
            [(g["key"], g["line_ids"]) for g in order.shipping_groups],
            [("local", [lines["SKU-C"]]), ("remote", [lines["SKU-R"]])])
        order.recalculate_totals()
        self.assertEqual(order.shipping_net, Decimal("10.00"))

        detail = self.client.get(
            f"/api/v1/checkout/orders/{order.id}", HTTP_HOST="ops.local").json()
        self.assertEqual(detail["shipping_preference"], "split")
        self.assertEqual(
            [g["shipping"]["net"] for g in detail["shipping_groups"]],
            ["5.00", "5.00"])

    def test_confirm_split_rejects_cod(self):
        res = self._confirm_split(payment_method="cod")
        self.assertEqual(res.status_code, 400, res.content[:400])
        self.assertFalse(Order.objects.exists())
        ok = self._confirm_split(payment_method="cod", preference="together")
        self.assertEqual(ok.status_code, 200, ok.content[:400])

    def test_payment_options_hide_cod_for_split(self):
        base = "/api/v1/checkout/payment-options?country_code=LT&shipping_method=dpd_courier"
        ids = [o["id"] for o in self.client.get(base, HTTP_HOST="ops.local").json()]
        self.assertIn("cod", ids)
        ids = [o["id"] for o in self.client.get(
            base + "&shipping_preference=split", HTTP_HOST="ops.local").json()]
        self.assertNotIn("cod", ids)

    def test_charged_parcels_rule(self):
        from checkout.shipping_split import charged_parcels
        self.assertEqual(charged_parcels(
            preference="split", groups_count=2,
            physical_gross=Decimal("50"), free_over_gross=None), 2)
        self.assertEqual(charged_parcels(
            preference="split", groups_count=2,
            physical_gross=Decimal("50"), free_over_gross=Decimal("50")), 1)
        self.assertEqual(charged_parcels(
            preference="together", groups_count=2,
            physical_gross=Decimal("50"), free_over_gross=Decimal("50")), 0)
        self.assertEqual(charged_parcels(
            preference="together", groups_count=0,
            physical_gross=Decimal("0"), free_over_gross=None), 0)

    def test_split_order_label_shipment_carries_only_available_lines(self):
        from checkout.fulfillment import sync_fulfillment_parts
        from checkout.ops.shared import _get_or_create_primary_shipment
        res = self._confirm_split()
        order = Order.objects.get(id=res.json()["order_id"])
        sync_fulfillment_parts(order)
        shipment = _get_or_create_primary_shipment(order)
        carried = {sl.order_line.sku: sl.qty for sl in shipment.lines.select_related("order_line")}
        self.assertEqual(carried, {"SKU-C": 1})

    def _remove_line_and_recalc(self, order, sku):
        order.lines.filter(sku=sku).delete()
        order.recalculate_totals()
        return order

    def test_removed_split_group_no_longer_charged(self):
        order = Order.objects.get(id=self._confirm_split().json()["order_id"])
        self._remove_line_and_recalc(order, "SKU-R")
        self.assertEqual(order.shipping_net, Decimal("5.00"))

    def test_removed_paid_group_keeps_free_parcel(self):
        self.rate.free_over_gross_eur = Decimal("30.00")
        self.rate.save()
        order = Order.objects.get(id=self._confirm_split().json()["order_id"])
        self.assertEqual(order.shipping_net, Decimal("5.00"))
        self._remove_line_and_recalc(order, "SKU-R")
        self.assertEqual(order.shipping_net, Decimal("0.00"))

    def test_method_change_recomputes_free_parcels(self):
        from checkout.shipping_split import recompute_charged_parcels
        from shipping.models import ShippingMethod, ShippingRate
        self.rate.free_over_gross_eur = Decimal("30.00")
        self.rate.save()
        order = Order.objects.get(
            id=self._confirm_split(preference="together").json()["order_id"])
        self.assertEqual(order.shipping_charged_parcels, 0)
        locker, _ = ShippingMethod.objects.get_or_create(
            code="dpd_locker", defaults={"name": "DPD locker", "is_active": True})
        ShippingRate.objects.update_or_create(
            method=locker, country_code="LT",
            defaults={"net_eur": "2.00", "is_active": True})
        order.shipping_method = "dpd_locker"
        self.assertEqual(recompute_charged_parcels(order), 1)
        order.shipping_method = "dpd_courier"
        self.assertEqual(recompute_charged_parcels(order), 0)

    def test_replaced_split_item_keeps_parcel_charge(self):
        order = Order.objects.get(id=self._confirm_split().json()["order_id"])
        old = order.lines.get(sku="SKU-R")
        OrderLine.objects.create(
            order=order, sku="SKU-R2", name="Replacement", variant=self.remote_variant,
            offer=self.remote_offer, unit_net=old.unit_net, vat_rate=old.vat_rate, qty=1)
        self._remove_line_and_recalc(order, "SKU-R")
        self.assertEqual(order.shipping_net, Decimal("10.00"))

    def test_warehouse_reclassification_keeps_parcel_charge(self):
        from catalog.models import Warehouse
        order = Order.objects.get(id=self._confirm_split().json()["order_id"])
        Warehouse.objects.filter(code="sup_wh").update(kind="local")
        order.recalculate_totals()
        self.assertEqual(order.shipping_net, Decimal("10.00"))
