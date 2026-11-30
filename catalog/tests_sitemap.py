from django.core.cache import cache
from django.test import TestCase, override_settings

from api.models import Shop, ShopLanguage
from catalog.models import (
    Brand,
    BrandTranslation,
    Category,
    CategoryTranslation,
    Product,
    ProductTranslation,
    TaxClass,
)
from cms.models import CmsPage


@override_settings(
    ALLOWED_HOSTS=["*"],
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class CatalogSitemapTests(TestCase):
    def setUp(self):
        cache.clear()
        self.shop = Shop.objects.create(
            code="sm", name="Sitemap", primary_domain="sm.local", default_language_code="lt",
            default_country_code="LT", currency="EUR", is_active=True)
        ShopLanguage.objects.create(shop=self.shop, language_code="lt", is_active=True, is_default=True)
        ShopLanguage.objects.create(shop=self.shop, language_code="pl", is_active=True)
        tax, _ = TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        root = Category.objects.create(name="Ritės", slug="rites", is_active=True)
        self.child = Category.objects.create(name="Multiplikatorinės", slug="multiplikatorines", parent=root, is_active=True)
        Category.objects.create(name="Tuščia", slug="tuscia", is_active=True)
        CategoryTranslation.objects.create(category=root, language_code="pl", name="Kołowrotki", slug="kolowrotki")
        brand = Brand.objects.create(name="Shimano", slug="shimano", is_active=True)
        BrandTranslation.objects.create(brand=brand, language_code="pl", name="Shimano", slug="shimano-pl")
        Brand.objects.create(name="Be prekių", slug="be-prekiu", is_active=True)
        p = Product.objects.create(
            sku="SM-1", name="Ritė", slug="rite", tax_class=tax, category=self.child, brand=brand, is_active=True)
        ProductTranslation.objects.create(product=p, language_code="pl", name="Kołowrotek", slug="kolowrotek")
        Product.objects.create(
            sku="SM-2", name="Išjungta", slug="isjungta", tax_class=tax, category=self.child, is_active=False)

    def _get(self, path, **params):
        return self.client.get(path, params, HTTP_HOST="sm.local")

    def test_products_localized_and_active_only(self):
        lt = self._get("/api/v1/catalog/sitemap/products", language_code="lt").json()
        self.assertEqual([i["slug"] for i in lt["items"]], ["rite"])
        self.assertEqual((lt["page"], lt["pages"], lt["count"]), (1, 1, 1))
        self.assertIsNotNone(lt["items"][0]["updated_at"])
        pl = self._get("/api/v1/catalog/sitemap/products", language_code="pl").json()
        self.assertEqual([i["slug"] for i in pl["items"]], ["kolowrotek"])

    def test_categories_with_products_and_ancestors(self):
        lt = self._get("/api/v1/catalog/sitemap/categories", language_code="lt").json()
        self.assertEqual([i["slug"] for i in lt["items"]], ["rites", "multiplikatorines"])
        pl = self._get("/api/v1/catalog/sitemap/categories", language_code="pl").json()
        self.assertEqual([i["slug"] for i in pl["items"]], ["kolowrotki", "multiplikatorines"])

    def test_brands_with_products_only(self):
        pl = self._get("/api/v1/catalog/sitemap/brands", language_code="pl").json()
        self.assertEqual([i["slug"] for i in pl["items"]], ["shimano-pl"])

    def test_unknown_kind_and_page(self):
        self.assertEqual(self._get("/api/v1/catalog/sitemap/orders").status_code, 404)
        self.assertEqual(self._get("/api/v1/catalog/sitemap/products", page=2).status_code, 404)
        self.assertEqual(self._get("/api/v1/catalog/sitemap/brands", page=2).status_code, 404)

    def test_cms_pages_shop_and_global(self):
        other = Shop.objects.create(
            code="ot", name="Other", primary_domain="ot.local", default_language_code="lt",
            default_country_code="LT", currency="EUR", is_active=True)
        CmsPage.objects.get_or_create(slug="pristatymas", shop=None, defaults={"is_active": True})
        CmsPage.objects.create(slug="pristatymas", shop=self.shop, is_active=True)
        CmsPage.objects.create(slug="kontaktai-ot", shop=other, is_active=True)
        CmsPage.objects.create(slug="sena", is_active=False)
        slugs = [i["slug"] for i in self._get("/api/v1/cms/sitemap/pages").json()]
        self.assertEqual(slugs.count("pristatymas"), 1)
        self.assertNotIn("kontaktai-ot", slugs)
        self.assertNotIn("sena", slugs)
