import datetime
from unittest import mock

from django.test import TestCase, override_settings

from accounts.jwt_utils import issue_access_token
from accounts.models import User
from api.models import Shop, ShopLanguage
from catalog.models import (
    Brand,
    Product,
    ResponsiblePerson,
    SafetyTextTranslation,
    TaxClass,
    TaxRate,
    Variant,
)
from catalog.services.product_detail import build_product_detail_payload
from catalog.services.safety import (
    source_hash,
    target_languages,
    translate_missing_safety_texts,
)

HOOK = "WARNING: Sharp hooks. Keep away from children."


class SafetyBase(TestCase):
    def setUp(self):
        self.tax, _ = TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        TaxRate.objects.create(tax_class=self.tax, country_code="LT", rate="0.21",
                               valid_from=datetime.date(2020, 1, 1), is_active=True)
        self.rp = ResponsiblePerson.objects.create(
            name="Importer UAB", address="Gatvė 1, Vilnius", country_code="lt", email="info@imp.lt")
        self.brand = Brand.objects.create(
            name="Fox", slug="fox", manufacturer_name="Fox International Group Ltd",
            manufacturer_address="Fowler Rd, Hainault, IG6 3UT", manufacturer_country="gb",
            manufacturer_url="https://www.foxint.com", responsible_person=self.rp)
        self.product = Product.objects.create(
            sku="FX.1", name="Hook", slug="fx-1", tax_class=self.tax, is_active=True, brand=self.brand,
            additional_info={"gpsr": HOOK, "ingredients": "  "})
        Variant.objects.create(product=self.product, sku="FX.1-v", name="Hook", price_eur="5.00", is_active=True)

    def _payload(self, lang):
        return build_product_detail_payload(product=self.product, shop_id=None, country_code="LT",
                                            channel="normal", language_code=lang)


class ProductSafetyPayloadTests(SafetyBase):
    def test_manufacturer_person_and_translated_notice(self):
        SafetyTextTranslation.objects.create(source_hash=source_hash(HOOK), language_code="lt",
                                             text="ĮSPĖJIMAS: aštrūs kabliukai.")
        safety = self._payload("lt")["safety"]
        self.assertEqual(safety["manufacturer"]["name"], "Fox International Group Ltd")
        self.assertEqual(safety["manufacturer"]["country_code"], "GB")
        self.assertEqual(safety["responsible_person"]["name"], "Importer UAB")
        self.assertEqual(safety["responsible_person"]["country_code"], "LT")
        self.assertEqual(safety["notices"], [{"kind": "gpsr", "text": "ĮSPĖJIMAS: aštrūs kabliukai."}])

    def test_missing_translation_falls_back_to_source(self):
        safety = self._payload("pl")["safety"]
        self.assertEqual(safety["notices"][0]["text"], HOOK)

    def test_product_person_overrides_brand(self):
        other = ResponsiblePerson.objects.create(name="PL Sp. z o.o.", address="Warszawa", country_code="PL",
                                                 website="https://x.pl")
        self.product.responsible_person = other
        self.product.save()
        self.assertEqual(self._payload("pl")["safety"]["responsible_person"]["name"], "PL Sp. z o.o.")

    def test_no_data_is_null(self):
        self.brand.manufacturer_address = ""
        self.brand.manufacturer_url = ""
        self.brand.responsible_person = None
        self.brand.save()
        self.product.additional_info = {}
        self.product.save()
        self.assertIsNone(self._payload("lt")["safety"])


class SafetyTranslationTests(SafetyBase):
    def setUp(self):
        super().setUp()
        shop = Shop.objects.create(code="s-pl", name="PL", primary_domain="spl.local", default_language_code="pl",
                                   default_country_code="PL", currency="EUR", is_active=True)
        ShopLanguage.objects.create(shop=shop, language_code="pl", is_active=True, is_default=True)
        ShopLanguage.objects.create(shop=shop, language_code="en", is_active=True)
        off = Shop.objects.create(code="s-off", name="Off", primary_domain="soff.local", default_language_code="lv",
                                  default_country_code="LV", currency="EUR", is_active=False)
        ShopLanguage.objects.create(shop=off, language_code="lv", is_active=True, is_default=True)

    def test_target_languages_from_active_shops_without_en(self):
        langs = target_languages()
        self.assertIn("pl", langs)
        self.assertNotIn("en", langs)
        self.assertNotIn("lv", langs)

    @override_settings(OPENAI_API_KEY="test")
    def test_translates_missing_once(self):
        with mock.patch("catalog.services.translation._call_openai",
                        return_value={"text": "OSTRZEŻENIE: ostre haczyki. Chronić przed dziećmi."}) as call:
            res = translate_missing_safety_texts(languages=["pl", "lv"])
            self.assertEqual(res.translated, 2)
            self.assertEqual(call.call_count, 2)
            res = translate_missing_safety_texts(languages=["pl", "lv"])
            self.assertEqual((res.translated, call.call_count), (0, 2))

    @override_settings(OPENAI_API_KEY="test")
    def test_rejects_truncated_translation(self):
        with mock.patch("catalog.services.translation._call_openai", return_value={"text": "x"}):
            res = translate_missing_safety_texts(languages=["pl"])
        self.assertEqual(res.translated, 0)
        self.assertEqual(len(res.failed), 1)
        self.assertFalse(SafetyTextTranslation.objects.exists())

    def test_target_languages_include_shop_default_without_language_row(self):
        Shop.objects.create(code="s-lv", name="LV", primary_domain="slv.local", default_language_code="lv",
                            default_country_code="LV", currency="EUR", is_active=True)
        self.assertIn("lv", target_languages())

    @override_settings(OPENAI_API_KEY="test")
    def test_manual_translation_saved_during_run_is_kept(self):
        def staff_saves_first(*_a, **_k):
            SafetyTextTranslation.objects.create(source_hash=source_hash(HOOK), language_code="pl",
                                                 text="Ręczne", is_manual=True)
            return {"text": "OSTRZEŻENIE: ostre haczyki. Chronić przed dziećmi."}

        with mock.patch("catalog.services.translation._call_openai", side_effect=staff_saves_first):
            res = translate_missing_safety_texts(languages=["pl"])
        self.assertEqual(res.translated, 0)
        row = SafetyTextTranslation.objects.get(language_code="pl")
        self.assertEqual((row.text, row.is_manual), ("Ręczne", True))

    def test_responsible_person_clean_requires_eu_and_contact(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError) as ctx:
            ResponsiblePerson(name="UK Ltd", address="London", country_code="gb").full_clean()
        self.assertEqual(set(ctx.exception.message_dict), {"country_code", "email"})

    def test_dry_run(self):
        res = translate_missing_safety_texts(languages=["pl", "lt"], dry_run=True)
        self.assertEqual(res.translated, 2)
        self.assertFalse(SafetyTextTranslation.objects.exists())


class ComplianceOpsTests(SafetyBase):
    def setUp(self):
        super().setUp()
        staff = User.objects.create_user(email="gpsr-staff@example.com", password="x", is_staff=True)
        self.client.cookies["access_token"] = issue_access_token(user_id=staff.id)

    def test_requires_staff(self):
        self.client.cookies.pop("access_token")
        self.assertEqual(self.client.get("/api/v1/ops/catalog/manufacturers").status_code, 401)

    def test_manufacturers_missing_filter_and_patch(self):
        bare = Brand.objects.create(name="Shimano", slug="shimano", manufacturer_country="JP")
        Product.objects.create(sku="SH.1", name="Reel", slug="sh-1", tax_class=self.tax, is_active=True, brand=bare)
        rows = self.client.get("/api/v1/ops/catalog/manufacturers", {"missing": "true"}).json()
        self.assertEqual([r["name"] for r in rows], ["Shimano"])
        self.assertEqual(rows[0]["missing"], ["address", "contact", "responsible_person"])

        res = self.client.patch(f"/api/v1/ops/catalog/manufacturers/{bare.id}", {
            "manufacturer_name": "Shimano Inc.", "manufacturer_address": "Sakai, Osaka",
            "manufacturer_email": "info@shimano.com", "responsible_person_id": self.rp.id,
        }, content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["missing"], [])
        bad = self.client.patch(f"/api/v1/ops/catalog/manufacturers/{bare.id}", {"manufacturer_email": "nope"},
                                content_type="application/json")
        self.assertEqual(bad.status_code, 400)

    def test_responsible_person_must_be_in_eu(self):
        res = self.client.post("/api/v1/ops/catalog/responsible-persons", {
            "name": "UK Ltd", "address": "London", "country_code": "GB", "email": "a@b.uk",
        }, content_type="application/json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/v1/ops/catalog/responsible-persons", {
            "name": "LV SIA", "address": "Rīga", "country_code": "lv", "website": "sia.lv",
        }, content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["website"], "https://sia.lv")

    def test_safety_texts_manual_translation(self):
        h = source_hash(HOOK)
        rows = self.client.get("/api/v1/ops/catalog/safety-texts").json()
        self.assertEqual([(r["source_hash"], r["products_count"]) for r in rows], [(h, 1)])
        res = self.client.patch(f"/api/v1/ops/catalog/safety-texts/{h}", {
            "translations": [{"language_code": "lv", "text": "BRĪDINĀJUMS: asi āķi."}],
        }, content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        tr = SafetyTextTranslation.objects.get(source_hash=h, language_code="lv")
        self.assertTrue(tr.is_manual)
        self.client.patch(f"/api/v1/ops/catalog/safety-texts/{h}", {
            "translations": [{"language_code": "lv", "text": ""}],
        }, content_type="application/json")
        self.assertFalse(SafetyTextTranslation.objects.exists())
