from __future__ import annotations

import json

from django.test import TestCase

from catalog.models import (
    Category,
    InventoryItem,
    OptionValue,
    Product,
    ProductOptionType,
    TaxClass,
    Variant,
    VariantOptionValue,
    Warehouse,
)

from .models import ImportRun
from .services import create_run, execute_run


def _catalog_doc(items: list[dict], **kwargs) -> bytes:
    doc = {"format_version": 1, "source": "testsrc", "items": items}
    doc.update(kwargs)
    return json.dumps(doc).encode()


def _stock_doc(items: list[dict], warehouse_code: str = "main") -> bytes:
    return json.dumps(
        {"format_version": 1, "warehouse_code": warehouse_code, "items": items}
    ).encode()


class CatalogImportTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        Category.objects.get_or_create(slug="cat-a", defaults={"name": "Cat A"})
        Warehouse.objects.get_or_create(
            code="main", defaults={"name": "Main", "country_code": "LT"}
        )

    def _run(self, items, options=None, **kwargs):
        run = create_run(
            kind=ImportRun.Kind.CATALOG,
            payload_bytes=_catalog_doc(items, **kwargs),
            options=options or {},
        )
        return execute_run(run)

    def test_variant_offers_written(self):
        Warehouse.objects.get_or_create(
            code="albatros", defaults={"name": "Centrinis", "country_code": "LT"}
        )
        run = self._run([{
            "code": "off-p", "tax_class": "standard", "price_net": "15.00",
            "translations": {"lt": {"name": "P"}},
            "variants": [{
                "code": "off-v", "price_net": "15.00",
                "stock": {"albatros": 4},
                "offers": {"albatros": {"cost_net": "7.00", "discount_percent": 30}},
            }],
        }])
        self.assertEqual(run.status, ImportRun.Status.DONE, run.items.values_list("error", flat=True))
        inv = InventoryItem.objects.get(variant__sku="off-v", warehouse__code="albatros")
        self.assertEqual((inv.qty_on_hand, inv.offer_discount_percent), (4, 30))
        self.assertEqual(str(inv.cost_eur), "7.00")

    def test_product_with_variants(self):
        run = self._run([
            {
                "code": "xxxx",
                "product_group_code": "xxxx",
                "brand_code": "acme",
                "category": "cat-a",
                "tax_class": "standard",
                "price_net": "10.00",
                "translations": {"lt": {"name": "Preke A"}, "en": {"name": "Prod A"}},
                "variants": [
                    {"code": "xxxx-M", "product_group_code": "xxxx", "ean": "111",
                     "options": {"size": "m"}, "price_net": "10.00", "stock": {"main": 5}},
                    {"code": "xxxx-L", "product_group_code": "xxxx", "ean": "222",
                     "options": {"size": "l"}, "price_net": "12.50", "stock": {"main": 2}},
                ],
            }
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        product = Product.objects.get(sku="xxxx")
        self.assertEqual(product.product_group_code, "xxxx")
        self.assertEqual(product.import_source, "testsrc")
        self.assertEqual(product.category.slug, "cat-a")
        self.assertEqual(product.brand.slug, "acme")
        self.assertEqual(product.translations.get(language_code="en").name, "Prod A")

        variants = {v.sku: v for v in product.variants.all()}
        self.assertEqual(set(variants), {"xxxx-M", "xxxx-L"})
        self.assertEqual(variants["xxxx-M"].barcode, "111")
        self.assertEqual(variants["xxxx-M"].product_group_code, "xxxx")
        self.assertEqual(
            variants["xxxx-M"].option_values.get().option_value.code, "m"
        )
        self.assertEqual(
            InventoryItem.objects.get(variant=variants["xxxx-M"]).qty_on_hand, 5
        )

    def test_import_skips_unsupported_translation_language(self):
        run = self._run([
            {
                "code": "xxlang",
                "product_group_code": "xxlang",
                "category": "cat-a",
                "tax_class": "standard",
                "price_net": "5.00",
                "translations": {
                    "lt": {"name": "Preke"},
                    "fr": {"name": "Produit"},
                },
                "variants": [
                    {"code": "xxlang-1", "product_group_code": "xxlang",
                     "price_net": "5.00", "stock": {"main": 1}},
                ],
            }
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        product = Product.objects.get(sku="xxlang")
        self.assertFalse(
            product.translations.filter(language_code="fr").exists()
        )

    def test_variant_pack_fields_are_imported(self):
        run = self._run([
            {
                "code": "boxitem",
                "tax_class": "standard",
                "price_net": "10.00",
                "translations": {"lt": {"name": "Dežė"}},
                "variants": [
                    {
                        "code": "boxitem-1",
                        "price_net": "120.00",
                        "pack_unit": "pcs",
                        "pack_quantity": 6,
                        "trade_pack_qty": 60,
                        "pack_barcode": "5056212116980",
                        "sold_as_pack": True,
                        "pack_price": "120.00",
                        "pack_purchase_price": "84.00",
                    },
                ],
            }
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        v = Variant.objects.get(sku="boxitem-1")
        self.assertTrue(v.sold_as_pack)
        self.assertEqual(v.pack_unit, "pcs")
        self.assertEqual(v.pack_quantity, 6)
        self.assertEqual(v.trade_pack_qty, 60)
        self.assertEqual(v.pack_barcode, "5056212116980")
        self.assertEqual(str(v.pack_price_eur), "120.00")
        self.assertEqual(str(v.pack_purchase_price_eur), "84.00")

    def test_feature_names_and_labels_are_humanized(self):
        run = self._run([
            {
                "code": "chair",
                "tax_class": "standard",
                "price_net": "50.00",
                "translations": {"lt": {"name": "Kėdė"}},
                "features": [
                    {"code": "material_fabric", "value": "100-polyester"},
                    {"code": "cast-range", "value": "10-30"},
                ],
            }
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        product = Product.objects.get(sku="chair")
        rows = {
            r.feature.code: r.feature_value
            for r in product.feature_values.select_related(
                "feature", "feature_value"
            )
        }
        # Kodai normalizuojami ('_' -> '-'), slugai lieka 'value',
        # bet 'label'/'name' yra žmogui skaitomi.
        self.assertEqual(rows["material-fabric"].feature.name, "Material Fabric")
        self.assertEqual(rows["material-fabric"].label, "100 polyester")
        # Skaičius-skaičius brūkšnys išlieka (diapazonas).
        self.assertEqual(rows["cast-range"].label, "10-30")

    def test_feature_label_prefers_en_translation(self):
        run = self._run([
            {
                "code": "net",
                "tax_class": "standard",
                "price_net": "20.00",
                "translations": {"lt": {"name": "Graibštas"}},
                "features": [
                    {
                        "code": "length",
                        "value": "2-5-m",
                        "name_translations": {"en": "Handle Length"},
                        "value_translations": {"en": "2.5 m"},
                    }
                ],
            }
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        fv = Product.objects.get(sku="net").feature_values.get().feature_value
        self.assertEqual(fv.label, "2.5 m")
        self.assertEqual(fv.feature.name, "Handle Length")

    def test_feature_lt_translation_replaces_feed_text_not_curated(self):
        def item(name_tr, value_tr):
            return {
                "code": "lure", "tax_class": "standard", "price_net": "5.00",
                "translations": {"lt": {"name": "Vobleris"}},
                "features": [
                    {"code": "lure-buoyancy", "value": "sinking",
                     "name_translations": name_tr, "value_translations": value_tr},
                    {"code": "action", "value": "fast",
                     "name_translations": {"en": "Action", "lt": "Veikimas"},
                     "value_translations": {"en": "Fast", "lt": "Greitas", "pl": "Szybka"}},
                ],
            }

        self._run([item({"en": "Buoyancy"}, {"en": "Sinking"})])
        rows = {
            r.feature.code: r
            for r in Product.objects.get(sku="lure").feature_values.select_related(
                "feature", "feature_value"
            )
        }
        self.assertEqual(rows["action"].feature.name, "Veikimas")
        self.assertEqual(rows["action"].feature_value.label, "Greitas")
        self.assertEqual(
            rows["action"].feature_value.translations.get(language_code="pl").value, "Szybka"
        )
        buoyancy = rows["lure-buoyancy"]
        buoyancy.feature.name = "Masalo tipas"
        buoyancy.feature.save()
        self.assertEqual(buoyancy.feature_value.label, "Sinking")

        run = self._run([item({"en": "Buoyancy", "lt": "Plūdrumas"},
                              {"en": "Sinking", "lt": "Skęstantis"})])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        buoyancy.feature.refresh_from_db()
        buoyancy.feature_value.refresh_from_db()
        self.assertEqual(buoyancy.feature.name, "Masalo tipas")
        self.assertEqual(buoyancy.feature_value.label, "Skęstantis")

        # pataisytas feed'o lt vertimas pakeičia ankstesnį (automatinį) tekstą
        self._run([item({"en": "Buoyancy", "lt": "Plūdrumas"},
                         {"en": "Sinking", "lt": "Skęstantis masalas"})])
        buoyancy.feature_value.refresh_from_db()
        self.assertEqual(buoyancy.feature_value.label, "Skęstantis masalas")

        # kita prekė be lt vertimo (tik en / be vertimų) – lt tekstai lieka
        self._run([item({"en": "Buoyancy"}, {"en": "Sinking"})])
        self._run([item({}, {})])
        buoyancy.feature_value.refresh_from_db()
        buoyancy.feature_value.feature.refresh_from_db()
        self.assertEqual(buoyancy.feature_value.label, "Skęstantis masalas")

    def test_option_translations(self):
        def item():
            return {
                "code": "jig", "tax_class": "standard", "price_net": "5.00",
                "translations": {"lt": {"name": "Džigas"}},
                "option_labels": {"color": {"black": "Black"}, "rod-type": {"spin": "Spin"}},
                "option_label_translations": {
                    "color": {"black": {"lt": "Juoda", "pl": "Czarny"}},
                },
                "option_type_translations": {
                    "color": {"lt": "Spalva", "pl": "Kolor"},
                    "rod-type": {"lt": "Meškerės tipas"},
                },
                "variants": [{"code": "jig-b", "price_net": "5.00",
                              "options": {"color": "black", "rod-type": "spin"}}],
            }

        from catalog.models import OptionType

        OptionType.objects.create(code="rod-type", name="Tipas (admin)")
        run = self._run([item()])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        value = OptionValue.objects.get(option_type__code="color", code="black")
        self.assertEqual(value.label, "Juoda")
        self.assertEqual(value.translations.get(language_code="pl").label, "Czarny")
        self.assertEqual(value.option_type.name, "Spalva")
        self.assertEqual(value.option_type.translations.get(language_code="pl").name, "Kolor")
        self.assertEqual(OptionType.objects.get(code="rod-type").name, "Tipas (admin)")
        self.assertEqual(
            OptionValue.objects.get(option_type__code="rod-type", code="spin").label, "Spin"
        )
        self.assertEqual(self._run([item()]).status, ImportRun.Status.DONE)
        self.assertEqual(value.translations.count(), 2)

        # kita prekė su ta pačia reikšme, bet be vertimų – lt tekstas lieka
        plain = item()
        plain.update(code="jig2", option_label_translations={}, option_type_translations={})
        plain["variants"][0]["code"] = "jig2-b"
        self.assertEqual(self._run([plain]).status, ImportRun.Status.DONE)
        value.refresh_from_db()
        self.assertEqual(value.label, "Juoda")

    def test_variant_features_are_imported_per_variant(self):
        run = self._run([
            {
                "code": "rod",
                "tax_class": "standard",
                "price_net": "100.00",
                "translations": {"lt": {"name": "Meškerė"}},
                "features": [{"code": "material", "value": "carbon"}],
                "variants": [
                    {
                        "code": "rod-175",
                        "options": {"size": "1.75m"},
                        "price_net": "100.00",
                        "features": [{"code": "length", "value": "175cm"}],
                    },
                    {
                        "code": "rod-195",
                        "options": {"size": "1.95m"},
                        "price_net": "110.00",
                        "features": [{"code": "length", "value": "195cm"}],
                    },
                ],
            }
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        product = Product.objects.get(sku="rod")
        self.assertEqual(product.feature_values.get().feature.code, "material")
        variants = {v.sku: v for v in product.variants.all()}
        v175 = variants["rod-175"].feature_values.get()
        self.assertEqual(v175.feature.code, "length")
        self.assertEqual(v175.feature_value.value, "175cm")
        self.assertEqual(
            variants["rod-195"].feature_values.get().feature_value.value, "195cm"
        )

    def test_variant_images_are_attached_to_specific_variant(self):
        run = self._run([
            {
                "code": "shirt",
                "tax_class": "standard",
                "price_net": "15.00",
                "translations": {"lt": {"name": "Marškiniai"}},
                "images": [{"url": "https://cdn.x/shared.jpg", "sort_order": 0}],
                "variants": [
                    {"code": "shirt-red", "options": {"color": "red"},
                     "images": [{"url": "https://cdn.x/red.jpg", "sort_order": 1}]},
                    {"code": "shirt-blue", "options": {"color": "blue"},
                     "images": [{"url": "https://cdn.x/blue.jpg", "sort_order": 1}]},
                ],
            }
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        product = Product.objects.get(sku="shirt")
        variants = {v.sku: v for v in product.variants.all()}

        shared = product.images.get(image_url="https://cdn.x/shared.jpg")
        self.assertEqual(shared.variants.count(), 0)

        red_img = product.images.get(image_url="https://cdn.x/red.jpg")
        blue_img = product.images.get(image_url="https://cdn.x/blue.jpg")
        self.assertEqual(
            list(red_img.variants.values_list("id", flat=True)),
            [variants["shirt-red"].id],
        )
        self.assertEqual(
            list(blue_img.variants.values_list("id", flat=True)),
            [variants["shirt-blue"].id],
        )

    def test_product_without_variants_gets_default(self):
        run = self._run([
            {
                "code": "solo",
                "price_net": "7.00",
                "tax_class": "standard",
                "ean": "999",
                "translations": {"lt": {"name": "Solo"}},
                "stock": {"main": 3},
            }
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        variant = Variant.objects.get(sku="solo")
        self.assertEqual(variant.barcode, "999")
        self.assertEqual(InventoryItem.objects.get(variant=variant).qty_on_hand, 3)

    def test_unknown_category_is_item_error_not_run_failure(self):
        run = self._run([
            {"code": "bad", "price_net": "1.00", "tax_class": "standard",
             "category": "nope", "translations": {"lt": {"name": "Bad"}}},
            {"code": "good", "price_net": "1.00", "tax_class": "standard",
             "translations": {"lt": {"name": "Good"}}},
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE_WITH_ERRORS)
        self.assertEqual(run.failed_items, 1)
        self.assertEqual(run.ok_items, 1)
        self.assertFalse(Product.objects.filter(sku="bad").exists())
        self.assertTrue(Product.objects.filter(sku="good").exists())

    def test_missing_lt_name_is_item_error(self):
        run = self._run([
            {"code": "noname", "price_net": "1.00", "tax_class": "standard",
             "translations": {"en": {"name": "Only EN"}}},
        ])
        self.assertEqual(run.failed_items, 1)
        self.assertIn("translations.lt.name", run.items.first().error)

    def test_ean_conflict_is_item_error(self):
        Variant.objects.create(
            product=Product.objects.create(
                sku="other", name="Other", slug="other",
                tax_class=TaxClass.objects.get(code="standard"),
            ),
            sku="other-v", barcode="555", price_eur=1,
        )
        run = self._run([
            {"code": "dup", "price_net": "1.00", "tax_class": "standard",
             "translations": {"lt": {"name": "Dup"}},
             "variants": [{"code": "dup-v", "ean": "555"}]},
        ])
        self.assertEqual(run.failed_items, 1)
        self.assertIn("555", run.items.first().error)

    def test_upsert_is_idempotent(self):
        item = {"code": "upd", "price_net": "1.00", "tax_class": "standard",
                "translations": {"lt": {"name": "V1"}}}
        self._run([item])
        item["translations"]["lt"]["name"] = "V2"
        self._run([item])
        product = Product.objects.get(sku="upd")
        self.assertEqual(product.name, "V2")
        self.assertEqual(Product.objects.filter(sku="upd").count(), 1)
        self.assertEqual(Variant.objects.filter(sku="upd").count(), 1)

    def test_variant_reparents_on_regroup_and_emptied_product_deactivates(self):
        """Tie pats source: variantas gali persikelti į kitą produktą
        (supplier feed pergrupavimas); produktas be variantų – husk'as –
        deaktyvuojamas. Variant ID išlieka (order history saugus)."""
        self._run([
            {
                "code": "fam-a", "product_group_code": "fam-a",
                "category": "cat-a", "tax_class": "standard",
                "price_net": "1.00",
                "translations": {"lt": {"name": "Šeima A"}},
                "variants": [{"code": "fam-a-v1", "ean": "v1"}],
            },
            {
                "code": "fam-b", "product_group_code": "fam-b",
                "category": "cat-a", "tax_class": "standard",
                "price_net": "1.00",
                "translations": {"lt": {"name": "Šeima B"}},
                "variants": [{"code": "fam-b-v1", "ean": "v2"}],
            },
        ])
        # feed pergrupuoja: fam-b variantas persikelia į fam-a
        run = self._run([
            {
                "code": "fam-a", "product_group_code": "fam-a",
                "category": "cat-a", "tax_class": "standard",
                "price_net": "1.00",
                "translations": {"lt": {"name": "Šeima A"}},
                "variants": [
                    {"code": "fam-a-v1", "ean": "v1"},
                    {"code": "fam-b-v1", "ean": "v2"},
                ],
            },
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        fam_a = Product.objects.get(sku="fam-a")
        self.assertEqual(
            set(fam_a.variants.values_list("sku", flat=True)),
            {"fam-a-v1", "fam-b-v1"},
        )
        fam_b = Product.objects.get(sku="fam-b")
        self.assertFalse(fam_b.is_active)
        from catalog.localization import resolve_product_by_slug

        self.assertEqual(
            resolve_product_by_slug(slug=fam_b.slug, language_code="lt"), fam_a)

    def test_regroup_chain_redirects_to_current_holder(self):
        from catalog.localization import resolve_product_by_slug

        def fam(code, variants):
            return {
                "code": code, "product_group_code": code,
                "category": "cat-a", "tax_class": "standard", "price_net": "1.00",
                "translations": {"lt": {"name": f"Šeima {code}"}},
                "variants": [{"code": v, "ean": v} for v in variants],
            }

        self._run([fam("ch-a", ["ch-v1"]), fam("ch-b", ["ch-v2"]), fam("ch-c", ["ch-v3"])])
        # A -> B, B -> C: B lieka su A variantu, A nukreipiama į B
        self._run([fam("ch-b", ["ch-v1"]), fam("ch-c", ["ch-v3", "ch-v2"])])
        a, b = Product.objects.get(sku="ch-a"), Product.objects.get(sku="ch-b")
        self.assertFalse(a.is_active)
        self.assertTrue(b.is_active)
        self.assertEqual(resolve_product_by_slug(slug=a.slug, language_code="lt"), b)

    def test_same_file_returns_existing_run(self):
        payload = _catalog_doc([])
        r1 = create_run(kind=ImportRun.Kind.CATALOG, payload_bytes=payload)
        execute_run(r1)
        r2 = create_run(kind=ImportRun.Kind.CATALOG, payload_bytes=payload)
        self.assertEqual(r1.id, r2.id)

    def test_dry_run_does_not_swallow_real_apply_of_same_file(self):
        payload = _catalog_doc([])
        dry = create_run(
            kind=ImportRun.Kind.CATALOG, payload_bytes=payload, options={"dry_run": True}
        )
        execute_run(dry)
        real = create_run(
            kind=ImportRun.Kind.CATALOG, payload_bytes=payload, options={"dry_run": False}
        )
        self.assertNotEqual(dry.id, real.id)
        self.assertFalse(real.options.get("dry_run"))
        again = create_run(
            kind=ImportRun.Kind.CATALOG, payload_bytes=payload, options={"dry_run": True}
        )
        self.assertEqual(again.id, dry.id)

    def test_dry_run_writes_nothing(self):
        run = self._run(
            [{"code": "dry", "price_net": "1.00", "tax_class": "standard",
              "translations": {"lt": {"name": "Dry"}}}],
            options={"dry_run": True},
        )
        self.assertEqual(run.status, ImportRun.Status.DONE)
        self.assertEqual(run.items.first().status, "skipped")
        self.assertFalse(Product.objects.filter(sku="dry").exists())

    def test_is_part_moves_product_to_parts_category(self):
        run = self._run([
            {
                "code": "sp-1", "price_net": "3.00", "tax_class": "standard",
                "category": "cat-a", "is_part": True,
                "translations": {"lt": {"name": "Atsarginė spole"}},
            }
        ])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        product = Product.objects.get(sku="sp-1")
        self.assertTrue(product.is_part)
        self.assertEqual(product.category.slug, "atsargines-dalys")
        self.assertEqual(product.category.name, "Atsarginės dalys")
        self.assertEqual(product.category.list_template, "list")

        # Antras importas be is_part -> kategorija atstatoma į payload.
        self._run([
            {
                "code": "sp-1", "price_net": "3.00", "tax_class": "standard",
                "category": "cat-a",
                "translations": {"lt": {"name": "Atsarginė spole"}},
            }
        ])
        product.refresh_from_db()
        self.assertFalse(product.is_part)
        self.assertEqual(product.category.slug, "cat-a")

    def test_full_sync_deactivates_absent(self):
        self._run([
            {"code": "keep", "price_net": "1.00", "tax_class": "standard",
             "translations": {"lt": {"name": "Keep"}}},
        ])
        Product.objects.create(
            sku="stale", name="Stale", slug="stale", import_source="testsrc",
            tax_class=TaxClass.objects.get(code="standard"),
        )
        self._run(
            [{"code": "keep", "price_net": "1.00", "tax_class": "standard",
              "translations": {"lt": {"name": "Keep"}}}],
            mode="full_sync",
        )
        self.assertTrue(Product.objects.get(sku="keep").is_active)
        self.assertFalse(Product.objects.get(sku="stale").is_active)


class StockImportTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        tc, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"}
        )
        cls.warehouse, _ = Warehouse.objects.get_or_create(
            code="main", defaults={"name": "Main", "country_code": "LT"}
        )
        product = Product.objects.create(
            sku="p1", name="P1", slug="p1", tax_class=tc
        )
        cls.variant = Variant.objects.create(
            product=product, sku="p1-v", price_eur=10
        )

    def _run_stock(self, items, warehouse_code="main", options=None):
        run = create_run(
            kind=ImportRun.Kind.STOCK,
            payload_bytes=_stock_doc(items, warehouse_code),
            options=options or {},
        )
        return execute_run(run)

    def test_stock_import(self):
        run = self._run_stock([{"code": "p1-v", "qty": 7}])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        self.assertEqual(
            InventoryItem.objects.get(
                variant=self.variant, warehouse=self.warehouse
            ).qty_on_hand,
            7,
        )

    def test_stock_unknown_sku_and_negative_qty(self):
        run = self._run_stock([
            {"code": "missing", "qty": 1},
            {"code": "p1-v", "qty": -5},
            {"code": "p1-v", "qty": 4},
        ])
        self.assertEqual(run.failed_items, 2)
        self.assertEqual(run.ok_items, 1)

    def test_stock_offer_terms_set_and_cleared(self):
        run = self._run_stock([{
            "code": "p1-v", "qty": 3,
            "offer": {"price_net": "8.50", "cost_net": "5.00", "discount_percent": None},
        }])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        inv = InventoryItem.objects.get(variant=self.variant, warehouse=self.warehouse)
        self.assertEqual(str(inv.offer_price_override_eur), "8.50")
        self.assertEqual(str(inv.cost_eur), "5.00")
        self.assertIsNone(inv.offer_discount_percent)
        self._run_stock([{
            "code": "p1-v", "qty": 3,
            "offer": {"price_net": None, "cost_net": "4.00", "discount_percent": 30},
        }])
        inv.refresh_from_db()
        self.assertIsNone(inv.offer_price_override_eur)
        self.assertEqual(inv.offer_discount_percent, 30)
        # be "offer" sąlygos nekeičiamos
        self._run_stock([{"code": "p1-v", "qty": 1}])
        inv.refresh_from_db()
        self.assertEqual((inv.qty_on_hand, inv.offer_discount_percent), (1, 30))

    def test_stock_offer_invalid_discount(self):
        run = self._run_stock([
            {"code": "p1-v", "qty": 1, "offer": {"discount_percent": 150}},
        ])
        self.assertEqual(run.failed_items, 1)

    def test_variant_state_includes_offer(self):
        from .services import variant_state

        InventoryItem.objects.create(
            variant=self.variant, warehouse=self.warehouse, qty_on_hand=2,
            offer_discount_percent=20,
        )
        row = variant_state(["p1-v"], "main")[0]
        self.assertEqual(row["qty"], 2)
        self.assertEqual(row["offer"]["discount_percent"], 20)
        self.assertNotIn("offer", variant_state(["p1-v"])[0])

    def test_variant_state_api_keeps_offer(self):
        from .schemas import VariantStateOut
        from .services import variant_state

        InventoryItem.objects.create(
            variant=self.variant, warehouse=self.warehouse, qty_on_hand=2,
            offer_discount_percent=20,
        )
        out = VariantStateOut(**variant_state(["p1-v"], "main")[0]).dict()
        self.assertEqual(out["offer"]["discount_percent"], 20)
        InventoryItem.objects.all().delete()
        out = VariantStateOut(**variant_state(["p1-v"], "main")[0]).dict(exclude_unset=True)
        self.assertIn("offer", out)
        self.assertIsNone(out["offer"])
        out = VariantStateOut(**variant_state(["p1-v"])[0]).dict(exclude_unset=True)
        self.assertNotIn("offer", out)

    def test_stock_dry_run(self):
        InventoryItem.objects.create(
            variant=self.variant, warehouse=self.warehouse, qty_on_hand=2
        )
        run = self._run_stock(
            [{"code": "p1-v", "qty": 50}], options={"dry_run": True}
        )
        self.assertEqual(run.status, ImportRun.Status.DONE)
        self.assertEqual(
            InventoryItem.objects.get(variant=self.variant).qty_on_hand, 2
        )


from unittest.mock import MagicMock, patch

from catalog.models import ProductImage

from . import services as import_services


class SearchSyncTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        TaxClass.objects.get_or_create(code="standard", defaults={"name": "S"})
        Warehouse.objects.get_or_create(
            code="main", defaults={"name": "Main", "country_code": "LT"}
        )

    def _catalog_run(self, options=None):
        doc = _catalog_doc([{
            "code": "sync-p", "tax_class": "standard", "price_net": "1.00",
            "translations": {"lt": {"name": "P"}},
        }])
        return create_run(kind="catalog", payload_bytes=doc, options=options or {})

    def test_signal_sync_suppressed_during_execute_run(self):
        from search.signals import search_sync_suppressed

        seen = []
        real_apply = import_services._apply_product

        def spy(run, item, seen_ids, row):
            seen.append(search_sync_suppressed())
            return real_apply(run, item, seen_ids, row)

        with patch.object(import_services, "_apply_product", side_effect=spy):
            run = execute_run(self._catalog_run())
        self.assertEqual(run.status, ImportRun.Status.DONE)
        self.assertEqual(seen, [True])
        self.assertFalse(search_sync_suppressed())

    @patch("search.services.search_enabled", return_value=True)
    def test_schedule_search_sync_registers_on_commit(self, _enabled):
        with patch.object(
            import_services.transaction, "on_commit"
        ) as mock_on_commit:
            run = execute_run(self._catalog_run())
        self.assertEqual(run.status, ImportRun.Status.DONE)
        product = Product.objects.get(sku="sync-p")
        calls = _search_sync_calls(mock_on_commit)
        self.assertEqual(len(calls), 1)
        dispatch = calls[0][0][0]
        chunks = dispatch.__defaults__[0] if dispatch.__defaults__ else None
        self.assertEqual(chunks, [[product.id]])

    def test_catalog_run_schedules_safety_translation(self):
        with patch.object(import_services.transaction, "on_commit") as mock_on_commit:
            execute_run(self._catalog_run())
        scheduled = [c[0][0] for c in mock_on_commit.call_args_list]
        self.assertIn(import_services._enqueue_safety_translation, scheduled)
        with patch.object(import_services.transaction, "on_commit") as mock_on_commit:
            execute_run(self._catalog_run(options={"dry_run": True}))
        scheduled = [c[0][0] for c in mock_on_commit.call_args_list]
        self.assertNotIn(import_services._enqueue_safety_translation, scheduled)

    @patch("search.services.search_enabled", return_value=True)
    def test_no_search_sync_on_dry_run(self, _enabled):
        with patch.object(
            import_services.transaction, "on_commit"
        ) as mock_on_commit:
            run = execute_run(self._catalog_run(options={"dry_run": True}))
        self.assertEqual(run.status, ImportRun.Status.DONE)
        self.assertEqual(_search_sync_calls(mock_on_commit), [])


def _search_sync_calls(mock_on_commit):
    """on_commit kvietimai be facets warm ir saugos tekstų vertimo."""
    from catalog.services.facets_warm import _enqueue_warm

    other = (_enqueue_warm, import_services._enqueue_safety_translation)
    return [c for c in mock_on_commit.call_args_list if c[0][0] not in other]


class AsyncApplyTestCase(TestCase):
    def test_start_async_apply_starts_thread_when_eager(self):
        run = create_run(
            kind="catalog",
            payload_bytes=_catalog_doc([]),
        )
        with (
            patch.object(
                import_services.settings, "CELERY_TASK_ALWAYS_EAGER", True
            ),
            patch.object(import_services.threading, "Thread") as mock_thread,
        ):
            import_services._start_async_apply(run)
        mock_thread.assert_called_once()
        self.assertTrue(mock_thread.call_args.kwargs["daemon"])
        mock_thread.return_value.start.assert_called_once_with()
        self.assertEqual(run.status, ImportRun.Status.QUEUED)


class ImageIngestTestCase(TestCase):
    def setUp(self):
        TaxClass.objects.get_or_create(code="standard", defaults={"name": "S"})
        self.product = Product.objects.create(
            sku="img-p", name="Img P", slug="img-p", is_active=True,
            tax_class=TaxClass.objects.get(code="standard"),
        )

    def _fake_response(self, body: bytes, content_type: str = "image/jpeg"):
        resp = MagicMock()
        resp.headers = {"Content-Type": content_type, "Content-Length": str(len(body))}
        resp.read.side_effect = lambda n=-1: body[:n] if n >= 0 else body
        resp.__enter__ = lambda s: resp
        resp.__exit__ = lambda s, *a: False
        return resp

    def _run_import_with_image(self):
        run = _run = None
        doc = _catalog_doc([{
            "code": "img-p", "tax_class": "standard", "price_net": "5.00",
            "translations": {"lt": {"name": "Img"}},
            "images": [{"url": "https://cdn.x/pic.jpg"}],
        }])
        r = create_run(kind="catalog", payload_bytes=doc, file_name="t.json")
        execute_run(r)
        return r

    def test_import_marks_image_pending_ingest(self):
        self._run_import_with_image()
        img = ProductImage.objects.get(product=self.product)
        self.assertEqual(img.ingest_status, ProductImage.INGEST_PENDING)

    @patch("urllib.request.urlopen")
    def test_ingest_downloads_and_marks_done(self, mock_open):
        self._run_import_with_image()
        img = ProductImage.objects.get(product=self.product)
        mock_open.return_value = self._fake_response(b"\xff\xd8\xff" + b"x" * 5000)

        from catalog.tasks import ingest_product_image_task
        ingest_product_image_task(img.pk)

        img.refresh_from_db()
        self.assertEqual(img.ingest_status, ProductImage.INGEST_DONE)
        self.assertTrue(bool(img.image))
        self.assertEqual(img.ingest_error, "")
        img.image.delete(save=False)

    @patch("urllib.request.urlopen")
    def test_ingest_rejects_bad_content_type(self, mock_open):
        self._run_import_with_image()
        img = ProductImage.objects.get(product=self.product)
        mock_open.return_value = self._fake_response(b"<html>x" * 100, "text/html")

        from catalog.tasks import ingest_product_image_task
        ingest_product_image_task(img.pk)

        img.refresh_from_db()
        self.assertEqual(img.ingest_status, ProductImage.INGEST_ERROR)
        self.assertIn("content-type", img.ingest_error)
        self.assertFalse(bool(img.image))

    @patch("urllib.request.urlopen")
    def test_ingest_rejects_oversized(self, mock_open):
        self._run_import_with_image()
        img = ProductImage.objects.get(product=self.product)
        big = b"x" * (9 * 1024 * 1024)
        mock_open.return_value = self._fake_response(big)

        from catalog.tasks import ingest_product_image_task
        ingest_product_image_task(img.pk)

        img.refresh_from_db()
        self.assertEqual(img.ingest_status, ProductImage.INGEST_ERROR)
        self.assertIn("large", img.ingest_error)


class AttributeNormalizationImportTests(CatalogImportTestCase):
    """format_version=2: normalized numeric/datatype/unit fields persist."""

    def test_feature_numeric_fields_persist(self):
        run = self._run(
            [
                {
                    "code": "rod1",
                    "tax_class": "standard",
                    "price_net": "10.00",
                    "translations": {"lt": {"name": "Meškerė"}},
                    "features": [
                        {
                            "code": "line-strength",
                            "value": "9-07-kg",
                            "value_num": "9.07",
                            "unit": "kg",
                            "datatype": "number",
                            "value_translations": {"en": "9,07 kg (20 lb)"},
                        },
                        {
                            "code": "casting-weight",
                            "value": "10-40-g",
                            "value_num": "10",
                            "value_num_max": "40",
                            "unit": "g",
                            "datatype": "range",
                        },
                    ],
                    "variants": [
                        {
                            "code": "rod1-a",
                            "name": "2.70m / 10-40g",
                            "options": {"casting-weight": "10-40-g"},
                            "price_net": "10.00",
                        }
                    ],
                    "option_value_meta": {
                        "casting-weight": {
                            "10-40-g": {"num": "10", "num_max": "40", "unit": "g"}
                        }
                    },
                }
            ]
        )
        self.assertEqual(run.status, ImportRun.Status.DONE)
        product = Product.objects.get(sku="rod1")

        strength = product.feature_values.get(feature__code="line-strength")
        self.assertEqual(str(strength.feature_value.value_num), "9.0700")
        self.assertEqual(strength.feature_value.unit, "kg")
        self.assertEqual(strength.feature.datatype, "number")
        self.assertEqual(strength.feature.unit, "kg")

        cast = product.feature_values.get(feature__code="casting-weight")
        self.assertEqual(str(cast.feature_value.value_num), "10.0000")
        self.assertEqual(str(cast.feature_value.value_num_max), "40.0000")
        self.assertEqual(cast.feature.datatype, "range")

        variant = Variant.objects.get(sku="rod1-a")
        self.assertEqual(variant.name, "2.70m / 10-40g")
        opt_value = variant.option_values.get().option_value
        self.assertEqual(str(opt_value.value_num), "10.0000")
        self.assertEqual(str(opt_value.value_num_max), "40.0000")
        self.assertEqual(opt_value.unit, "g")
        self.assertEqual(opt_value.option_type.unit, "g")

    def test_empty_variant_name_keeps_existing(self):
        self._run(
            [
                {
                    "code": "rod2",
                    "tax_class": "standard",
                    "price_net": "10.00",
                    "translations": {"lt": {"name": "Meškerė"}},
                    "variants": [
                        {"code": "rod2-a", "name": "Old name", "price_net": "10.00"}
                    ],
                }
            ]
        )
        self.assertEqual(Variant.objects.get(sku="rod2-a").name, "Old name")
        self._run(
            [
                {
                    "code": "rod2",
                    "tax_class": "standard",
                    "price_net": "10.00",
                    "translations": {"lt": {"name": "Meškerė"}},
                    "variants": [{"code": "rod2-a", "name": "", "price_net": "10.00"}],
                }
            ]
        )
        self.assertEqual(Variant.objects.get(sku="rod2-a").name, "Old name")

    def test_v1_payload_still_accepted(self):
        run = self._run(
            [
                {
                    "code": "v1item",
                    "tax_class": "standard",
                    "price_net": "1.00",
                    "translations": {"lt": {"name": "V1"}},
                }
            ]
        )
        self.assertEqual(run.status, ImportRun.Status.DONE)


class OptionCleanupTests(CatalogImportTestCase):
    """Kai vėlesnis importas ateina be options (n -> 0) – senos eilutės
    ProductOptionType/VariantOptionValue valomos."""

    def _item(self, options):
        return {
            "code": "rodz",
            "tax_class": "standard",
            "price_net": "10.00",
            "translations": {"lt": {"name": "Meškerė"}},
            "variants": [
                {"code": "rodz-a", "options": options, "price_net": "10.00"}
            ],
        }

    def test_options_cleared_on_reimport(self):
        run = self._run([self._item({"casting-weight": "10-40-g"})])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        variant = Variant.objects.get(sku="rodz-a")
        self.assertEqual(variant.option_values.count(), 1)
        self.assertEqual(
            ProductOptionType.objects.filter(product=variant.product).count(), 1
        )
        self._run([self._item({})])
        variant.refresh_from_db()
        self.assertEqual(variant.option_values.count(), 0)
        self.assertEqual(
            ProductOptionType.objects.filter(product=variant.product).count(), 0
        )


class ProductSlugTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})

    def _run(self, items):
        run = create_run(
            kind=ImportRun.Kind.CATALOG,
            payload_bytes=_catalog_doc(items),
            options={},
        )
        return execute_run(run)

    def _item(self, lt_name, en_name="Spool Nexave 2500"):
        return {
            "code": "slug1", "price_net": "1.00", "tax_class": "standard",
            "translations": {
                "lt": {"name": lt_name, "slug": "ignored-feed-slug"},
                "en": {"name": en_name},
            },
        }

    def test_slug_follows_name_per_language_and_keeps_redirect(self):
        from catalog.localization import resolve_product_by_slug
        from catalog.models import ProductSlugRedirect

        self._run([self._item("Spool Nexave 2500")])
        product = Product.objects.get(sku="slug1")
        self.assertEqual(product.slug, "spool-nexave-2500")

        self._run([self._item("Atsarginis būgnelis Shimano Nexave 2500",
                              en_name="Shimano Nexave 2500 Spare Spool")])
        product.refresh_from_db()
        self.assertEqual(product.slug, "atsarginis-bugnelis-shimano-nexave-2500")
        en = product.translations.get(language_code="en")
        self.assertEqual(en.slug, "shimano-nexave-2500-spare-spool")
        self.assertTrue(ProductSlugRedirect.objects.filter(
            language_code="lt", slug="spool-nexave-2500", product=product).exists())
        self.assertTrue(ProductSlugRedirect.objects.filter(
            language_code="en", slug="spool-nexave-2500", product=product).exists())
        self.assertEqual(
            resolve_product_by_slug(slug="spool-nexave-2500", language_code="lt"), product)

        # Idempotent: tas pats pavadinimas slug'o nekeičia.
        self._run([self._item("Atsarginis būgnelis Shimano Nexave 2500",
                              en_name="Shimano Nexave 2500 Spare Spool")])
        product.refresh_from_db()
        self.assertEqual(product.slug, "atsarginis-bugnelis-shimano-nexave-2500")
        self.assertEqual(ProductSlugRedirect.objects.count(), 2)

    def test_suffixed_slug_is_kept_for_duplicate_names(self):
        for code in ("dup1", "dup2"):
            self._run([{"code": code, "price_net": "1.00", "tax_class": "standard",
                        "translations": {"lt": {"name": "Varžtas"}}}])
        slugs = {Product.objects.get(sku=c).slug for c in ("dup1", "dup2")}
        self.assertEqual(slugs, {"varztas", "varztas-2"})
        self._run([{"code": "dup2", "price_net": "1.00", "tax_class": "standard",
                    "translations": {"lt": {"name": "Varžtas"}}}])
        self.assertEqual(Product.objects.get(sku="dup2").slug, "varztas-2")

    def test_sync_product_slugs_command(self):
        from django.core.management import call_command

        from catalog.models import ProductSlugRedirect

        self._run([self._item("Atsarginis būgnelis")])
        Product.objects.filter(sku="slug1").update(slug="spool-old")
        call_command("sync_product_slugs", stdout=open("/dev/null", "w"))
        product = Product.objects.get(sku="slug1")
        self.assertEqual(product.slug, "atsarginis-bugnelis")
        self.assertTrue(ProductSlugRedirect.objects.filter(slug="spool-old").exists())


class PriceImportTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        tc, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"}
        )
        cls.warehouse, _ = Warehouse.objects.get_or_create(
            code="main", defaults={"name": "Main", "country_code": "LT"}
        )
        product = Product.objects.create(sku="pp1", name="PP1", slug="pp1", tax_class=tc)
        cls.variant = Variant.objects.create(product=product, sku="pp1-v", price_eur=10)

    def _run(self, items, options=None):
        run = create_run(
            kind=ImportRun.Kind.PRICE,
            payload_bytes=json.dumps({"format_version": 1, "items": items}).encode(),
            options=options or {},
        )
        return execute_run(run)

    def test_price_import_updates_price_and_cost(self):
        run = self._run([{"code": "pp1-v", "price_net": "12.50", "cost_net": "6"}])
        self.assertEqual(run.status, ImportRun.Status.DONE)
        self.variant.refresh_from_db()
        self.assertEqual(str(self.variant.price_eur), "12.50")
        self.assertEqual(str(self.variant.cost_eur), "6.00")

    def test_price_unknown_and_negative(self):
        run = self._run([
            {"code": "missing", "price_net": "1"},
            {"code": "pp1-v", "price_net": "-1"},
            {"code": "pp1-v", "price_net": "11"},
        ])
        self.assertEqual(run.failed_items, 2)
        self.assertEqual(run.ok_items, 1)

    def test_price_dry_run(self):
        self._run([{"code": "pp1-v", "price_net": "99"}], options={"dry_run": True})
        self.variant.refresh_from_db()
        self.assertEqual(str(self.variant.price_eur), "10.00")

    def test_variant_state(self):
        from .services import variant_state

        InventoryItem.objects.create(
            variant=self.variant, warehouse=self.warehouse, qty_on_hand=3
        )
        rows = variant_state(["pp1-v", "nope"], "main")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["qty"], 3)
        self.assertEqual(str(rows[0]["price_net"]), "10.00")
        self.assertFalse(rows[0]["sold_as_pack"])
        self.assertIsNone(variant_state(["pp1-v"])[0]["qty"])
        self.variant.sold_as_pack = True
        self.variant.save(update_fields=["sold_as_pack"])
        self.assertTrue(variant_state(["pp1-v"])[0]["sold_as_pack"])


class CategoryRefinementTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        cls.parent = Category.objects.create(name="Kvapai", slug="kvapai-ir-dipai")
        cls.child = Category.objects.create(name="Skysti", slug="skysti-kvapai", parent=cls.parent)
        cls.other = Category.objects.create(name="Kita", slug="kita")

    def _import(self, category):
        item = {
            "code": "cr1",
            "category": category,
            "price_net": "1",
            "translations": {"lt": {"name": "CR1"}},
        }
        return execute_run(create_run(kind=ImportRun.Kind.CATALOG, payload_bytes=_catalog_doc([item])))

    def test_keeps_more_specific_existing_category(self):
        self._import("skysti-kvapai")
        self._import("kvapai-ir-dipai")
        self.assertEqual(Product.objects.get(sku="cr1").category, self.child)

    def test_moves_to_unrelated_category(self):
        self._import("skysti-kvapai")
        self._import("kita")
        self.assertEqual(Product.objects.get(sku="cr1").category, self.other)


class ImportLanguagesApiTests(TestCase):
    def test_lists_active_languages_of_active_shops(self):
        from accounts.jwt_utils import issue_access_token
        from accounts.models import User
        from api.models import Shop, ShopLanguage

        lt = Shop.objects.create(code="lt_shop", name="LT", primary_domain="lt.example.com")
        pl = Shop.objects.create(code="pl_shop", name="PL", primary_domain="pl.example.com")
        off = Shop.objects.create(
            code="off_shop", name="Off", primary_domain="off.example.com", is_active=False)
        ShopLanguage.objects.create(shop=lt, language_code="lt", is_default=True)
        ShopLanguage.objects.create(shop=lt, language_code="en", is_active=False)
        ShopLanguage.objects.create(shop=pl, language_code="pl", is_default=True)
        ShopLanguage.objects.create(shop=pl, language_code="lt")
        ShopLanguage.objects.create(shop=off, language_code="lv", is_default=True)

        res = self.client.get("/api/v1/ops/imports/languages")
        self.assertEqual(res.status_code, 401)

        staff = User.objects.create_user(email="ops@example.com", password="x", is_staff=True)
        self.client.cookies["access_token"] = issue_access_token(user_id=staff.id)
        res = self.client.get("/api/v1/ops/imports/languages")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), [
            {"code": "lt", "shops": ["lt_shop", "pl_shop"]},
            {"code": "pl", "shops": ["pl_shop"]},
        ])
