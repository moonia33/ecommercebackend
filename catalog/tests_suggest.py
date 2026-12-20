from __future__ import annotations

from unittest.mock import patch

from django.test import TestCase

from catalog.api.products import _highlight_localized_name
from catalog.models import Category, Product, ProductTranslation, Variant


class LocalizedSuggestTests(TestCase):
    def setUp(self):
        self.cat = Category.objects.create(name="Priedai", slug="priedai", is_active=True)
        self.product = Product.objects.create(
            name="Mašininis įkroviklis Boatman Actor",
            slug="masininis-ikroviklis-boatman-actor",
            sku="PS-1586306",
            category=self.cat,
            is_active=True,
        )
        Variant.objects.create(
            product=self.product,
            sku="PS-1586306",
            price_eur="12.00",
            is_active=True,
        )
        ProductTranslation.objects.create(
            product=self.product,
            language_code="pl",
            name="Ładowarka samochodowa Boatman Actor",
            slug="ladowarka-samochodowa-boatman-actor",
        )

    def test_highlight_localized_name_folds_polish_diacritics_and_escapes_html(self):
        self.assertEqual(
            _highlight_localized_name("Ładowarka samochodowa <Boatman>", "ladowarka"),
            "<mark>Ładowarka</mark> samochodowa &lt;Boatman&gt;",
        )
        self.assertEqual(
            _highlight_localized_name("Ładowarka samochodowa", "ładowarka"),
            "<mark>Ładowarka</mark> samochodowa",
        )
        # NFD decomposed accent (e + combining ogonek)
        self.assertEqual(
            _highlight_localized_name("We\u0328dka spinningowa", "wedka"),
            "<mark>Wędka</mark> spinningowa",
        )

    @patch("search.services.search_suggest")
    def test_suggest_uses_localized_name_html_instead_of_typesense_lt_name(self, mock_suggest):
        mock_suggest.return_value = [
            {
                "id": self.product.id,
                "slug": self.product.slug,
                "name": self.product.name,
                "name_html": "Mašininis įkroviklis Boatman Actor",
                "sku": self.product.sku,
                "sku_html": "",
            }
        ]

        resp_pl = self.client.get("/api/v1/catalog/suggest?q=ladowarka&language_code=pl")
        self.assertEqual(resp_pl.status_code, 200, resp_pl.content)
        items_pl = resp_pl.json()
        self.assertEqual(len(items_pl), 1)
        self.assertEqual(items_pl[0]["name"], "Ładowarka samochodowa Boatman Actor")
        self.assertEqual(items_pl[0]["name_html"], "<mark>Ładowarka</mark> samochodowa Boatman Actor")
        self.assertEqual(items_pl[0]["slug"], "ladowarka-samochodowa-boatman-actor")

        # Default LT still preserves Typesense's highlight
        mock_suggest.return_value[0]["name_html"] = "Mašininis <mark>įkroviklis</mark> Boatman Actor"
        resp_lt = self.client.get("/api/v1/catalog/suggest?q=ikroviklis&language_code=lt")
        self.assertEqual(resp_lt.status_code, 200)
        self.assertEqual(
            resp_lt.json()[0]["name_html"],
            "Mašininis <mark>įkroviklis</mark> Boatman Actor",
        )
