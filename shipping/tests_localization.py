from __future__ import annotations

from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from api.models import Shop
from catalog.models import Category, InventoryItem, Product, TaxClass, TaxRate, Variant, Warehouse, WarehouseTranslation
from catalog.services.product_detail import build_product_detail_payload
from checkout.api.payment_options import _montonio_method_label
from checkout.models import FeeRule, FeeRuleTranslation
from checkout.statuses import get_status_label
from payments.models import PaymentMethod, PaymentMethodTranslation, ShopPaymentMethodPolicy
from shipping.models import ShippingMethod, ShippingMethodTranslation


@override_settings(SHOP_CONTEXT_ENABLED=False, SHOP_CONTEXT_STRICT=False)
class MultiLanguageStorefrontLocalizationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.tc, _ = TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        for cc, rate in (("LT", Decimal("0.21")), ("PL", Decimal("0.23")), ("LV", Decimal("0.21"))):
            TaxRate.objects.update_or_create(
                tax_class=self.tc,
                country_code=cc,
                valid_from=date(2020, 1, 1),
                defaults={"rate": rate},
            )
        self.dpd_courier, _ = ShippingMethod.objects.get_or_create(
            code="dpd_courier",
            defaults={"name": "DPD kurjeris", "carrier_code": "dpd", "is_active": True},
        )
        for lang, label in (
            ("pl", "Kurier DPD"),
            ("en", "DPD Courier"),
            ("lv", "DPD kurjers"),
        ):
            ShippingMethodTranslation.objects.update_or_create(
                shipping_method=self.dpd_courier,
                language_code=lang,
                defaults={"name": label},
            )

    def test_public_shipping_methods_localized(self):
        for lang, expected in (
            ("lt", "DPD kurjeris"),
            ("pl", "Kurier DPD"),
            ("en", "DPD Courier"),
            ("lv", "DPD kurjers"),
        ):
            res = self.client.get(
                "/api/v1/shipping/methods?country_code=PL",
                HTTP_ACCEPT_LANGUAGE=lang,
            )
            self.assertEqual(res.status_code, 200)
            by_code = {m["code"]: m["name"] for m in res.json()}
            self.assertEqual(by_code["dpd_courier"], expected)

    def test_checkout_shipping_methods_localized(self):
        from django.conf import settings
        from accounts.jwt_utils import issue_access_token

        User = get_user_model()
        user = User.objects.create_user(email="loc@example.com", password="pass12345!")
        token = issue_access_token(user_id=user.id)
        self.client.cookies[getattr(settings, "AUTH_COOKIE_ACCESS_NAME", "access_token")] = token

        for lang, expected in (
            ("lt", "DPD kurjeris"),
            ("pl", "Kurier DPD"),
            ("en", "DPD Courier"),
            ("lv", "DPD kurjers"),
        ):
            res = self.client.get(
                "/api/v1/checkout/shipping-methods?country_code=PL",
                HTTP_ACCEPT_LANGUAGE=lang,
            )
            self.assertEqual(res.status_code, 200)
            by_code = {m["code"]: m["name"] for m in res.json()}
            self.assertEqual(by_code["dpd_courier"], expected)

    def test_montonio_method_labels_localized(self):
        self.assertEqual(_montonio_method_label("cardPayments", "lt"), "Banko kortelė")
        self.assertEqual(_montonio_method_label("cardPayments", "pl"), "Karta płatnicza")
        self.assertEqual(_montonio_method_label("cardPayments", "en"), "Bank card")
        self.assertEqual(_montonio_method_label("cardPayments", "lv"), "Bankas karte")
        self.assertEqual(_montonio_method_label("blik", "pl"), "BLIK")
        self.assertEqual(_montonio_method_label("hirePurchase", "pl"), "Raty")

    def test_payment_method_translation_and_override_precedence(self):
        from django.conf import settings
        from accounts.jwt_utils import issue_access_token

        User = get_user_model()
        user = User.objects.create_user(email="payloc@example.com", password="pass12345!")
        token = issue_access_token(user_id=user.id)
        self.client.cookies[getattr(settings, "AUTH_COOKIE_ACCESS_NAME", "access_token")] = token

        pm, _ = PaymentMethod.objects.get_or_create(
            code="bank_transfer",
            defaults={"name": "Paprastas pavedimas", "kind": "offline", "provider": "bank_transfer", "is_active": True},
        )
        PaymentMethodTranslation.objects.update_or_create(
            payment_method=pm,
            language_code="pl",
            defaults={"name": "Przelew bankowy", "instructions": "Instrukcja PL"},
        )
        PaymentMethodTranslation.objects.update_or_create(
            payment_method=pm,
            language_code="lv",
            defaults={"name": "Bankas pārskaitījums"},
        )

        res_pl = self.client.get("/api/v1/checkout/payment-methods?country_code=PL", HTTP_ACCEPT_LANGUAGE="pl")
        self.assertEqual(res_pl.status_code, 200)
        by_code_pl = {m["code"]: m for m in res_pl.json()}
        self.assertEqual(by_code_pl["bank_transfer"]["name"], "Przelew bankowy")
        self.assertEqual(by_code_pl["bank_transfer"]["instructions"], "Instrukcja PL")

        res_lv = self.client.get("/api/v1/checkout/payment-methods?country_code=LV", HTTP_ACCEPT_LANGUAGE="lv")
        self.assertEqual(res_lv.status_code, 200)
        by_code_lv = {m["code"]: m for m in res_lv.json()}
        self.assertEqual(by_code_lv["bank_transfer"]["name"], "Bankas pārskaitījums")

    def test_warehouse_name_localized_on_pdp(self):
        cat = Category.objects.create(name="Cat", slug="cat-wh-loc")
        prod = Product.objects.create(
            name="Prod", slug="prod-wh-loc", sku="SKU-WH-LOC", category=cat, tax_class=self.tc
        )
        var = Variant.objects.create(product=prod, sku="SKU-WH-LOC-1", price_eur=Decimal("10.00"))
        wh, _ = Warehouse.objects.get_or_create(
            code="albatros",
            defaults={"name": "Centrinis sandėlis", "kind": "local", "country_code": "LT", "is_active": True},
        )
        WarehouseTranslation.objects.update_or_create(
            warehouse=wh, language_code="pl", defaults={"name": "Magazyn centralny"}
        )
        WarehouseTranslation.objects.update_or_create(
            warehouse=wh, language_code="lv", defaults={"name": "Centrālā noliktava"}
        )
        InventoryItem.objects.create(variant=var, warehouse=wh, qty_on_hand=5, qty_reserved=0)

        payload_pl = build_product_detail_payload(
            product=prod, shop_id=None, country_code="PL", channel="normal", language_code="pl"
        )
        local_pl = {row["code"]: row["name"] for row in payload_pl["variants"][0]["stock_lines"]}
        self.assertEqual(local_pl["albatros"], "Magazyn centralny")

        payload_lv = build_product_detail_payload(
            product=prod, shop_id=None, country_code="LV", channel="normal", language_code="lv"
        )
        local_lv = {row["code"]: row["name"] for row in payload_lv["variants"][0]["stock_lines"]}
        self.assertEqual(local_lv["albatros"], "Centrālā noliktava")

        payload_lt = build_product_detail_payload(
            product=prod, shop_id=None, country_code="LT", channel="normal", language_code="lt"
        )
        local_lt = {row["code"]: row["name"] for row in payload_lt["variants"][0]["stock_lines"]}
        self.assertEqual(local_lt["albatros"], "Centrinis sandėlis")

    def test_lv_status_labels_present(self):
        self.assertEqual(get_status_label("order_status", "pending", "lv"), "Gaida apmaksu")
        self.assertEqual(get_status_label("delivery_status", "in_transit", "lv"), "Sūtījums ceļā")
        self.assertEqual(get_status_label("payment_status", "paid", "lv"), "Apmaksāts")
        self.assertEqual(get_status_label("return_status", "pending", "lv"), "Gaida apstiprinājumu")
        self.assertEqual(get_status_label("payment_provider", "bank_transfer", "lv"), "Bankas pārskaitījums")

    def test_fee_rule_translation_model(self):
        rule = FeeRule.objects.create(code="packing_fee_test", name="Pakavimo mokestis", amount_net=Decimal("1.00"))
        tr = FeeRuleTranslation.objects.create(fee_rule=rule, language_code="pl", name="Opłata za pakowanie")
        self.assertEqual(str(tr), "packing_fee_test [pl]")

    @override_settings(SUPPORTED_LANGUAGE_CODES=["lt", "pl"])
    def test_disabled_language_existing_translation_clean_allowed(self):
        tr = ShippingMethodTranslation.objects.get(shipping_method=self.dpd_courier, language_code="lv")
        tr.full_clean()  # unchanged disabled language row must not block admin saves

    def test_payment_method_instructions_for_order_localized(self):
        pm, _ = PaymentMethod.objects.get_or_create(
            code="bank_transfer_loc_test",
            defaults={
                "name": "Paprastas pavedimas",
                "kind": "offline",
                "provider": "bank_transfer",
                "bank_account_beneficiary": "MB Zvejuba",
                "bank_account_iban": "LT123",
                "bank_account_purpose_template": "Order #{order_id}",
            },
        )
        PaymentMethodTranslation.objects.update_or_create(
            payment_method=pm,
            language_code="pl",
            defaults={"name": "Przelew", "instructions": "Przelej na konto dla #{order_id}"},
        )
        self.assertEqual(
            pm.instructions_for_order(order_id=42, language_code="pl"),
            "Przelej na konto dla #42",
        )
        en_text = pm.instructions_for_order(order_id=42, language_code="en")
        self.assertIn("Beneficiary: MB Zvejuba", en_text)
        self.assertIn("Payment reference: Order #42", en_text)

    def test_cart_items_localized_product_name_slug_and_variant(self):
        from catalog.models import Category, Product, ProductTranslation, TaxClass, TaxRate, Variant
        from checkout.api.shared import _serialize_cart_items
        from checkout.models import Cart, CartItem

        tc, _ = TaxClass.objects.get_or_create(code="std_cart_loc", defaults={"name": "Standard"})
        TaxRate.objects.update_or_create(
            tax_class=tc,
            country_code="PL",
            valid_from=date(2020, 1, 1),
            defaults={"rate": Decimal("0.23")},
        )
        cat, _ = Category.objects.get_or_create(slug="cat-cart-loc", defaults={"name": "Cat"})
        prod = Product.objects.create(
            sku="DELPHIN-LB",
            name="Apsauginė švino ir šėryklėlės tvirtinimo juosta Delphin LeadBARRIER",
            slug="apsaugine-juosta-delphin-leadbarrier",
            category=cat,
            tax_class=tc,
            is_active=True,
        )
        ProductTranslation.objects.create(
            product=prod,
            language_code="pl",
            name="Opaska ochronna Delphin LeadBARRIER",
            slug="delphin-leadbarrier",
        )
        ProductTranslation.objects.create(
            product=prod,
            language_code="lv",
            name="Aizsargjosla Delphin LeadBARRIER",
            slug="delphin-leadbarrier-lv",
        )
        variant = Variant.objects.create(
            product=prod,
            sku="DELPHIN-LB-1",
            name=prod.name,
            price_eur=Decimal("10.00"),
            is_active=True,
        )
        cart = Cart.objects.create(session_key="test-cart-loc")
        item = CartItem.objects.create(cart=cart, variant=variant, qty=1)

        out_pl, _, _ = _serialize_cart_items(
            items=[item], country_code="PL", language_code="pl"
        )
        self.assertEqual(out_pl[0].name, "Opaska ochronna Delphin LeadBARRIER")
        self.assertEqual(out_pl[0].product_slug, "delphin-leadbarrier")
        self.assertEqual(out_pl[0].variant_name, "")

        out_lv, _, _ = _serialize_cart_items(
            items=[item], country_code="PL", language_code="lv"
        )
        self.assertEqual(out_lv[0].name, "Aizsargjosla Delphin LeadBARRIER")
        self.assertEqual(out_lv[0].product_slug, "delphin-leadbarrier-lv")

        out_lt, _, _ = _serialize_cart_items(
            items=[item], country_code="PL", language_code="lt"
        )
        self.assertEqual(out_lt[0].name, prod.name)
        self.assertEqual(out_lt[0].product_slug, prod.slug)
