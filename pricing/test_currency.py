from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase

from api.models import CurrencyRate, Shop
from catalog.models import Category, Product, TaxClass, TaxRate, Variant, VariantShopPrice
from catalog.services.product_detail import build_product_detail_payload
from catalog.services.product_listing import serialize_products_listing
from pricing.currency import convert_eur_net_to_currency, sync_ecb_rates
from pricing.services import compute_vat


class CurrencyConversionTests(TestCase):
    def setUp(self):
        self.rate, _ = CurrencyRate.objects.update_or_create(
            currency="PLN",
            defaults={
                "ecb_rate": Decimal("4.465500"),
                "ecb_rate_date": date(2026, 12, 15),
                "buffer_percent": Decimal("1.50"),
                "manual_rate": None,
                "rounding_mode": CurrencyRate.RoundingMode.PSYCH_99,
                "is_active": True,
            },
        )
        self.tax_std, _ = TaxClass.objects.get_or_create(code="standard", defaults={"name": "Standard"})
        TaxRate.objects.get_or_create(
            tax_class=self.tax_std,
            country_code="LT",
            valid_from=date(2020, 1, 1),
            defaults={"rate": Decimal("0.21000"), "is_active": True},
        )
        TaxRate.objects.get_or_create(
            tax_class=self.tax_std,
            country_code="PL",
            valid_from=date(2020, 1, 1),
            defaults={"rate": Decimal("0.23000"), "is_active": True},
        )
        self.lt_shop = Shop.objects.create(
            code="test_lt",
            name="Test LT",
            primary_domain="test-lt.local",
            default_language_code="lt",
            default_country_code="LT",
            currency="EUR",
            is_active=True,
        )
        self.pl_shop = Shop.objects.create(
            code="test_pl",
            name="iFisher",
            primary_domain="test-pl.local",
            default_language_code="pl",
            default_country_code="PL",
            currency="PLN",
            is_active=True,
        )
        self.cat = Category.objects.create(slug="test-cat-cur", name="Cat")
        self.product = Product.objects.create(
            sku="CUR-P1",
            slug="cur-p1",
            name="Cur Product",
            category=self.cat,
            tax_class=self.tax_std,
            is_active=True,
        )
        self.variant = Variant.objects.create(
            product=self.product,
            sku="CUR-V1",
            name="Default",
            price_eur=Decimal("10.00"),
            is_active=True,
        )

    def test_effective_rate_ecb_plus_buffer_and_manual_override(self):
        # 4.4655 * 1.015 = 4.5324825 -> 4.532483
        self.assertEqual(self.rate.effective_rate(), Decimal("4.532483"))
        self.rate.manual_rate = Decimal("4.500000")
        self.rate.save()
        self.assertEqual(self.rate.effective_rate(), Decimal("4.500000"))

    def test_eur_passthrough_unchanged(self):
        net = convert_eur_net_to_currency(
            unit_net_eur=Decimal("10.00"),
            currency="EUR",
            vat_rate=Decimal("0.21"),
            apply_rounding=True,
        )
        self.assertEqual(net, Decimal("10.00"))

    def test_pln_psych_99_rounding_and_vat_invariant(self):
        net_pln = convert_eur_net_to_currency(
            unit_net_eur=Decimal("10.00"),
            currency="PLN",
            vat_rate=Decimal("0.23"),
            apply_rounding=True,
        )
        b = compute_vat(unit_net=net_pln, vat_rate=Decimal("0.23"), qty=1)
        # 10.00 * 4.532483 * 1.23 = 55.7495 -> target gross 55.99
        self.assertEqual(b.unit_net + b.unit_vat, b.unit_gross)
        self.assertLessEqual(abs(b.unit_gross - Decimal("55.99")), Decimal("0.01"))

    def test_pln_exact_when_rounding_disabled(self):
        net_pln = convert_eur_net_to_currency(
            unit_net_eur=Decimal("5.00"),
            currency="PLN",
            vat_rate=Decimal("0.23"),
            apply_rounding=False,
        )
        # 5.00 * 4.532483 = 22.662415 -> 22.66
        self.assertEqual(net_pln, Decimal("22.66"))

    def test_missing_currency_rate_raises_lookup_error(self):
        with self.assertRaises(LookupError):
            convert_eur_net_to_currency(
                unit_net_eur=Decimal("10.00"),
                currency="CZK",
                vat_rate=Decimal("0.21"),
            )

    def test_sync_ecb_rates_updates_row(self):
        with patch(
            "pricing.currency.fetch_ecb_rates",
            return_value=(date(2026, 12, 16), {"PLN": Decimal("4.4800"), "USD": Decimal("1.0900")}),
        ):
            res = sync_ecb_rates()
        self.assertEqual(res["date"], "2026-12-16")
        self.assertEqual(res["updated"], {"PLN": "4.4800"})
        self.rate.refresh_from_db()
        self.assertEqual(self.rate.ecb_rate, Decimal("4.480000"))
        self.assertEqual(self.rate.ecb_rate_date, date(2026, 12, 16))

    def test_pdp_and_listing_use_shop_currency_and_variant_override(self):
        eur_pdp = build_product_detail_payload(
            product=self.product,
            shop_id=self.lt_shop.id,
            country_code="LT",
            channel="normal",
            language_code="lt",
        )
        self.assertEqual(eur_pdp["variants"][0]["price"]["currency"], "EUR")
        self.assertEqual(eur_pdp["variants"][0]["price"]["net"], Decimal("10.00"))

        pln_pdp = build_product_detail_payload(
            product=self.product,
            shop_id=self.pl_shop.id,
            country_code="PL",
            channel="normal",
            language_code="pl",
        )
        self.assertEqual(pln_pdp["variants"][0]["price"]["currency"], "PLN")
        self.assertGreater(pln_pdp["variants"][0]["price"]["gross"], Decimal("50.00"))

        # Listing uses PLN for PL shop
        self.product._min_variant_price = Decimal("10.00")
        rows = serialize_products_listing(
            qs=[self.product],
            country_code="PL",
            channel="normal",
            shop_id=self.pl_shop.id,
            language_code="pl",
        )
        self.assertEqual(rows[0]["price"]["currency"], "PLN")

        # VariantShopPrice manual override takes precedence on PDP and listing
        VariantShopPrice.objects.create(
            shop=self.pl_shop,
            variant=self.variant,
            net_amount=Decimal("40.00"),
            source=VariantShopPrice.Source.MANUAL,
        )
        pln_pdp_override = build_product_detail_payload(
            product=self.product,
            shop_id=self.pl_shop.id,
            country_code="PL",
            channel="normal",
            language_code="pl",
        )
        self.assertEqual(pln_pdp_override["variants"][0]["price"]["currency"], "PLN")
        self.assertEqual(pln_pdp_override["variants"][0]["price"]["net"], Decimal("40.00"))
        self.assertEqual(pln_pdp_override["variants"][0]["price"]["gross"], Decimal("49.20"))

        rows_override = serialize_products_listing(
            qs=[self.product],
            country_code="PL",
            channel="normal",
            shop_id=self.pl_shop.id,
            language_code="pl",
        )
        self.assertEqual(rows_override[0]["price"]["currency"], "PLN")
        self.assertEqual(rows_override[0]["price"]["net"], Decimal("40.00"))
        self.assertEqual(rows_override[0]["price"]["gross"], Decimal("49.20"))

    def test_cart_money_uses_shop_currency_and_override(self):
        from checkout.api.shared import _cart_item_money
        from checkout.models import Cart, CartItem

        cart = Cart.objects.create(shop=self.pl_shop, session_key="test-pln-session")
        item = CartItem.objects.create(cart=cart, variant=self.variant, qty=2)

        unit_m, total_m, *_ = _cart_item_money(
            item=item, country_code="PL", channel="normal", shop_id=self.pl_shop.id
        )
        self.assertEqual(unit_m.currency, "PLN")
        self.assertEqual(total_m.currency, "PLN")
        self.assertLessEqual(abs(unit_m.gross - Decimal("55.99")), Decimal("0.01"))
        self.assertEqual(total_m.net, unit_m.net * 2)

        VariantShopPrice.objects.create(
            shop=self.pl_shop,
            variant=self.variant,
            net_amount=Decimal("40.00"),
            source=VariantShopPrice.Source.MANUAL,
        )
        unit_o, total_o, *_ = _cart_item_money(
            item=item, country_code="PL", channel="normal", shop_id=self.pl_shop.id
        )
        self.assertEqual(unit_o.currency, "PLN")
        self.assertEqual(unit_o.net, Decimal("40.00"))
        self.assertEqual(total_o.net, Decimal("80.00"))
