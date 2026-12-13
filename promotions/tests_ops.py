from datetime import timedelta

from django.test import Client, TestCase
from django.utils import timezone

from accounts.jwt_utils import issue_access_token
from accounts.models import CustomerGroup, User
from catalog.models import Brand, Category
from promotions.models import (
    Coupon,
    PromoRule,
    PromoRuleCondition,
)

BASE = "/api/v1/ops/promotions"


class OpsPromotionsApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.staff = User.objects.create_user(email="promo-staff@example.com", password="x", is_staff=True)
        self.client.cookies["access_token"] = issue_access_token(user_id=self.staff.id)

    def _send(self, method, url, data=None):
        return getattr(self.client, method)(url, data or {}, content_type="application/json")

    def test_requires_staff(self):
        self.assertEqual(Client().get(f"{BASE}/coupons").status_code, 401)
        user = User.objects.create_user(email="plain@example.com", password="x")
        c = Client()
        c.cookies["access_token"] = issue_access_token(user_id=user.id)
        self.assertEqual(c.get(f"{BASE}/rules").status_code, 403)

    def test_coupon_crud_validation_and_status(self):
        r = self._send("post", f"{BASE}/coupons", {"code": " Ruduo 10 ", "percent_off": 10})
        self.assertEqual(r.status_code, 200, r.content)
        out = r.json()
        self.assertEqual(out["code"], "ruduo-10")
        self.assertEqual(out["status"], "active")
        cid = out["id"]

        self.assertEqual(self._send("post", f"{BASE}/coupons", {"code": "RUDUO-10", "percent_off": 5}).status_code, 400)
        self.assertEqual(self._send("post", f"{BASE}/coupons", {"code": "x", "percent_off": 5,
                                                                  "amount_off_net_eur": "3"}).status_code, 400)
        self.assertEqual(self._send("post", f"{BASE}/coupons", {"code": "y"}).status_code, 400)
        self.assertEqual(self._send("post", f"{BASE}/coupons", {"code": "z", "percent_off": 101}).status_code, 400)
        self.assertEqual(self._send("post", f"{BASE}/coupons", {"code": "a" * 41, "percent_off": 1}).status_code, 400)
        now = timezone.now()
        r = self._send("post", f"{BASE}/coupons", {"code": "bad", "percent_off": 5,
                                                   "start_at": now.isoformat(),
                                                   "end_at": (now - timedelta(days=1)).isoformat()})
        self.assertEqual(r.status_code, 400)

        # Nemokamas pristatymas be nuolaidos — leidžiama.
        r = self._send("post", f"{BASE}/coupons", {"code": "ship", "free_shipping": True})
        self.assertEqual(r.status_code, 200, r.content)

        # Perjungimas iš % į sumą; neperduoti laukai nesikeičia.
        r = self._send("patch", f"{BASE}/coupons/{cid}", {"amount_off_net_eur": "5.5", "percent_off": None})
        self.assertEqual(r.status_code, 200, r.content)
        out = r.json()
        self.assertIsNone(out["percent_off"])
        self.assertEqual(out["amount_off_net_eur"], "5.50")
        self.assertEqual(out["code"], "ruduo-10")

        r = self._send("patch", f"{BASE}/coupons/{cid}", {"usage_limit_total": 1})
        Coupon.objects.filter(id=cid).update(times_redeemed=1)
        out = self.client.get(f"{BASE}/coupons/{cid}").json()
        self.assertEqual(out["status"], "used_up")
        self.assertEqual(out["status_label"], "Išnaudota")

        Coupon.objects.create(code="future", percent_off=5, start_at=now + timedelta(days=2))
        Coupon.objects.create(code="old", percent_off=5, end_at=now - timedelta(days=2))
        Coupon.objects.create(code="off", percent_off=5, is_active=False)
        codes = lambda s: [c["code"] for c in self.client.get(f"{BASE}/coupons", {"status": s}).json()["results"]]
        self.assertEqual(codes("scheduled"), ["future"])
        self.assertEqual(codes("expired"), ["old"])
        self.assertEqual(codes("disabled"), ["off"])
        self.assertEqual(codes("used_up"), ["ruduo-10"])
        self.assertEqual(codes("active"), ["ship"])
        self.assertEqual(self.client.get(f"{BASE}/coupons", {"q": "fut"}).json()["total_count"], 1)

        # Panaudoto kupono kodo keisti ir ištrinti negalima.
        self.assertEqual(self._send("patch", f"{BASE}/coupons/{cid}", {"code": "kitas"}).status_code, 400)
        self.assertEqual(self.client.delete(f"{BASE}/coupons/{cid}").status_code, 409)
        future = Coupon.objects.get(code="future")
        self.assertEqual(self.client.delete(f"{BASE}/coupons/{future.id}").status_code, 204)
        self.assertFalse(Coupon.objects.filter(code="future").exists())

    def test_coupon_free_shipping_methods(self):
        from shipping.models import ShippingMethod

        m = ShippingMethod.objects.create(code="dpd-lt", name="DPD")
        c = Coupon.objects.create(code="legacy", free_shipping=True, free_shipping_methods_json=["x"])
        r = self._send("patch", f"{BASE}/coupons/{c.id}", {"free_shipping_method_ids": [m.id]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["free_shipping_method_ids"], [m.id])
        c.refresh_from_db()
        self.assertEqual(c.free_shipping_methods_json, [])
        self.assertEqual(self._send("patch", f"{BASE}/coupons/{c.id}",
                                    {"free_shipping_method_ids": [999999]}).status_code, 400)

    def test_rule_crud_with_conditions(self):
        cat = Category.objects.create(name="Ritės", slug="rites")
        brand = Brand.objects.create(name="Shimano", slug="shimano")
        group = CustomerGroup.objects.create(code="vip", name="VIP")
        payload = {
            "name": "Ritės -15%", "percent_off": 15, "priority": 5,
            "customer_group_ids": [group.id],
            "groups": [
                {"conditions": [{"kind": "category", "target_id": cat.id},
                                {"kind": "brand", "target_id": brand.id}]},
                {"conditions": []},
            ],
        }
        r = self._send("post", f"{BASE}/rules", payload)
        self.assertEqual(r.status_code, 200, r.content)
        out = r.json()
        self.assertEqual(out["status"], "active")
        self.assertEqual(out["customer_group_names"], ["VIP"])
        self.assertEqual(len(out["groups"]), 1)
        self.assertEqual([c["label"] for c in out["groups"][0]["conditions"]], ["Ritės", "Shimano"])
        self.assertEqual(out["groups"][0]["conditions"][1]["kind_label"], "Prekės ženklas")
        rid = out["id"]

        from promotions.services import find_best_promo_rule
        hit = find_best_promo_rule(channel="normal", category_id=cat.id, brand_id=brand.id, product_id=None,
                                   variant_id=None, customer_group_id=group.id)
        self.assertEqual(hit.id, rid)
        self.assertIsNone(find_best_promo_rule(channel="normal", category_id=cat.id, brand_id=None,
                                               product_id=None, variant_id=None, customer_group_id=group.id))

        r = self._send("patch", f"{BASE}/rules/{rid}", {"is_active": False})
        self.assertEqual(r.json()["status"], "disabled")
        self.assertEqual(len(r.json()["groups"]), 1)  # neperduotos sąlygos nesikeičia

        r = self._send("patch", f"{BASE}/rules/{rid}", {"groups": [{"conditions": [
            {"kind": "brand", "target_id": brand.id}]}]})
        self.assertEqual(PromoRuleCondition.objects.filter(group__promo_rule_id=rid).count(), 1)

        bad = [{"conditions": [{"kind": "brand", "target_id": 999999}]}]
        self.assertEqual(self._send("patch", f"{BASE}/rules/{rid}", {"groups": bad}).status_code, 400)
        bad = [{"conditions": [{"kind": "nope", "target_id": 1}]}]
        self.assertEqual(self._send("patch", f"{BASE}/rules/{rid}", {"groups": bad}).status_code, 400)
        self.assertEqual(self._send("post", f"{BASE}/rules", {"name": "x"}).status_code, 400)
        self.assertEqual(self._send("post", f"{BASE}/rules", {"percent_off": 5}).status_code, 400)

        self.assertEqual(self.client.get(f"{BASE}/rules", {"status": "disabled"}).json()["total_count"], 1)
        self.assertEqual(self.client.delete(f"{BASE}/rules/{rid}").status_code, 204)
        self.assertFalse(PromoRule.objects.filter(id=rid).exists())

    def test_legacy_scope_shown_and_replaced(self):
        brand = Brand.objects.create(name="Fox", slug="fox")
        rule = PromoRule.objects.create(name="Senas", percent_off=5, scope="brand", brand=brand)
        out = self.client.get(f"{BASE}/rules/{rule.id}").json()
        self.assertEqual(out["groups"][0]["conditions"][0]["label"], "Fox")
        r = self._send("patch", f"{BASE}/rules/{rule.id}", {"groups": []})
        self.assertEqual(r.status_code, 200)
        rule.refresh_from_db()
        self.assertEqual(rule.scope, "all")
        self.assertIsNone(rule.brand_id)
        self.assertEqual(r.json()["groups"], [])

    def test_patch_keeps_other_discount_and_legacy_shipping(self):
        from promotions.models import PromoRuleConditionGroup
        from shipping.models import ShippingMethod

        m = ShippingMethod.objects.create(code="omniva", name="Omniva")
        c = Coupon.objects.create(code="ship5", amount_off_net_eur="5.00", free_shipping=True,
                                  free_shipping_methods_json=["omniva"])
        out = self.client.get(f"{BASE}/coupons/{c.id}").json()
        self.assertEqual(out["free_shipping_method_ids"], [m.id])
        r = self._send("patch", f"{BASE}/coupons/{c.id}",
                       {"percent_off": None, "free_shipping_method_ids": out["free_shipping_method_ids"]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["amount_off_net_eur"], "5.00")
        c.refresh_from_db()
        self.assertTrue(c.is_free_shipping_for(shipping_method="omniva"))
        self.assertFalse(c.is_free_shipping_for(shipping_method="dpd"))
        r = self._send("patch", f"{BASE}/coupons/{c.id}", {"percent_off": 10})
        self.assertEqual((r.json()["percent_off"], r.json()["amount_off_net_eur"]), (10, None))

        brand = Brand.objects.create(name="Korda", slug="korda")
        rule = PromoRule.objects.create(name="Mix", amount_off_net_eur="3.00")
        g1 = PromoRuleConditionGroup.objects.create(promo_rule=rule, sort_order=0)
        PromoRuleCondition.objects.create(group=g1, kind="brand", brand=brand)
        PromoRuleConditionGroup.objects.create(promo_rule=rule, sort_order=1)
        out = self.client.get(f"{BASE}/rules/{rule.id}").json()
        self.assertEqual(out["groups"], [])  # tuščia grupė = visos prekės
        r = self._send("patch", f"{BASE}/rules/{rule.id}", {"percent_off": None})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["amount_off_net_eur"], "3.00")

    def test_delete_coupon_locks_row(self):
        c = Coupon.objects.create(code="del", percent_off=5)
        self.assertEqual(self.client.delete(f"{BASE}/coupons/{c.id}").status_code, 204)
        self.assertEqual(self.client.delete(f"{BASE}/coupons/{c.id}").status_code, 404)

    def test_lookups(self):
        CustomerGroup.objects.create(code="b2b", name="B2B")
        out = self.client.get(f"{BASE}/lookups").json()
        self.assertIn("B2B", [g["name"] for g in out["customer_groups"]])
        self.assertIn("shops", out)
