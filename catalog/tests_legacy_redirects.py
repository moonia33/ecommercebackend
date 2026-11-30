import csv
import tempfile

from django.core.management import call_command
from django.test import TestCase, override_settings

from api.models import Shop, ShopLanguage
from catalog.models import (
    Brand,
    Category,
    CategoryTranslation,
    LegacyRedirect,
    Product,
    ProductTranslation,
    TaxClass,
)

URL = "/api/v1/catalog/legacy-redirect"


@override_settings(
    ALLOWED_HOSTS=["*"],
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class LegacyRedirectTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(
            code="lr", name="LT", primary_domain="lr.local", default_language_code="lt",
            default_country_code="LT", currency="EUR", is_active=True)
        ShopLanguage.objects.create(shop=self.shop, language_code="lt", is_active=True, is_default=True)
        tax, _ = TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        self.cat = Category.objects.create(name="Ritės", slug="rites", is_active=True, import_code="12")
        CategoryTranslation.objects.create(category=self.cat, language_code="pl", name="Kołowrotki", slug="kolowrotki")
        self.brand = Brand.objects.create(name="Shimano", slug="shimano", is_active=True)
        self.product = Product.objects.create(
            sku="LR-1", name="Ritė", slug="rite-nauja", tax_class=tax, category=self.cat, brand=self.brand,
            is_active=True)
        ProductTranslation.objects.create(product=self.product, language_code="pl", name="Kołowrotek", slug="kolowrotek")
        self.off = Product.objects.create(
            sku="LR-2", name="Išjungta", slug="isjungta", tax_class=tax, category=self.cat, is_active=False)
        T = LegacyRedirect.TargetType
        LegacyRedirect.objects.create(
            old_path="/1605615/rite-sena", legacy_kind="product", legacy_id="1605615", language_code="lt",
            target_type=T.PRODUCT, product=self.product)
        LegacyRedirect.objects.create(
            old_path="/pl/1605615/kolowrotek-stary", legacy_kind="product", legacy_id="1605615",
            language_code="pl", target_type=T.PRODUCT, product=self.product)
        LegacyRedirect.objects.create(
            old_path="/777/isjungta-sena", legacy_kind="product", legacy_id="777", language_code="lt",
            target_type=T.PRODUCT, product=self.off)
        LegacyRedirect.objects.create(
            old_path="/ziemines-rites", legacy_kind="category", language_code="lt",
            target_type=T.CATEGORY, category=self.cat)
        LegacyRedirect.objects.create(
            old_path="/brand/shimano", legacy_kind="brand", language_code="lt", target_type=T.BRAND, brand=self.brand)
        LegacyRedirect.objects.create(
            old_path="/content/pristatymas", legacy_kind="cms", language_code="lt", target_type=T.CMS,
            target_slug="pristatymas")
        LegacyRedirect.objects.create(
            old_path="/perkamiausios-prekes", legacy_kind="meta", language_code="lt", target_type=T.PATH,
            target_path="/katalogas")

    def _get(self, path, query="", host="lr.local"):
        return self.client.get(URL, {"path": path, "query": query}, HTTP_HOST=host)

    def _loc(self, path, query="", host="lr.local"):
        r = self._get(path, query, host)
        self.assertEqual(r.status_code, 200, path)
        return r.json()["location"]

    def test_exact_paths_case_and_trailing_slash(self):
        self.assertEqual(self._loc("/1605615/rite-sena"), "/p/rite-nauja")
        from cms.models import CmsPage

        CmsPage.objects.create(shop=self.shop, slug="grazinimas", is_active=True)
        LegacyRedirect.objects.create(
            old_path="/de/content/ruckgabe", legacy_kind="cms", language_code="de",
            target_type=LegacyRedirect.TargetType.CMS, target_slug="grazinimas")
        self.assertEqual(self._loc("/de/content/ruckgabe"), "/info/grazinimas")
        self.assertEqual(self._loc("/1605615/Rite-Sena/"), "/p/rite-nauja")
        self.assertEqual(self._loc("/ziemines-rites"), "/k/rites")
        self.assertEqual(self._loc("/brand/shimano"), "/g/shimano")
        self.assertEqual(self._loc("/content/pristatymas"), "/info/pristatymas")
        self.assertEqual(self._loc("/perkamiausios-prekes"), "/katalogas")

    def test_product_id_patterns_and_query(self):
        self.assertEqual(self._loc("/1605615/kitas-slug"), "/p/rite-nauja")
        self.assertEqual(self._loc("/1605615"), "/p/rite-nauja")
        self.assertEqual(self._loc("/ritės/1605615-rite.html"), "/p/rite-nauja")
        self.assertEqual(self._loc("/index.php", "controller=product&id_product=1605615"), "/p/rite-nauja")

    def test_category_by_import_code(self):
        self.assertEqual(self._loc("/12-rites"), "/k/rites")
        self.assertEqual(self._loc("/index.php", "id_category=12&controller=category"), "/k/rites")

    def test_inactive_product_falls_back_to_category(self):
        self.assertEqual(self._loc("/777/isjungta-sena"), "/k/rites")

    def test_foreign_language_without_domain_goes_to_lt(self):
        self.assertEqual(self._loc("/pl/1605615/kolowrotek-stary"), "/p/rite-nauja")
        self.assertEqual(self._loc("/ru/1605615/kitas"), "/p/rite-nauja")

    def test_foreign_language_with_domain_is_absolute(self):
        Shop.objects.create(
            code="lrpl", name="PL", primary_domain="pl.lr.local", default_language_code="pl",
            default_country_code="PL", currency="EUR", is_active=True)
        r = self._get("/pl/1605615/kolowrotek-stary").json()
        self.assertEqual(r, {"location": "https://pl.lr.local/p/kolowrotek", "external": True,
                             "target_type": "product"})

    @override_settings(LANGUAGES=[("lt", "Lithuanian"), ("pl", "Polish"), ("en", "English"), ("lv", "Latvian")])
    def test_other_languages_go_to_en_domain(self):
        for code, lang, domain in (("lren", "en", "en.lr.local"), ("lrlv", "lv", "lv.lr.local")):
            Shop.objects.create(
                code=code, name=code, primary_domain=domain, default_language_code=lang,
                default_country_code="LT", currency="EUR", is_active=True)
        LegacyRedirect.objects.create(
            old_path="/lv/1605615/spole", legacy_kind="product", legacy_id="1605615",
            language_code="lv", target_type=LegacyRedirect.TargetType.PRODUCT, product=self.product)
        self.assertEqual(self._loc("/de/1605615/rolle"), "https://en.lr.local/p/rite-nauja")
        self.assertEqual(self._loc("/ru/1605615/kitas"), "https://en.lr.local/p/rite-nauja")
        self.assertEqual(self._loc("/lv/1605615/spole"), "https://lv.lr.local/p/rite-nauja")
        self.assertEqual(self._loc("/1605615/rite-sena"), "/p/rite-nauja")

    def test_legal_document_on_en_shop_is_cms_target(self):
        from legal.models import LegalDocument
        from legal.tests import make_version

        en = Shop.objects.create(
            code="lren", name="en", primary_domain="en.lr.local", default_language_code="en",
            default_country_code="LT", currency="EUR", is_active=True)
        make_version(LegalDocument.objects.create(shop=en, kind="terms", slug="terms-en"), "1")
        LegacyRedirect.objects.create(
            old_path="/de/content/agb", legacy_kind="cms", language_code="de",
            target_type=LegacyRedirect.TargetType.CMS, target_slug="terms-en")
        self.assertEqual(self._loc("/de/content/agb"), "https://en.lr.local/info/terms-en")

    def test_id_match_keeps_requested_language(self):
        Shop.objects.create(
            code="lrpl", name="PL", primary_domain="pl.lr.local", default_language_code="pl",
            default_country_code="LT", currency="EUR", is_active=True)
        LegacyRedirect.objects.create(
            old_path="?product=9&lang=pl", legacy_kind="product", legacy_id="9",
            language_code="pl", target_type=LegacyRedirect.TargetType.PRODUCT, product=self.product)
        self.assertEqual(self._loc("/index.php", "id_product=9"), "/p/rite-nauja")
        self.assertEqual(self._loc("/pl/index.php", "id_product=9"), "https://pl.lr.local/p/kolowrotek")

    def test_unknown_and_hits(self):
        self.assertEqual(self._get("/nera-tokio").status_code, 404)
        self.assertEqual(self._get("/999999/nera").status_code, 404)
        self.assertEqual(self._get("/p/rite-nauja").status_code, 404)
        self._loc("/brand/shimano")
        self.assertEqual(LegacyRedirect.objects.get(old_path="/brand/shimano").hits, 1)

    def test_import_command_replaces_and_reports(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["old_path", "language_code", "legacy_kind", "legacy_id", "target_type", "target"])
            w.writerow(["/en/1605615/reel", "en", "product", "1605615", "product", "LR-1"])
            w.writerow(["/en/winter-reels", "en", "category", "12", "category", "import:12"])
            w.writerow(["/en/brand/shimano", "en", "brand", "", "brand", "shimano"])
            w.writerow(["/en/1/missing", "en", "product", "1", "product", "NERA"])
            w.writerow(["/index.php?id_product=7&controller=product", "", "product", "7", "product", "LR-1"])
            w.writerow(["/index.php?controller=cms", "", "", "", "cms", "x"])
            w.writerow(["/pl/index.php?id_product=7&controller=product", "", "product", "7", "product", "LR-1"])
            path = fh.name
        call_command("import_legacy_redirects", path, "--shop", "lr")
        rows = LegacyRedirect.objects.filter(shop=self.shop)
        self.assertEqual(rows.count(), 5)
        self.assertEqual(rows.get(old_path="?product=7&lang=pl").language_code, "pl")
        self.assertFalse(rows.filter(old_path="/index.php").exists())
        self.assertEqual(rows.get(old_path="?product=7").product_id, self.product.id)
        self.assertEqual(self._loc("/index.php", "id_product=7&controller=product"), "/p/rite-nauja")
        self.assertEqual(rows.get(old_path="/en/winter-reels").category_id, self.cat.id)
        # pakartotinis importas idempotentiškas
        call_command("import_legacy_redirects", path, "--shop", "lr")
        self.assertEqual(LegacyRedirect.objects.filter(shop=self.shop).count(), 5)
        self.assertEqual(self._loc("/en/1605615/reel"), "/p/rite-nauja")
