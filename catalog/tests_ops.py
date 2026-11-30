import io
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from accounts.jwt_utils import issue_access_token
from accounts.models import User
from api.models import Shop, ShopLanguage
from catalog.models import Activity, ActivityTranslation, Category, CategoryTranslation

LANGS = dict(LANGUAGE_CODE="lt", LANGUAGES=[("lt", "Lithuanian"), ("pl", "Polish")],
             SUPPORTED_LANGUAGE_CODES=["lt", "pl"])


def _jpeg():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "JPEG")
    return SimpleUploadedFile("a.jpg", buf.getvalue(), content_type="image/jpeg")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(), **LANGS)
class OpsTaxonomyApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.shop = Shop.objects.create(
            code="tx", name="TX", primary_domain="tx.local", default_language_code="lt",
            default_country_code="LT", currency="EUR", is_active=True)
        ShopLanguage.objects.create(shop=self.shop, language_code="lt", is_active=True, is_default=True)
        staff = User.objects.create_user(email="tx-staff@example.com", password="x", is_staff=True)
        self.client.cookies["access_token"] = issue_access_token(user_id=staff.id)

    def _send(self, method, url, data):
        return getattr(self.client, method)(url, data, content_type="application/json")

    def test_requires_staff(self):
        self.assertEqual(Client().get("/api/v1/ops/catalog/categories").status_code, 401)
        self.assertEqual(Client().get("/api/v1/ops/catalog/activities").status_code, 401)

    def test_category_crud_tree_translations_images(self):
        url = "/api/v1/ops/catalog/categories"
        root = self._send("post", url, {"name": "Ritės", "description": "Aprašas"}).json()
        self.assertEqual(root["slug"], "rites")
        child = self._send("post", url, {"name": "Karpinės ritės", "parent_id": root["id"]}).json()
        self.assertEqual(child["level"], 1)
        self.assertEqual(self._send("post", url, {"name": "Kitos", "slug": "rites"}).status_code, 400)
        r = self._send("patch", f"{url}/{root['id']}", {"name": "Ritės", "parent_id": child["id"]})
        self.assertEqual(r.status_code, 400)

        r = self._send("patch", f"{url}/{root['id']}", {"name": "Ritės", "translations": [
            {"language_code": "pl", "name": "Kołowrotki", "slug": "kolowrotki", "seo_title": "PL SEO"}]})
        self.assertEqual(r.status_code, 200, r.content)
        out = r.json()
        self.assertEqual(out["description"], "Aprašas")  # PATCH nekeičia neperduotų laukų
        self.assertEqual(out["slug"], "rites")
        self.assertEqual(CategoryTranslation.objects.get(category_id=root["id"]).slug, "kolowrotki")
        self._send("patch", f"{url}/{root['id']}", {"name": "Ritės", "translations": [
            {"language_code": "pl", "seo_description": "Opis"}]})
        tr = CategoryTranslation.objects.get(category_id=root["id"])
        self.assertEqual((tr.name, tr.slug, tr.seo_description), ("Kołowrotki", "kolowrotki", "Opis"))
        self._send("patch", f"{url}/{root['id']}", {"name": "Ritės", "translations": [
            {"language_code": "pl", "name": "", "seo_title": "", "seo_description": ""}]})
        self.assertFalse(CategoryTranslation.objects.filter(category_id=root["id"]).exists())

        self.assertEqual(self._send("patch", f"{url}/{root['id']}", {
            "name": "Ritės", "hero_image_url": "ftp://x"}).status_code, 400)
        r = self.client.post(f"{url}/{root['id']}/image?kind=card", {"file": _jpeg()})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["card_image"])
        self.assertEqual(self.client.post(f"{url}/{root['id']}/image?kind=x", {"file": _jpeg()}).status_code, 400)
        rows = self.client.get(url).json()
        self.assertEqual([c["name"] for c in rows], ["Ritės", "Karpinės ritės"])
        self.assertTrue(rows[0]["thumbnail"])
        r = self._send("patch", f"{url}/{root['id']}", {"name": "Ritės", "remove_images": ["card"]})
        self.assertEqual(r.json()["card_image"], "")
        self.assertEqual(Category.objects.get(id=child["id"]).parent_id, root["id"])

    def test_activity_two_levels_and_translations(self):
        url = "/api/v1/ops/catalog/activities"
        area = self._send("post", url, {"name": "Žvejyba"}).json()
        self.assertEqual(area["code"], "zvejyba")
        act = self._send("post", url, {"name": "Karpinė", "parent_id": area["id"], "min_products": 5}).json()
        self.assertEqual(act["parent_id"], area["id"])
        self.assertEqual(self._send("post", url, {"name": "X", "parent_id": act["id"]}).status_code, 400)
        other = self._send("post", url, {"name": "Turizmas"}).json()
        r = self._send("patch", f"{url}/{area['id']}", {"name": "Žvejyba", "parent_id": other["id"]})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._send("patch", f"{url}/{act['id']}", {
            "name": "Karpinė", "content_json": {"type": "x"}}).status_code, 400)

        doc = {"type": "doc", "content": [{"type": "paragraph"}]}
        r = self._send("patch", f"{url}/{act['id']}", {"name": "Karpinė", "translations": [
            {"language_code": "pl", "name": "Karpiowanie", "content_json": doc}]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["min_products"], 5)
        self.assertEqual(ActivityTranslation.objects.get(activity_id=act["id"]).content_json, doc)
        self._send("patch", f"{url}/{act['id']}", {"name": "Karpinė", "translations": [
            {"language_code": "pl", "seo_title": "T"}]})
        tr = ActivityTranslation.objects.get(activity_id=act["id"])
        self.assertEqual((tr.name, tr.content_json, tr.seo_title), ("Karpiowanie", doc, "T"))
        self._send("patch", f"{url}/{act['id']}", {"name": "Karpinė", "translations": [
            {"language_code": "pl", "name": "", "seo_title": "", "content_json": None}]})
        self.assertFalse(ActivityTranslation.objects.filter(activity_id=act["id"]).exists())

        r = self.client.post(f"{url}/{act['id']}/image", {"file": _jpeg()})
        self.assertTrue(r.json()["image"])
        r = self._send("patch", f"{url}/{act['id']}", {"name": "Karpinė", "remove_image": True})
        self.assertEqual(r.json()["image"], "")
        self.assertEqual(Activity.objects.get(id=act["id"]).code, "karpine")
        self.assertEqual(len(self.client.get(url).json()), 3)

    def test_category_slug_clash_across_translations(self):
        url = "/api/v1/ops/catalog/categories"
        a = self._send("post", url, {"name": "Ritės"}).json()
        b = self._send("post", url, {"name": "Meškerės"}).json()
        r = self._send("patch", f"{url}/{b['id']}", {"name": "Meškerės", "translations": [
            {"language_code": "pl", "name": "Ritės", "slug": "rites"}]})
        self.assertEqual(r.status_code, 400)
        self._send("patch", f"{url}/{b['id']}", {"name": "Meškerės", "translations": [
            {"language_code": "pl", "name": "Wędki", "slug": "wedki"}]})
        r = self._send("patch", f"{url}/{a['id']}", {"name": "Ritės", "slug": "wedki"})
        self.assertEqual(r.status_code, 400)

    def test_category_move_reindexes_subtree_products(self):
        from unittest import mock

        from catalog.models import Product

        url = "/api/v1/ops/catalog/categories"
        a = self._send("post", url, {"name": "A"}).json()
        b = self._send("post", url, {"name": "B"}).json()
        child = self._send("post", url, {"name": "C", "parent_id": a["id"]}).json()
        p = Product.objects.create(sku="TX-1", name="P", slug="tx-p", category_id=child["id"])
        with mock.patch("catalog.badges.reindex_products") as reindex:
            self._send("patch", f"{url}/{child['id']}", {"name": "C", "is_active": True})
            reindex.assert_not_called()
            self._send("patch", f"{url}/{child['id']}", {"name": "C", "parent_id": b["id"]})
        self.assertEqual(list(reindex.call_args.args[0]), [p.id])

    def test_save_keeps_concurrently_uploaded_images(self):
        from catalog.ops import OpsActivityIn, OpsCategoryIn, _get_activity, _get_category, _save_activity, _save_category

        c = Category.objects.create(name="A", slug="a")
        stale = _get_category(c.id)
        Category.objects.filter(id=c.id).update(hero_image="categories/new.jpg", image_renditions={"hero": {"src": "x"}})
        _save_category(stale, OpsCategoryIn(name="A2"))
        c.refresh_from_db()
        self.assertEqual((c.name, c.hero_image.name, c.image_renditions), ("A2", "categories/new.jpg", {"hero": {"src": "x"}}))

        act = Activity.objects.create(code="x", name="X")
        stale = _get_activity(act.id)
        Activity.objects.filter(id=act.id).update(image="activities/new.jpg")
        _save_activity(stale, OpsActivityIn(name="X2"))
        act.refresh_from_db()
        self.assertEqual((act.name, act.image.name), ("X2", "activities/new.jpg"))

    def test_repeated_language_entries_apply_in_order(self):
        url = "/api/v1/ops/catalog/categories"
        c = self._send("post", url, {"name": "A", "translations": [
            {"language_code": "pl", "name": "A-pl", "seo_title": "T"}]}).json()
        self._send("patch", f"{url}/{c['id']}", {"name": "A", "translations": [
            {"language_code": "pl", "seo_title": ""}, {"language_code": "PL", "seo_description": "D"}]})
        tr = CategoryTranslation.objects.get(category_id=c["id"])
        self.assertEqual((tr.seo_title, tr.seo_description), ("", "D"))
