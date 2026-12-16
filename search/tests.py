from __future__ import annotations

from decimal import Decimal
from unittest import mock

from django.test import Client, TestCase, override_settings

from api.models import Shop, ShopLanguage
from catalog.models import (
    Category,
    Feature,
    FeatureValue,
    InventoryItem,
    OptionType,
    OptionValue,
    Product,
    ProductFeatureValue,
    TaxClass,
    TaxRate,
    Variant,
    VariantOptionValue,
    Warehouse,
)
from search.services import (
    full_reindex,
    index_products,
    product_document,
    search_product_ids,
)


class FakeDocuments:
    def __init__(self, result=None, error=None, exported_ids=None):
        self.result = result or {"hits": []}
        self.error = error
        self.last_search_params = None
        self.imported_docs = None
        self.exported_ids = exported_ids
        self.delete_filters = []
        self.deleted_doc_ids = []

    def search(self, params):
        self.last_search_params = params
        if self.error:
            raise self.error
        return self.result

    def import_(self, docs, opts):
        self.imported_docs = list(docs)
        return [{"success": True} for _ in docs]

    def export(self, params):
        import json as _json

        ids = self.exported_ids
        if ids is None:
            ids = [d["id"] for d in (self.imported_docs or [])]
        return "\n".join(_json.dumps({"id": i}) for i in ids)

    def delete(self, params):
        self.delete_filters.append(params)
        return {"num_deleted": 0}

    def __getitem__(self, doc_id):
        store = self

        class _Handle:
            def delete(self):
                store.deleted_doc_ids.append(doc_id)

        return _Handle()


class _NamedResourceStore:
    """Mimics client.collections[c].{synonyms,overrides} API surface."""

    def __init__(self):
        self.items: dict[str, dict] = {}
        self.deleted: list[str] = []

    def retrieve(self):
        return {"items": list(self.items.values())}  # overridden per-use

    def upsert(self, item_id, body):
        self.items[item_id] = {"id": item_id, **body}
        return body

    def __getitem__(self, item_id):
        store = self

        class _Handle:
            def delete(self):
                store.items.pop(item_id, None)
                store.deleted.append(item_id)

        return _Handle()


class _SynonymsStore(_NamedResourceStore):
    def retrieve(self):
        return {"synonyms": list(self.items.values())}


class _OverridesStore(_NamedResourceStore):
    def retrieve(self):
        return {"overrides": list(self.items.values())}


class _Collections(dict):
    """Dict with the .create() method the real client exposes."""

    def create(self, schema):
        self[schema["name"]] = FakeCollection(FakeDocuments(), schema)


class FakeCollection:
    def __init__(self, documents, schema=None):
        self.documents = documents
        self.synonyms = _SynonymsStore()
        self.overrides = _OverridesStore()
        self.schema = schema
        self.deleted = False
        self.update_calls = []

    def retrieve(self):
        from search.services import SCHEMA

        return {"name": "products", "fields": (self.schema or SCHEMA)["fields"]}

    def update(self, body):
        """Additive field update (Typesense >= 0.24)."""
        from search.services import SCHEMA

        self.update_calls.append(body)
        base = list((self.schema or SCHEMA)["fields"])
        existing = {f["name"] for f in base}
        base += [f for f in body.get("fields", []) if f["name"] not in existing]
        self.schema = {"fields": base}
        return {}

    def delete(self):
        self.deleted = True


class FakeClient:
    def __init__(self, hits=None, error=None):
        self.documents = FakeDocuments(
            result={"hits": hits or []}, error=error)
        self.collections = _Collections()
        self.collections["products"] = FakeCollection(self.documents)


def _hits(*ids):
    return [{"document": {"id": str(i)}} for i in ids]


@override_settings(
    ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class SearchTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.shop = Shop.objects.create(
            code="srch", name="Search", primary_domain="srch.local",
            default_language_code="lt", default_country_code="LT",
            currency="EUR", is_active=True)
        ShopLanguage.objects.create(
            shop=self.shop, language_code="lt", is_active=True,
            is_default=True, sort_order=0)

        self.tax = TaxClass.objects.create(code="std-s", name="Std")
        import datetime
        TaxRate.objects.create(
            tax_class=self.tax, country_code="LT", rate="0.21",
            valid_from=datetime.date(2020, 1, 1), is_active=True)
        self.wh = Warehouse.objects.create(
            code="m", name="Main", country_code="LT",
            kind=Warehouse.Kind.LOCAL, is_active=True)

        self.parent_cat = Category.objects.create(
            name="Rods", slug="rods-s", is_active=True)
        self.cat = Category.objects.create(
            name="Carp rods", slug="carp-s", is_active=True)

        self.feature = Feature.objects.create(
            code="technique", name="Žūklės rūšis")
        self.fv = FeatureValue.objects.create(
            feature=self.feature, value="Karpiams")

    def _product(self, sku, name, *, category=None, stock=5):
        p = Product.objects.create(
            sku=sku, name=name, slug=f"s-{sku.lower()}",
            tax_class=self.tax, category=category, is_active=True)
        v = Variant.objects.create(
            product=p, sku=f"V-{sku}", name="v",
            price_eur="10.00", is_active=True)
        if stock:
            InventoryItem.objects.create(
                variant=v, warehouse=self.wh, qty_on_hand=stock)
        return p

    def test_document_fields(self):
        p = self._product("SLA-5500", "Meškerė SLA-5500",
                          category=self.cat)
        ProductFeatureValue.objects.create(
            product=p, feature=self.feature, feature_value=self.fv)

        doc = product_document(p)
        self.assertEqual(doc["id"], str(p.id))
        self.assertEqual(doc["shop_ids"], [self.shop.id])
        self.assertTrue(doc["vis_normal"])
        self.assertFalse(doc["vis_outlet"])
        self.assertEqual(doc["price_normal"], 10.0)
        self.assertIn("technique:Karpiams", doc["feature_facets"])
        self.assertIn("Meškerė", doc["search_text"])
        # diacritic-folded copy present for LT fallback
        self.assertIn("meskere", doc["search_text"].lower())

    def test_document_excludes_inactive_and_no_offer_visibility(self):
        p = self._product("X1", "Hidden", stock=0)
        doc = product_document(p)
        self.assertFalse(doc["vis_normal"])
        self.assertIsNone(doc["price_normal"])

        p.is_active = False
        p.save()
        self.assertIsNone(product_document(p))

    def test_document_sold_out_sort_price_keeps_offer_discount(self):
        p = self._product("X2", "Sold out", stock=0)
        InventoryItem.objects.create(
            variant=p.variants.get(), warehouse=self.wh, qty_on_hand=0,
            offer_discount_percent=50)
        doc = product_document(p)
        self.assertFalse(doc["vis_normal"])
        self.assertEqual(doc["stock_normal"], 0)
        self.assertEqual(doc["disc_normal"], 0)
        self.assertEqual(doc["price_normal"], 5.0)

    def test_search_ids_order_and_filters(self):
        client = FakeClient(hits=_hits(9, 3, 5))
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            ids = search_product_ids(
                q="meškerė", shop_id=self.shop.id, channel="normal")
        self.assertEqual(ids, [9, 3, 5])
        params = client.documents.last_search_params
        self.assertIn("shop_ids:=[" + str(self.shop.id) + "]", params["filter_by"])
        self.assertIn("vis_normal:=true", params["filter_by"])
        self.assertEqual(params["infix"], "fallback")

    def test_search_unavailable_returns_none(self):
        client = FakeClient(error=RuntimeError("down"))
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            self.assertIsNone(search_product_ids(
                q="x", shop_id=None, channel="normal"))

        with mock.patch(
            "search.services.get_client", return_value=None
        ):
            self.assertIsNone(search_product_ids(
                q="x", shop_id=None, channel="normal"))

    def test_products_endpoint_uses_engine_order(self):
        a = self._product("A1", "Zeta rod", category=self.cat)
        b = self._product("B1", "Alpha rod", category=self.cat)
        c = self._product("C1", "Unrelated", category=self.cat)

        client = FakeClient(hits=_hits(b.id, a.id))
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            res = self.client.get(
                "/api/v1/catalog/products?q=rod",
                HTTP_HOST="srch.local")
        self.assertEqual(res.status_code, 200)
        slugs = [p["slug"] for p in res.json()["items"]]
        self.assertEqual(slugs, [b.slug, a.slug])

    def test_products_endpoint_falls_back_to_orm(self):
        p = self._product("FB1", "Fallback meškerė", category=self.cat)
        client = FakeClient(error=RuntimeError("down"))
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            res = self.client.get(
                "/api/v1/catalog/products?q=fallback",
                HTTP_HOST="srch.local")
        self.assertEqual(res.status_code, 200)
        slugs = [x["slug"] for x in res.json()["items"]]
        self.assertIn(p.slug, slugs)

    def test_empty_hits_return_empty_list(self):
        self._product("ZZ", "Something", category=self.cat)
        client = FakeClient(hits=[])
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            res = self.client.get(
                "/api/v1/catalog/products?q=nomatch",
                HTTP_HOST="srch.local")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["items"], [])

    def test_full_reindex_imports_docs(self):
        self._product("R1", "Rod one", category=self.cat)
        self._product("R2", "Rod two", category=self.cat)
        client = FakeClient()
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            out = full_reindex()
        self.assertEqual(out["indexed"], 2)
        self.assertEqual(len(client.documents.imported_docs), 2)

    def test_full_reindex_imports_in_batches(self):
        self._product("R1", "Rod one", category=self.cat)
        self._product("R2", "Rod two", category=self.cat)
        client = FakeClient()
        from search import services

        with mock.patch(
            "search.services.get_client", return_value=client
        ), mock.patch("search.services.FULL_REINDEX_BATCH", 1), mock.patch(
            "search.services.index_products", wraps=services.index_products
        ) as idx:
            out = full_reindex()
        self.assertEqual(out["indexed"], 2)
        self.assertEqual(idx.call_count, 2)

    def test_full_reindex_purges_stale_docs(self):
        a = self._product("R1", "Rod one", category=self.cat)
        b = self._product("R2", "Rod two", category=self.cat)
        client = FakeClient()
        client.documents.exported_ids = [a.id, b.id, "9999", "8888"]
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            out = full_reindex()
        self.assertEqual(out["purged"], 2)
        self.assertEqual(len(client.documents.delete_filters), 1)
        filter_by = client.documents.delete_filters[0]["filter_by"]
        self.assertIn("9999", filter_by)
        self.assertIn("8888", filter_by)
        self.assertNotIn(str(a.id), filter_by)

    def test_document_includes_numeric_fields(self):
        feat = Feature.objects.create(
            code="line-diameter", name="LD", datatype="number", unit="mm")
        fv = FeatureValue.objects.create(
            feature=feat, value="0.26", value_num=Decimal("0.26"))
        feat_rng = Feature.objects.create(
            code="weight", name="W", datatype="range", unit="g")
        fv_rng = FeatureValue.objects.create(
            feature=feat_rng, value="10-40",
            value_num=Decimal("10"), value_num_max=Decimal("40"))
        p = self._product("NR-1", "Numeric", category=self.cat)
        ProductFeatureValue.objects.create(
            product=p, feature=feat, feature_value=fv)
        ProductFeatureValue.objects.create(
            product=p, feature=feat_rng, feature_value=fv_rng)

        doc = product_document(p)
        self.assertEqual(doc["num_line_diameter"], [0.26])
        # Range values contribute both endpoints to the float[] field.
        self.assertEqual(sorted(doc["num_weight"]), [10.0, 40.0])

    def test_document_indexes_variant_option_numeric_values(self):
        ot = OptionType.objects.create(
            code="spool", name="Spool", datatype="number")
        ov = OptionValue.objects.create(
            option_type=ot, code="2500", label="2500",
            value_num=Decimal("2500"))
        p = self._product("OV-1", "Reel", category=self.cat)
        VariantOptionValue.objects.create(
            variant=p.variants.first(), option_type=ot, option_value=ov)

        doc = product_document(p)
        self.assertEqual(doc["num_spool"], [2500.0])

    def test_non_numeric_datatype_not_indexed(self):
        feat = Feature.objects.create(code="shade", name="Shade")
        fv = FeatureValue.objects.create(
            feature=feat, value="0.26", value_num=Decimal("0.26"))
        p = self._product("NN-1", "Texty", category=self.cat)
        ProductFeatureValue.objects.create(
            product=p, feature=feat, feature_value=fv)
        doc = product_document(p)
        self.assertNotIn("num_shade", doc)

    def test_search_range_clause_translation(self):
        Feature.objects.create(
            code="line-diameter", name="LD", datatype="number")
        client = FakeClient(hits=_hits(1))
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            ids = search_product_ids(
                q="x", shop_id=None, channel="normal",
                ranges=[("line-diameter", Decimal("0.2"), Decimal("0.3"))])
        self.assertEqual(ids, [1])
        fb = client.documents.last_search_params["filter_by"]
        self.assertIn("num_line_diameter:[0.2..0.3]", fb)

    def test_search_range_open_bounds(self):
        Feature.objects.create(code="weight", name="W", datatype="range")
        client = FakeClient(hits=_hits(1))
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            search_product_ids(
                q="x", shop_id=None, channel="normal",
                ranges=[("weight", Decimal("20"), None),
                        ("weight", None, Decimal("50"))])
        fb = client.documents.last_search_params["filter_by"]
        self.assertIn("num_weight:>=20", fb)
        self.assertIn("num_weight:<=50", fb)

    def test_search_range_skips_non_numeric_code(self):
        Feature.objects.create(code="shade", name="Shade")  # datatype=text
        client = FakeClient(hits=_hits(1))
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            search_product_ids(
                q="x", shop_id=None, channel="normal",
                ranges=[("shade", Decimal("1"), Decimal("2"))])
        fb = client.documents.last_search_params["filter_by"]
        self.assertNotIn("num_shade", fb)

    def test_ensure_collection_adds_numeric_fields_via_update(self):
        Feature.objects.create(
            code="line-diameter", name="LD", datatype="number")
        p = self._product("NU-1", "Num", category=self.cat)
        client = FakeClient()
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            index_products([p.id])
        coll = client.collections["products"]
        # Additive drift -> update endpoint, not delete+recreate.
        self.assertFalse(coll.deleted)
        self.assertTrue(coll.update_calls)
        names = [f["name"] for f in coll.update_calls[0]["fields"]]
        self.assertIn("num_line_diameter", names)

    def test_ensure_collection_keeps_index_when_update_fails(self):
        from search.services import SCHEMA, ensure_collection

        client = FakeClient()
        coll = client.collections["products"]
        coll.schema = {
            "fields": [f for f in SCHEMA["fields"] if f["name"] != "badges"]
        }
        with mock.patch(
            "search.services.get_client", return_value=client
        ), mock.patch.object(
            coll, "update", side_effect=TimeoutError("read timeout")
        ):
            self.assertFalse(ensure_collection())
        # Timed-out alter must not drop the live index.
        self.assertFalse(coll.deleted)

    def test_index_products_deletes_inactive_and_missing(self):
        from search.services import index_products

        p = self._product("R3", "Rod three", category=self.cat)
        p.is_active = False
        p.save()
        missing_id = p.id + 9999
        client = FakeClient()
        with mock.patch(
            "search.services.get_client", return_value=client
        ):
            index_products([p.id, missing_id])
        self.assertEqual(
            sorted(client.documents.deleted_doc_ids),
            sorted([str(p.id), str(missing_id)]),
        )
        self.assertFalse(client.documents.imported_docs)


@override_settings(ALLOWED_HOSTS=["*"])
class CurationSyncTests(TestCase):
    def setUp(self):
        self.client = FakeClient()
        self._patcher = mock.patch(
            "search.services.get_client", return_value=self.client)
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()

    def _product(self, sku):
        tax, _ = TaxClass.objects.get_or_create(code="t", name="T")
        return Product.objects.create(
            sku=sku, name=sku, slug=f"c-{sku.lower()}",
            tax_class=tax, is_active=True)

    def test_synonym_upsert_and_cleanup(self):
        from search.models import SearchSynonym
        from search.services import sync_synonyms

        syn = SearchSynonym.objects.create(
            name="rods", terms="meškerė, spiningas, meškere")
        coll = self.client.collections["products"]
        coll.synonyms.items["syn-999"] = {"id": "syn-999"}
        coll.synonyms.items["ext-1"] = {"id": "ext-1"}  # unmanaged: keep

        out = sync_synonyms()
        self.assertEqual(out["synced"], 1)
        self.assertIn(f"syn-{syn.id}", coll.synonyms.items)
        self.assertNotIn("syn-999", coll.synonyms.items)
        self.assertIn("ext-1", coll.synonyms.items)

    def test_synonym_root_becomes_multiway_member(self):
        from search.models import SearchSynonym
        from search.services import sync_synonyms

        syn = SearchSynonym.objects.create(
            name="rooted", root="meškerė", terms="feederis, pickeris")
        sync_synonyms()
        body = self.client.collections["products"].synonyms.items[
            f"syn-{syn.id}"]
        # Root is pushed as a multi-way member — Typesense `root` synonyms
        # only remap at index time and would not expand queries.
        self.assertNotIn("root", body)
        self.assertEqual(body["synonyms"], ["feederis", "pickeris", "meškerė"])

    def test_override_pins_and_excludes(self):
        from search.models import (
            SearchOverride, SearchOverrideExclude, SearchOverridePin)
        from search.services import sync_overrides

        a = self._product("PA"); b = self._product("PB")
        o = SearchOverride.objects.create(
            name="sale", query="meškerė", match="exact")
        SearchOverridePin.objects.create(override=o, product=a, position=1)
        SearchOverrideExclude.objects.create(override=o, product=b)

        out = sync_overrides()
        self.assertEqual(out["synced"], 1)
        body = self.client.collections["products"].overrides.items[
            f"ovr-{o.id}"]
        self.assertEqual(body["rule"], {"q": "meškerė", "match": "exact"})
        self.assertEqual(
            body["includes"], [{"id": str(a.id), "position": 1}])
        self.assertEqual(
            body["excludes"], [{"id": str(b.id)}])

    def test_expired_override_not_pushed(self):
        from datetime import timedelta
        from django.utils import timezone as tz
        from search.models import SearchOverride, SearchOverridePin
        from search.services import sync_overrides

        a = self._product("PE")
        o = SearchOverride.objects.create(
            name="old", query="x", ends_at=tz.now() - timedelta(days=1))
        SearchOverridePin.objects.create(override=o, product=a, position=1)

        out = sync_overrides()
        self.assertEqual(out["synced"], 0)
        self.assertEqual(
            self.client.collections["products"].overrides.items, {})

    def test_inactive_synonym_removed_from_engine(self):
        from search.models import SearchSynonym
        from search.services import sync_synonyms

        syn = SearchSynonym.objects.create(name="s1", terms="a, b")
        sync_synonyms()
        self.assertIn(
            f"syn-{syn.id}",
            self.client.collections["products"].synonyms.items)

        syn.is_active = False
        syn.save()
        sync_synonyms()
        self.assertNotIn(
            f"syn-{syn.id}",
            self.client.collections["products"].synonyms.items)


class MultilingualSearchDocumentTests(TestCase):
    def test_product_document_includes_translations_and_folds_polish_diacritics(self):
        from catalog.models import (
            CategoryTranslation,
            FeatureValueTranslation,
            ProductTranslation,
        )

        parent = Category.objects.create(name="Žvejyba", slug="zvejyba-ml")
        CategoryTranslation.objects.create(
            category=parent, language_code="pl", name="Wędkarstwo", slug="wedkarstwo-ml"
        )
        cat = Category.objects.create(name="Ritės", slug="rites-ml", parent=parent)
        CategoryTranslation.objects.create(
            category=cat, language_code="pl", name="Kołowrotki", slug="kolowrotki-ml"
        )

        feat = Feature.objects.create(code="rod_type_ml", name="Tipas", is_active=True)
        fv = FeatureValue.objects.create(feature=feat, value="Spiningavimas", is_active=True)
        FeatureValueTranslation.objects.create(
            feature_value=fv, language_code="pl", value="Spinningowy"
        )

        p = Product.objects.create(
            sku="ML-1",
            name="Ritė Test",
            slug="rite-test-ml",
            category=cat,
            is_active=True,
        )
        ProductTranslation.objects.create(
            product=p,
            language_code="pl",
            name="Kołowrotek karpiowy z wolnym biegiem",
            slug="kolowrotek-karpiowy-ml",
            description="<p>Wędka i kołowrotek do połowu karpia</p>",
        )
        ProductFeatureValue.objects.create(product=p, feature=feat, feature_value=fv)

        doc = product_document(p)
        self.assertIsNotNone(doc)
        st = doc["search_text"]
        self.assertIn("Kołowrotek karpiowy z wolnym biegiem", st)
        self.assertIn("Kołowrotki", st)
        self.assertIn("Wędkarstwo", st)
        self.assertIn("Spinningowy", st)
        # Diacritic-folded Polish including ł -> l
        self.assertIn("kolowrotek karpiowy z wolnym biegiem", st)
        self.assertIn("kolowrotki", st)
        self.assertIn("wedkarstwo", st)
        self.assertIn("wedka", st)

    def test_long_multilingual_descriptions_do_not_truncate_folded_terms(self):
        from catalog.models import ProductTranslation

        p = Product.objects.create(
            sku="ML-LONG",
            name="Meškerė ilga",
            slug="meskere-ilga-ml",
            description="x " * 1500,
            is_active=True,
        )
        for lang in ("en", "de", "lv", "et"):
            ProductTranslation.objects.create(
                product=p,
                language_code=lang,
                name=f"Rod {lang}",
                slug=f"rod-{lang}-ml-long",
                description=f"{lang} " * 400,
            )
        ProductTranslation.objects.create(
            product=p,
            language_code="pl",
            name="Wędka karpiowa z kołowrotkiem",
            slug="wedka-karpiowa-ml-long",
            description="Szybka akcja wędki i kołowrotek " * 30,
        )

        doc = product_document(p)
        self.assertIsNotNone(doc)
        st = doc["search_text"]
        self.assertLessEqual(len(st), 6000)
        self.assertIn("wedka karpiowa z kolowrotkiem", st)
        self.assertIn("meskere ilga", st)
