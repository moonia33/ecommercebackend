from __future__ import annotations

import json
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from catalog.models import Brand, Category, Product, ProductTranslation
from catalog.services.translation import (
    TranslationConfigError,
    capitalize_first,
    translate_product_to_languages,
)

User = get_user_model()


def _mock_openai_response(payload: dict, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = {
        "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]
    }
    resp.text = json.dumps(payload, ensure_ascii=False)
    return resp


class ProductTranslationServiceTests(TestCase):
    def setUp(self):
        self.brand = Brand.objects.create(name="Shimano", slug="shimano")
        self.category = Category.objects.create(name="Ritės", slug="rites")
        self.product = Product.objects.create(
            name="Ritė Shimano Stradic 2500",
            slug="rite-shimano-stradic-2500",
            sku="SH-STR-2500",
            import_source="prestashop",
            brand=self.brand,
            category=self.category,
            description="<p>Lengva ir tvirta ritė spiningavimui.</p>",
            seo_title="Shimano Stradic 2500",
            seo_description="",
            seo_keywords="",
            is_active=True,
        )

    def test_capitalize_first(self):
        self.assertEqual(capitalize_first("kołowrotek Shimano"), "Kołowrotek Shimano")
        self.assertEqual(capitalize_first("  przynęta gumowa"), "Przynęta gumowa")
        self.assertEqual(capitalize_first("Wędka 2.4 m"), "Wędka 2.4 m")
        self.assertEqual(capitalize_first("100% Maltodekstryna"), "100% Maltodekstryna")
        self.assertEqual(capitalize_first(""), "")

    @override_settings(OPENAI_API_KEY="")
    def test_missing_api_key_raises_config_error(self):
        with self.assertRaises(TranslationConfigError):
            translate_product_to_languages(self.product, ["pl"])

    @override_settings(OPENAI_API_KEY="sk-test-key")
    @patch("catalog.services.translation.requests.post")
    def test_translate_creates_capitalized_translation_and_slug(self, mock_post):
        mock_post.return_value = _mock_openai_response(
            {
                "name": "kołowrotek Shimano Stradic 2500",
                "description": "<p>Lekki i wytrzymały kołowrotek spinningowy.</p>",
                "seo_title": "Kołowrotek Shimano Stradic 2500",
                "seo_description": "Should be ignored because source is empty",
                "seo_keywords": "should be ignored",
            }
        )

        res = translate_product_to_languages(self.product, ["pl"])
        self.assertEqual(res.translated, ["pl"])
        self.assertEqual(res.skipped, [])

        tr = ProductTranslation.objects.get(product=self.product, language_code="pl")
        self.assertEqual(tr.name, "Kołowrotek Shimano Stradic 2500")
        self.assertTrue(tr.slug.endswith("shimano-stradic-2500"))
        self.assertEqual(tr.description, "<p>Lekki i wytrzymały kołowrotek spinningowy.</p>")
        self.assertEqual(tr.seo_title, "Kołowrotek Shimano Stradic 2500")
        self.assertEqual(tr.seo_description, "")
        self.assertEqual(tr.seo_keywords, "")

        # Second call without overwrite skips existing
        res2 = translate_product_to_languages(self.product, ["pl"], overwrite=False)
        self.assertEqual(res2.translated, [])
        self.assertEqual(res2.skipped, ["pl"])
        self.assertEqual(mock_post.call_count, 1)

    @override_settings(OPENAI_API_KEY="sk-test-key")
    def test_invalid_language_raises_value_error(self):
        with self.assertRaises(ValueError):
            translate_product_to_languages(self.product, ["xx"])

    @override_settings(OPENAI_API_KEY="sk-test-key")
    @patch("catalog.services.translation.requests.post")
    def test_ops_translate_endpoint(self, mock_post):
        from django.conf import settings
        from accounts.jwt_utils import issue_access_token

        staff = User.objects.create_user(
            email="ops_tr@example.com", password="pw", is_staff=True
        )
        token = issue_access_token(user_id=staff.id)
        cookie_name = getattr(settings, "AUTH_COOKIE_ACCESS_NAME", "access_token")
        self.client.cookies[cookie_name] = token

        mock_post.return_value = _mock_openai_response(
            {
                "name": "shimano Stradic 2500 Reel",
                "description": "<p>Lightweight spinning reel.</p>",
                "seo_title": "Shimano Stradic 2500 Reel",
                "seo_description": "",
                "seo_keywords": "",
            }
        )

        resp = self.client.post(
            f"/api/v1/ops/catalog/products/{self.product.id}/translate",
            data=json.dumps({"target_languages": ["en"], "overwrite": False}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["translated"], ["en"])
        self.assertEqual(body["skipped"], [])
        en_tr = next(t for t in body["translations"] if t["language_code"] == "en")
        self.assertEqual(en_tr["name"], "Shimano Stradic 2500 Reel")

    @override_settings(OPENAI_API_KEY="sk-test-key")
    @patch("catalog.services.translation.requests.post")
    def test_management_command_dry_run_and_apply(self, mock_post):
        out = StringIO()
        call_command("translate_products", "--lang", "pl", "--source", "prestashop", "--dry-run", stdout=out)
        self.assertIn("bus apdorota=1", out.getvalue())
        self.assertEqual(mock_post.call_count, 0)

        mock_post.return_value = _mock_openai_response(
            {
                "name": "kołowrotek Shimano Stradic 2500",
                "description": "<p>Opis PL.</p>",
                "seo_title": "Stradic PL",
                "seo_description": "",
                "seo_keywords": "",
            }
        )
        out2 = StringIO()
        call_command("translate_products", "--lang", "pl", "--source", "prestashop", "--workers", "1", stdout=out2)
        self.assertIn("ok=1", out2.getvalue())
        tr = ProductTranslation.objects.get(product=self.product, language_code="pl")
        self.assertEqual(tr.name, "Kołowrotek Shimano Stradic 2500")

    @override_settings(OPENAI_API_KEY="sk-test-key")
    @patch("catalog.services.translation.requests.post")
    def test_truncates_seo_fields_to_model_limits(self, mock_post):
        self.product.seo_description = "LT seo desc"
        self.product.seo_keywords = "LT kw"
        self.product.save(update_fields=["seo_description", "seo_keywords"])

        mock_post.return_value = _mock_openai_response(
            {
                "name": "Kołowrotek",
                "description": "<p>Opis</p>",
                "seo_title": "T" * 300,
                "seo_description": "D" * 450,
                "seo_keywords": "K" * 400,
            }
        )
        translate_product_to_languages(self.product, ["pl"])
        tr = ProductTranslation.objects.get(product=self.product, language_code="pl")
        self.assertEqual(len(tr.seo_title), 255)
        self.assertEqual(len(tr.seo_description), 320)
        self.assertEqual(len(tr.seo_keywords), 255)

    @override_settings(OPENAI_API_KEY="sk-test-key")
    @patch("catalog.services.translation.requests.post")
    def test_preserves_existing_fields_when_name_blank_and_no_overwrite(self, mock_post):
        ProductTranslation.objects.create(
            product=self.product,
            language_code="pl",
            name="",
            description="<p>Staff PL description</p>",
            seo_description="Staff PL SEO desc",
        )
        mock_post.return_value = _mock_openai_response(
            {
                "name": "kołowrotek Shimano",
                "description": "<p>AI description</p>",
                "seo_title": "AI SEO title",
                "seo_description": "AI SEO desc",
                "seo_keywords": "",
            }
        )
        translate_product_to_languages(self.product, ["pl"], overwrite=False)
        tr = ProductTranslation.objects.get(product=self.product, language_code="pl")
        self.assertEqual(tr.name, "Kołowrotek Shimano")
        self.assertEqual(tr.description, "<p>Staff PL description</p>")
        self.assertEqual(tr.seo_description, "Staff PL SEO desc")
        self.assertEqual(tr.seo_title, "AI SEO title")

    @override_settings(OPENAI_API_KEY="sk-test-key")
    @patch("catalog.services.translation.requests.post")
    def test_failed_later_language_does_not_persist_earlier_language(self, mock_post):
        bad_resp = MagicMock()
        bad_resp.status_code = 500
        bad_resp.text = "Internal error"
        mock_post.side_effect = [
            _mock_openai_response(
                {
                    "name": "Kołowrotek PL",
                    "description": "<p>PL</p>",
                    "seo_title": "PL",
                    "seo_description": "",
                    "seo_keywords": "",
                }
            ),
            bad_resp,
        ]
        from catalog.services.translation import TranslationError

        with self.assertRaises(TranslationError):
            translate_product_to_languages(self.product, ["pl", "en"])
        self.assertFalse(ProductTranslation.objects.filter(product=self.product, language_code="pl").exists())
