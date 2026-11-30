from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from accounts.models import User
from api.models import Shop
from billing.models import (
    Invoice,
    InvoiceSeries,
    ShopBillingProfile,
)
from billing.services import (
    issue_invoice_for_order,
    send_invoice_email,
)
from checkout.models import Order, OrderLine
from notifications.models import EmailTemplate, OutboundEmail


class InvoiceBase(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(
            code="inv-shop", name="Invoice Shop",
            primary_domain="inv.local", default_language_code="lt")
        ShopBillingProfile.objects.create(
            shop=self.shop, legal_name="MB Test", company_code="123",
            vat_code="LT123", iban="LT0012345", bank_name="Bankas")
        self.user = User.objects.create_user(
            email="buyer@example.com", password="x")
        self.order = Order.objects.create(
            user=self.user, shop=self.shop,
            status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            currency="EUR", country_code="LT",
            shipping_full_name="Test Buyer",
            shipping_line1="Gatve 1", shipping_city="Kaunas",
            shipping_postal_code="50000", shipping_country_code="LT",
            shipping_phone="+37060000000",
            items_net=Decimal("10.00"), items_vat=Decimal("2.10"),
            items_gross=Decimal("12.10"),
            shipping_net=Decimal("3.00"), shipping_vat=Decimal("0.63"),
            shipping_gross=Decimal("3.63"),
            total_net=Decimal("13.00"), total_vat=Decimal("2.73"),
            total_gross=Decimal("15.73"),
        )
        OrderLine.objects.create(
            order=self.order, sku="SKU1", name="Product 1",
            unit_net=Decimal("10.00"), vat_rate=Decimal("0.21"),
            qty=1, total_net=Decimal("10.00"),
            total_vat=Decimal("2.10"), total_gross=Decimal("12.10"),
            unit_vat=Decimal("2.10"), unit_gross=Decimal("12.10"),
        )


class InvoiceNumberingTests(InvoiceBase):
    def test_sequential_numbers_per_shop_year(self):
        inv1 = issue_invoice_for_order(self.order)
        o2 = Order.objects.create(
            user=self.user, shop=self.shop, status=Order.Status.PROCESSING, payment_status=Order.PaymentStatus.PAID,
            currency="EUR", country_code="LT")
        inv2 = issue_invoice_for_order(o2)
        year = timezone.localdate().year
        self.assertEqual(inv1.number, f"SF-{year}-0001")
        self.assertEqual(inv2.number, f"SF-{year}-0002")

    def test_invoice_is_idempotent(self):
        inv1 = issue_invoice_for_order(self.order)
        inv2 = issue_invoice_for_order(self.order)
        self.assertEqual(inv1.id, inv2.id)
        self.assertEqual(Invoice.objects.count(), 1)

    def test_snapshot_is_immutable(self):
        inv = issue_invoice_for_order(self.order)
        self.assertEqual(inv.seller["legal_name"], "MB Test")
        self.assertEqual(inv.buyer["full_name"], "Test Buyer")
        self.assertEqual(inv.totals["gross"], "15.73")
        lines = list(inv.lines.all())
        self.assertEqual(len(lines), 2)  # product + shipping
        self.assertEqual(lines[0].name, "Product 1")
        self.assertEqual(lines[1].line_type, "shipping")

    def test_credit_prefix_from_profile(self):
        profile = self.shop.billing_profile
        series = InvoiceSeries.objects.create(
            shop=self.shop, kind="credit", year=2026, next_number=1)
        from billing.services import _next_invoice_number
        num = _next_invoice_number(self.shop, Invoice.Kind.CREDIT, 2026)
        self.assertTrue(num.startswith("KRF-2026-"))
        series.refresh_from_db()
        self.assertEqual(series.next_number, 2)


class DeliveredSignalTests(InvoiceBase):
    def test_delivered_transition_sets_delivered_at_and_queues_task(self):
        with patch("config.celery.safe_delay") as mock_delay:
            with self.captureOnCommitCallbacks(execute=True):
                self.order.delivery_status = Order.DeliveryStatus.DELIVERED
                self.order.save()
        self.order.refresh_from_db()
        self.assertIsNotNone(self.order.delivered_at)
        self.assertTrue(mock_delay.called)

    def test_at_pickup_point_does_not_set_delivered_at(self):
        with patch("config.celery.safe_delay") as mock_delay:
            with self.captureOnCommitCallbacks(execute=True):
                self.order.delivery_status = Order.DeliveryStatus.AT_PICKUP_POINT
                self.order.save()
        self.order.refresh_from_db()
        self.assertIsNone(self.order.delivered_at)
        self.assertFalse(mock_delay.called)

    def test_second_save_does_not_requeue(self):
        with patch("config.celery.safe_delay"):
            with self.captureOnCommitCallbacks(execute=True):
                self.order.delivery_status = Order.DeliveryStatus.DELIVERED
                self.order.save()
        delivered_first = self.order.delivered_at
        with patch("config.celery.safe_delay") as mock_delay:
            with self.captureOnCommitCallbacks(execute=True):
                self.order.save()
        self.assertFalse(mock_delay.called)
        self.assertEqual(self.order.delivered_at, delivered_first)


class InvoiceEmailTests(InvoiceBase):
    def test_email_queued_with_attachment(self):
        inv = issue_invoice_for_order(self.order)
        inv.pdf.name = "invoices/2026/SF-2026-0001.pdf"
        inv.save(update_fields=["pdf"])
        ok = send_invoice_email(inv)
        self.assertTrue(ok)
        outbound = OutboundEmail.objects.latest("id")
        self.assertEqual(outbound.to_email, "buyer@example.com")
        self.assertEqual(outbound.attachments, ["private:invoices/2026/SF-2026-0001.pdf"])
        self.assertEqual(outbound.template_key, "invoice_issued")
        inv.refresh_from_db()
        self.assertIsNotNone(inv.emailed_at)

    def test_invoice_templates_seeded(self):
        for lang in ("lt", "en", "pl"):
            self.assertTrue(
                EmailTemplate.objects.filter(
                    key="invoice_issued", language_code=lang).exists(),
                lang,
            )


class CreditInvoiceTests(InvoiceBase):
    def _issued(self):
        return issue_invoice_for_order(self.order)

    def test_full_credit_mirrors_invoice(self):
        from billing.services import issue_credit_invoice

        inv = self._issued()
        credit = issue_credit_invoice(inv)
        year = timezone.localdate().year
        self.assertTrue(credit.number.startswith(f"KRF-{year}-"))
        self.assertEqual(credit.credit_of_id, inv.id)
        self.assertEqual(credit.kind, "credit")
        self.assertEqual(credit.totals["gross"], "-15.73")
        self.assertEqual(credit.buyer["full_name"], "Test Buyer")
        self.assertEqual(credit.seller["legal_name"], "MB Test")
        # product + shipping lines, all negative
        lines = list(credit.lines.all())
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(ln.total_gross < 0 for ln in lines))
        self.assertTrue(all(ln.credited_line_id for ln in lines))

    def test_partial_credit_qty(self):
        from billing.services import issue_credit_invoice

        inv = self._issued()
        product_line = inv.lines.get(line_type="product")
        credit = issue_credit_invoice(
            inv, lines=[{"invoice_line_id": product_line.id, "qty": 1}])
        self.assertEqual(len(credit.lines.all()), 1)
        self.assertEqual(credit.totals["gross"], "-12.10")

    def test_cumulative_credit_cannot_exceed_invoiced(self):
        from billing.models import InvoiceLine
        from billing.services import issue_credit_invoice

        self.order.lines.update(qty=2, total_net=Decimal("20.00"),
                                total_vat=Decimal("4.20"),
                                total_gross=Decimal("24.20"))
        inv = self._issued()
        line = inv.lines.get(line_type="product")
        issue_credit_invoice(
            inv, lines=[{"invoice_line_id": line.id, "qty": 2}])
        with self.assertRaises(ValueError):
            issue_credit_invoice(
                inv, lines=[{"invoice_line_id": line.id, "qty": 1}])
        self.assertEqual(
            InvoiceLine.objects.filter(invoice__credit_of=inv).count(), 1)

    def test_credit_requires_issued_sales_invoice(self):
        from billing.services import cancel_invoice, issue_credit_invoice

        inv = self._issued()
        cancel_invoice(inv)
        with self.assertRaises(ValueError):
            issue_credit_invoice(inv)
        with self.assertRaises(ValueError):
            issue_credit_invoice(
                Invoice(kind=Invoice.Kind.CREDIT, order=self.order))

    def test_cancelled_sales_invoice_frees_reissue(self):
        from billing.services import cancel_invoice

        inv = self._issued()
        cancel_invoice(inv)
        inv2 = issue_invoice_for_order(self.order)
        self.assertNotEqual(inv.id, inv2.id)
        self.assertEqual(inv2.kind, "sales")


class CreditDiscountClawbackTests(InvoiceBase):
    """Partial credits must claw back the discount proportionally —
    otherwise the customer is refunded the discounted-away amount."""

    def _setup_two_lines(self, discount_gross=Decimal("3.63"),
                         discount_net=Decimal("3.00"),
                         discount_vat=Decimal("0.63")):
        from checkout.models import OrderDiscount, OrderLine

        OrderLine.objects.create(
            order=self.order, sku="SKU2", name="Product 2",
            unit_net=Decimal("20.00"), vat_rate=Decimal("0.21"),
            qty=1, total_net=Decimal("20.00"),
            total_vat=Decimal("4.20"), total_gross=Decimal("24.20"),
            unit_vat=Decimal("4.20"), unit_gross=Decimal("24.20"),
        )
        OrderDiscount.objects.create(
            order=self.order, kind="manual", name="Nuolaida",
            net=discount_net, vat=discount_vat, gross=discount_gross)

    def test_partial_credit_claws_discount_proportionally(self):
        from billing.services import issue_credit_invoice

        self._setup_two_lines()
        inv = issue_invoice_for_order(self.order)
        # invoice: P1 12.10 + P2 24.20 + shipping 3.63 - discount 3.63
        self.assertEqual(inv.totals["gross"], "36.30")

        line2 = inv.lines.get(sku="SKU2")
        credit = issue_credit_invoice(
            inv, lines=[{"invoice_line_id": line2.id, "qty": 1}])

        # credited products = 24.20 of 36.30 -> 2/3 of the 3.63 discount
        claw = credit.lines.get(line_type="discount")
        self.assertEqual(claw.total_gross, Decimal("2.42"))
        # credit total = -24.20 + 2.42
        self.assertEqual(credit.totals["gross"], "-21.78")

    def test_manual_discount_gross_override(self):
        from billing.services import issue_credit_invoice

        self._setup_two_lines()
        inv = issue_invoice_for_order(self.order)
        line1 = inv.lines.get(sku="SKU1")
        credit = issue_credit_invoice(
            inv,
            lines=[{"invoice_line_id": line1.id, "qty": 1}],
            discount_gross="1.00")
        claw = credit.lines.get(line_type="discount")
        self.assertEqual(claw.total_gross, Decimal("1.00"))
        self.assertEqual(credit.totals["gross"], "-11.10")

    def test_discount_clawback_capped_at_remaining(self):
        from billing.services import issue_credit_invoice

        self._setup_two_lines()
        inv = issue_invoice_for_order(self.order)
        line1 = inv.lines.get(sku="SKU1")
        line2 = inv.lines.get(sku="SKU2")
        with self.assertRaises(ValueError):
            issue_credit_invoice(
                inv, lines=[{"invoice_line_id": line1.id, "qty": 1}],
                discount_gross="99.00")

        # first credit claws 1/3 (1.21); remaining discount = 2.42
        issue_credit_invoice(
            inv, lines=[{"invoice_line_id": line1.id, "qty": 1}])
        credit2 = issue_credit_invoice(
            inv, lines=[{"invoice_line_id": line2.id, "qty": 1}])
        claw2 = credit2.lines.get(line_type="discount")
        self.assertEqual(claw2.total_gross, Decimal("2.42"))

        # fully credited now — nothing left to claw
        with self.assertRaises(ValueError):
            issue_credit_invoice(
                inv, lines=None, discount_gross="0.01")

    def test_discount_only_credit(self):
        from billing.services import issue_credit_invoice

        self._setup_two_lines()
        inv = issue_invoice_for_order(self.order)
        credit = issue_credit_invoice(inv, lines=[], discount_gross="0.50")
        self.assertEqual(credit.totals["gross"], "0.50")
        self.assertEqual(list(credit.lines.values_list(
            "line_type", flat=True)), ["discount"])


class InvoiceLabelsTests(SimpleTestCase):
    def test_lt_only_lithuanian(self):
        from billing.invoice_i18n import invoice_labels

        self.assertEqual(invoice_labels("lt")["buyer"], "Pirkėjas")
        self.assertEqual(invoice_labels("")["buyer"], "Pirkėjas")

    def test_other_language_is_bilingual(self):
        from billing.invoice_i18n import invoice_labels

        self.assertEqual(invoice_labels("pl")["buyer"], "Pirkėjas / Nabywca")
        self.assertEqual(invoice_labels("en-GB")["invoice"], "SĄSKAITA FAKTŪRA / INVOICE")
        self.assertEqual(invoice_labels("en")["phone"], "Tel.")
