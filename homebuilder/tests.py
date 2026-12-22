from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings

from api.models import CurrencyRate, Shop, ShopConfig
from catalog.models import (
    Category,
    CategoryTranslation,
    InventoryItem,
    Product,
    ProductImage,
    ProductTranslation,
    TaxClass,
    TaxRate,
    Variant,
    Warehouse,
)
from homebuilder.models import (
    CategoryGridPinnedCategory,
    CategoryGridSection,
    HomePage,
    HomeSection,
    HomeSectionTranslation,
    ProductGridSection,
)


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True)
class HomeApiLocalizationAndGridTests(TestCase):
    def setUp(self):
        cache.clear()
        self.shop = Shop.objects.create(
            code="ifisher_pl_test",
            name="iFisher PL",
            primary_domain="ifisher.test",
            default_language_code="pl",
            default_country_code="PL",
            currency="PLN",
            is_active=True,
        )
        CurrencyRate.objects.update_or_create(
            currency="PLN",
            defaults={"rate": Decimal("4.250000"), "buffer_percent": Decimal("0.00")},
        )
        tax_class = TaxClass.objects.create(code="std_home", name="Standard")
        TaxRate.objects.create(tax_class=tax_class, country_code="PL", rate=Decimal("0.2300"), valid_from=date(2020, 1, 1))
        self.wh = Warehouse.objects.create(code="wh_home", name="Main", is_active=True)
        self.cat = Category.objects.create(name="Meškerykočiai", slug="meskerykociai", is_active=True)
        CategoryTranslation.objects.create(
            category=self.cat,
            language_code="pl",
            name="Wędki i akcesoria",
            slug="wedki-i-akcesoria",
        )
        self.prod = Product.objects.create(
            sku="HOME-1",
            name="Spiningas Test",
            slug="spiningas-test",
            category=self.cat,
            tax_class=tax_class,
            is_active=True,
        )
        ProductTranslation.objects.create(
            product=self.prod,
            language_code="pl",
            name="Wędka spinningowa Test",
            slug="wedka-spinningowa-test",
        )
        self.variant = Variant.objects.create(
            product=self.prod,
            sku="HOME-1-V1",
            name="Spiningas Test",
            price_eur=Decimal("100.00"),
            is_active=True,
        )
        InventoryItem.objects.create(
            variant=self.variant,
            warehouse=self.wh,
            qty_on_hand=5,
            qty_reserved=0,
        )
        ProductImage.objects.create(
            product=self.prod,
            image_url="https://cdn.example.test/home-1.webp",
            sort_order=0,
        )

        self.prod_no_img = Product.objects.create(
            sku="HOME-NOIMG",
            name="Prekė be nuotraukos",
            slug="preke-be-nuotraukos",
            category=self.cat,
            tax_class=tax_class,
            is_active=True,
        )
        v_no_img = Variant.objects.create(
            product=self.prod_no_img,
            sku="HOME-NOIMG-V1",
            name="Prekė be nuotraukos",
            price_eur=Decimal("50.00"),
            is_active=True,
        )
        InventoryItem.objects.create(
            variant=v_no_img,
            warehouse=self.wh,
            qty_on_hand=5,
            qty_reserved=0,
        )

        self.hp = HomePage.objects.create(shop=self.shop, code="home", is_active=True)
        s_cat = HomeSection.objects.create(home_page=self.hp, type="category_grid", sort_order=10, is_active=True)
        HomeSectionTranslation.objects.create(home_section=s_cat, language_code="pl", title="Popularne kategorie")
        cg = CategoryGridSection.objects.create(home_section=s_cat, limit=8)
        CategoryGridPinnedCategory.objects.create(category_grid=cg, category=self.cat, sort_order=10)

        s_prod = HomeSection.objects.create(home_page=self.hp, type="product_grid", sort_order=20, is_active=True)
        HomeSectionTranslation.objects.create(home_section=s_prod, language_code="pl", title="Bestsellery")
        ProductGridSection.objects.create(
            home_section=s_prod,
            limit=8,
            stock_policy=ProductGridSection.StockPolicy.HIDE_OOS,
            in_stock_only=True,
            sort="-created",
        )

    def test_home_product_grid_and_localized_category_grid_in_pln(self):
        with patch(
            "catalog.api.products._engine_browse",
            return_value=([self.prod_no_img.id, self.prod.id], 2),
        ) as mock_browse:
            res = self.client.get(
                "/api/v1/home",
                HTTP_HOST="ifisher.test",
                HTTP_ACCEPT_LANGUAGE="pl",
            )
        self.assertEqual(res.status_code, 200, res.content.decode())
        mock_browse.assert_called_once()
        self.assertIn("collection", mock_browse.call_args.kwargs)
        self.assertEqual(mock_browse.call_args.kwargs["shop_id"], self.shop.id)

        data = res.json()
        by_type = {s["type"]: s for s in data["sections"]}

        cat_items = by_type["category_grid"]["items"]
        self.assertEqual(len(cat_items), 1)
        self.assertEqual(cat_items[0]["name"], "Wędki i akcesoria")
        self.assertEqual(cat_items[0]["slug"], "wedki-i-akcesoria")

        prod_items = by_type["product_grid"]["items"]
        self.assertEqual(len(prod_items), 1)
        self.assertEqual(prod_items[0]["id"], self.prod.id)
        self.assertEqual(prod_items[0]["name"], "Wędka spinningowa Test")
        self.assertEqual(prod_items[0]["slug"], "wedka-spinningowa-test")
        self.assertEqual(prod_items[0]["price"]["currency"], "PLN")

    def test_home_product_grid_orm_fallback_excludes_products_without_images(self):
        with patch("catalog.api.products._engine_browse", return_value=None):
            res = self.client.get(
                "/api/v1/home",
                HTTP_HOST="ifisher.test",
                HTTP_ACCEPT_LANGUAGE="pl",
            )
        self.assertEqual(res.status_code, 200, res.content.decode())
        by_type = {s["type"]: s for s in res.json()["sections"]}
        prod_items = by_type["product_grid"]["items"]
        self.assertEqual([p["id"] for p in prod_items], [self.prod.id])

    def test_shop_config_exposes_logo_dark_url(self):
        ShopConfig.objects.create(
            shop=self.shop,
            site_name="iFisher",
            logo="shops/2026/12/ifisher-logo.svg",
            logo_dark="shops/2026/12/ifisher-logo-dark.svg",
        )
        res = self.client.get("/api/v1/shop/config", HTTP_HOST="ifisher.test")
        self.assertEqual(res.status_code, 200, res.content.decode())
        body = res.json()
        self.assertTrue(body["logo_url"].endswith("ifisher-logo.svg"))
        self.assertTrue(body["logo_dark_url"].endswith("ifisher-logo-dark.svg"))

    def test_dead_supplier_image_and_unsafe_svg_rejected(self):
        from django.core.exceptions import ValidationError
        from django.core.files.uploadedfile import SimpleUploadedFile
        from api.models import validate_safe_logo_file

        img = ProductImage.objects.create(
            product=self.prod_no_img,
            image_url="https://dead.example.test/404.jpg",
            ingest_status=ProductImage.INGEST_ERROR,
            ingest_error="HTTP Error 404: Not Found",
        )
        with patch("catalog.api.products._engine_browse", return_value=None):
            res = self.client.get(
                "/api/v1/home",
                HTTP_HOST="ifisher.test",
                HTTP_ACCEPT_LANGUAGE="pl",
            )
        self.assertEqual(res.status_code, 200, res.content.decode())
        by_type = {s["type"]: s for s in res.json()["sections"]}
        self.assertEqual([p["id"] for p in by_type["product_grid"]["items"]], [self.prod.id])

        # Transient/size-limit ingest error still renders via image_url -> must stay included.
        img.ingest_error = "Image exceeds max size limit"
        img.save(update_fields=["ingest_error"])
        cache.clear()
        with patch("catalog.api.products._engine_browse", return_value=None):
            res2 = self.client.get(
                "/api/v1/home",
                HTTP_HOST="ifisher.test",
                HTTP_ACCEPT_LANGUAGE="pl",
            )
        self.assertEqual(res2.status_code, 200, res2.content.decode())
        by_type2 = {s["type"]: s for s in res2.json()["sections"]}
        self.assertEqual(
            {p["id"] for p in by_type2["product_grid"]["items"]},
            {self.prod.id, self.prod_no_img.id},
        )

        bad_svg = SimpleUploadedFile("bad.svg", b'<svg><script>alert(1)</script></svg>', content_type="image/svg+xml")
        with self.assertRaises(ValidationError):
            validate_safe_logo_file(bad_svg)

        huge_svg = SimpleUploadedFile("huge.svg", b"<svg>" + b"a" * (512 * 1024) + b"</svg>", content_type="image/svg+xml")
        with self.assertRaises(ValidationError):
            validate_safe_logo_file(huge_svg)
