from __future__ import annotations

import datetime
import json
from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from api.models import Shop, ShopLanguage
from shipping.eligibility import parcel_for_items, unfit_reason
from shipping.models import ShippingMethod, ShippingRate, ShopShippingMethodPolicy


def _line(qty=1, w=0, l=0, wd=0, h=0, name="Prekė"):
    variant = SimpleNamespace(
        sku="S", weight_g=w, length_cm=l, width_cm=wd, height_cm=h,
        product=SimpleNamespace(name=name, is_gift_card=False))
    return SimpleNamespace(variant=variant, qty=qty)


def _locker(**kw):
    base = dict(name="Paštomatas", code="dpd_locker", max_weight_g=30000, max_length_cm=60,
                max_width_cm=40, max_height_cm=35, allow_unknown_size=True)
    base.update(kw)
    return SimpleNamespace(**base)


class UnfitReasonTests(SimpleTestCase):
    def test_weight_limit(self):
        self.assertEqual(unfit_reason(_locker(), parcel_for_items([_line(qty=3, w=10000)])), "")
        self.assertIn("30 kg", unfit_reason(_locker(), parcel_for_items([_line(qty=3, w=10001)])))

    def test_item_must_fit_in_any_orientation(self):
        self.assertEqual(unfit_reason(_locker(), parcel_for_items([_line(l=30, wd=55, h=10)])), "")
        self.assertIn("netelpa", unfit_reason(_locker(), parcel_for_items([_line(l=120, wd=10, h=10, name="Meškerė")])))

    def test_total_volume(self):
        self.assertIn("vieną siuntą", unfit_reason(_locker(), parcel_for_items([_line(qty=3, l=60, wd=40, h=15)])))

    def test_unknown_size_policy(self):
        parcel = parcel_for_items([_line()])
        self.assertEqual(unfit_reason(_locker(), parcel), "")
        self.assertIn("svoris", unfit_reason(_locker(allow_unknown_size=False), parcel))

    def test_no_limits(self):
        courier = _locker(max_weight_g=0, max_length_cm=0, max_width_cm=0, max_height_cm=0)
        self.assertEqual(unfit_reason(courier, parcel_for_items([_line(qty=10, w=50000, l=300, wd=10, h=10)])), "")


class ShippingLimitsCheckoutTests(TestCase):
    def setUp(self):
        from accounts.jwt_utils import issue_access_token
        from accounts.models import UserAddress
        from catalog.models import Brand, Category, InventoryItem, Product, TaxClass, TaxRate, Variant, Warehouse
        from checkout.models import Cart, CartItem

        self.shop = Shop.objects.create(
            code="s", name="S", primary_domain="ops.local", default_language_code="lt",
            default_country_code="LT", currency="EUR", is_active=True)
        ShopLanguage.objects.create(shop=self.shop, language_code="lt", is_active=True, is_default=True, sort_order=0)
        user = get_user_model().objects.create_user(email="ship@example.com", password="x")
        self.client.cookies["access_token"] = issue_access_token(user_id=user.id)
        self.addr = UserAddress.objects.create(
            user=user, full_name="Pirkėjas", line1="Gatvė 1", city="Vilnius", postal_code="01100", country_code="LT")
        tax, _ = TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        TaxRate.objects.create(tax_class=tax, country_code="LT", rate="0.21",
                               valid_from=datetime.date(2020, 1, 1), is_active=True)
        product = Product.objects.create(
            sku="P-S", name="Prekė", slug="preke-ship", tax_class=tax, is_active=True,
            brand=Brand.objects.create(name="B", slug="b-ship", is_active=True),
            category=Category.objects.create(name="C", slug="c-ship", is_active=True))
        self.variant = Variant.objects.create(
            product=product, sku="SKU-S", name="Vnt", price_eur="10.00", is_active=True, weight_g=12000)
        wh = Warehouse.objects.create(code="lt_wh", name="LT", kind="local", country_code="LT", is_active=True)
        InventoryItem.objects.create(variant=self.variant, warehouse=wh, qty_on_hand=10, qty_reserved=0)
        cart = Cart.objects.create(user=user, shop=self.shop)
        self.cart_item = CartItem.objects.create(cart=cart, variant=self.variant, qty=2)

        self.locker, _ = ShippingMethod.objects.update_or_create(
            code="dpd_locker",
            defaults={"name": "DPD paštomatas", "carrier_code": "dpd", "requires_pickup_point": True,
                      "is_active": True, "max_weight_g": 30000})
        self.courier, _ = ShippingMethod.objects.update_or_create(
            code="dpd_courier", defaults={"name": "DPD kurjeris", "carrier_code": "dpd", "is_active": True})
        for m, net in ((self.locker, "2.00"), (self.courier, "5.00")):
            ShippingRate.objects.update_or_create(
                method=m, country_code="LT", defaults={"net_eur": net, "is_active": True})
        self.locker_policy = ShopShippingMethodPolicy.objects.create(shop=self.shop, method=self.locker, country_code="LT")
        self.courier_policy = ShopShippingMethodPolicy.objects.create(shop=self.shop, method=self.courier, country_code="LT")

    def _methods(self):
        res = self.client.get("/api/v1/checkout/shipping-methods?country_code=LT", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content[:300])
        return {m["code"]: m for m in res.json()}

    def _preview(self, method):
        return self.client.post(
            "/api/v1/checkout/preview",
            data=json.dumps({"shipping_address_id": self.addr.id, "shipping_method": method}),
            content_type="application/json", HTTP_HOST="ops.local")

    def test_locker_hidden_and_rejected_when_cart_too_heavy(self):
        self.assertIn("dpd_locker", self._methods())
        self.cart_item.qty = 3
        self.cart_item.save()
        self.assertNotIn("dpd_locker", self._methods())
        res = self._preview("dpd_locker")
        self.assertEqual(res.status_code, 400)
        self.assertIn("30 kg", res.content.decode())

    def test_locker_excluded_category_and_descendants(self):
        from catalog.models import Category

        parent = Category.objects.create(name="Meškerės", slug="meskeres-x", is_active=True, locker_excluded=True)
        child = Category.objects.create(name="Spiningai", slug="spiningai-x", parent=parent, is_active=True)
        self.locker.max_length_cm, self.locker.max_width_cm, self.locker.max_height_cm = 61, 43, 36
        self.locker.save()
        self.assertIn("dpd_locker", self._methods())
        product = self.variant.product
        product.category = child
        product.save()
        methods = self._methods()
        self.assertNotIn("dpd_locker", methods)
        self.assertIn("dpd_courier", methods)
        self.assertIn("didelių gabaritų", self._preview("dpd_locker").json()["detail"])
        public = self.client.get("/api/v1/shipping/methods?country_code=LT&for_cart=true", HTTP_HOST="ops.local")
        self.assertEqual({m["code"] for m in public.json()}, {"dpd_courier"})
        pdp = self.client.get("/api/v1/shipping/methods?country_code=LT", HTTP_HOST="ops.local")
        self.assertIn("dpd_locker", {m["code"] for m in pdp.json()})

    def test_free_shipping_threshold_per_method(self):
        self.courier_policy.free_over_gross = Decimal("20.00")
        self.courier_policy.save()
        methods = self._methods()
        self.assertEqual(Decimal(str(methods["dpd_courier"]["price"]["gross"])), Decimal("0.00"))
        self.assertEqual(Decimal(str(methods["dpd_courier"]["free_over_gross"])), Decimal("20.00"))
        self.assertGreater(Decimal(str(methods["dpd_locker"]["price"]["gross"])), 0)
        self.assertIsNone(methods["dpd_locker"]["free_over_gross"])
        out = self._preview("dpd_courier").json()
        self.assertTrue(out["free_shipping"])
        self.assertEqual(Decimal(str(out["shipping_total"]["gross"])), Decimal("0.00"))

    def test_below_threshold_pays_shipping(self):
        self.courier_policy.free_over_gross = Decimal("100.00")
        self.courier_policy.save()
        out = self._preview("dpd_courier").json()
        self.assertFalse(out["free_shipping"])
        self.assertGreater(Decimal(str(out["shipping_total"]["gross"])), 0)
