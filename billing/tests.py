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


class GiftCardInvoiceTests(InvoiceBase):
    """Dovanų kortelė – ne sąskaitoje; jai išrašomas priėmimo–perdavimo aktas."""

    def setUp(self):
        super().setUp()
        from catalog.models import Product, TaxClass, Variant
        tax, _ = TaxClass.objects.get_or_create(
            code="standard", defaults={"name": "Standard"})
        product = Product.objects.create(
            sku="GC-50", name="Dovanų kortelė", slug="dovanu-kortele-inv",
            tax_class=tax, is_active=True, is_gift_card=True)
        self.gc_variant = Variant.objects.create(
            product=product, sku="GC-50-V", name="50 €",
            price_eur="41.32", is_active=True)

    def _add_gc_line(self, order, qty=1):
        return OrderLine.objects.create(
            order=order, variant=self.gc_variant, sku="GC-50-V",
            name="Dovanų kortelė 50 €", unit_net=Decimal("41.32"),
            vat_rate=Decimal("0.21"), qty=qty,
            total_net=Decimal("41.32") * qty, total_vat=Decimal("8.68") * qty,
            total_gross=Decimal("50.00") * qty, unit_vat=Decimal("8.68"),
            unit_gross=Decimal("50.00"))

    def _issue_cards(self, order):
        from giftcards.services import issue_cards_for_paid_order
        return issue_cards_for_paid_order(order=order)

    def test_mixed_order_invoice_excludes_gift_card_lines(self):
        self._add_gc_line(self.order, qty=2)
        inv = issue_invoice_for_order(self.order)
        names = [ln.name for ln in inv.lines.all()]
        self.assertEqual(names, ["Product 1", "Pristatymas"])
        self.assertEqual(inv.totals["gross"], "15.73")

    def test_gift_card_only_order_gets_no_invoice(self):
        order = Order.objects.create(
            user=self.user, shop=self.shop, status=Order.Status.PROCESSING,
            payment_status=Order.PaymentStatus.PAID, currency="EUR",
            country_code="LT")
        self._add_gc_line(order)
        self.assertIsNone(issue_invoice_for_order(order))
        self.assertFalse(Invoice.objects.filter(order=order).exists())

    def test_invoice_task_skips_gift_card_only_order(self):
        from billing.tasks import issue_invoice_task
        order = Order.objects.create(
            user=self.user, shop=self.shop, status=Order.Status.PROCESSING,
            payment_status=Order.PaymentStatus.PAID, currency="EUR",
            country_code="LT")
        self._add_gc_line(order)
        self.assertIsNone(issue_invoice_task.apply(args=[order.id]).get())
        self.assertFalse(Invoice.objects.filter(order=order).exists())

    def test_discount_fully_on_invoiced_lines(self):
        """Nuolaidos dovanų kortelėms netaikomos – visa nuolaida tenka prekėms."""
        from checkout.models import OrderDiscount
        self._add_gc_line(self.order)  # 50.00 gross vs product 12.10
        OrderDiscount.objects.create(
            order=self.order, kind=OrderDiscount.Kind.COUPON, code="X",
            name="Kuponas", net=Decimal("1.00"), vat=Decimal("0.21"),
            gross=Decimal("1.21"))
        inv = issue_invoice_for_order(self.order)
        disc = inv.lines.get(line_type="discount")
        self.assertEqual(disc.total_gross, Decimal("-1.21"))

    def test_gift_card_act_issued_once_with_masked_codes(self):
        from billing.services import issue_gift_card_act_for_order
        self._add_gc_line(self.order, qty=2)
        cards = self._issue_cards(self.order)
        act = issue_gift_card_act_for_order(self.order)
        year = timezone.localdate().year
        self.assertEqual(act.number, f"PPA-{year}-0001")
        self.assertEqual(act.total, Decimal("100.00"))
        self.assertEqual(len(act.items), 2)
        for item, card in zip(act.items, cards):
            self.assertNotIn(card.code, item["code_masked"])
            self.assertTrue(item["code_masked"].endswith(card.code[-4:]))
        self.assertEqual(
            issue_gift_card_act_for_order(self.order).id, act.id)

    def test_no_act_without_cards(self):
        from billing.services import issue_gift_card_act_for_order
        self.assertIsNone(issue_gift_card_act_for_order(self.order))

    def test_act_emailed_to_buyer_and_accounting_once(self):
        from billing.services import (
            issue_gift_card_act_for_order,
            send_gift_card_act_emails,
        )
        profile = self.shop.billing_profile
        profile.accounting_email = "buhalterija@example.com"
        profile.save()
        self._add_gc_line(self.order)
        self._issue_cards(self.order)
        act = issue_gift_card_act_for_order(self.order)
        act.pdf.name = f"gift_card_acts/2026/{act.number}.pdf"
        act.save(update_fields=["pdf"])

        res = send_gift_card_act_emails(act)
        self.assertEqual(res, {"buyer": True, "accounting": True})
        sent = OutboundEmail.objects.filter(template_key="gift_card_act_issued")
        self.assertEqual(
            sorted(sent.values_list("to_email", flat=True)),
            ["buhalterija@example.com", "buyer@example.com"])
        self.assertEqual(
            sent.first().attachments, [f"private:{act.pdf.name}"])

        # Antras kvietimas (pvz. Celery retry) nesiunčia dar kartą.
        res = send_gift_card_act_emails(act)
        self.assertEqual(res, {"buyer": False, "accounting": False})
        self.assertEqual(sent.count(), 2)

    def test_act_templates_seeded(self):
        for lang in ("lt", "en", "pl", "lv", "et"):
            self.assertTrue(
                EmailTemplate.objects.filter(
                    key="gift_card_act_issued", language_code=lang).exists(),
                lang)

    def test_finalize_paid_order_queues_act_task(self):
        from checkout.services import finalize_paid_order
        self._add_gc_line(self.order)
        with patch("config.celery.safe_delay") as mock_delay:
            with self.captureOnCommitCallbacks(execute=True):
                finalize_paid_order(order_id=self.order.id)
        tasks = [c.args[0].name for c in mock_delay.call_args_list]
        self.assertIn("billing.tasks.issue_gift_card_act_task", tasks)


class GiftCardActLabelsTests(SimpleTestCase):
    def test_lt_only_and_bilingual(self):
        from billing.invoice_i18n import gift_card_act_labels
        lt = gift_card_act_labels("lt")
        self.assertEqual(
            lt["title"], "DOVANŲ KORTELIŲ PRIĖMIMO–PERDAVIMO AKTAS")
        self.assertNotIn("statement_tr", lt)
        en = gift_card_act_labels("en")
        self.assertIn(" / GIFT CARD HANDOVER CERTIFICATE", en["title"])
        self.assertTrue(en["statement_tr"].startswith("The seller"))


class SplitShipmentInvoiceTests(InvoiceBase):
    """Siunčiant atskirai (BZ-43) – sąskaita kiekvienai siuntai ją įteikus."""

    def setUp(self):
        super().setUp()
        from checkout.models import Shipment, ShipmentLine

        self.line1 = self.order.lines.get(sku="SKU1")
        self.line2 = OrderLine.objects.create(
            order=self.order, sku="SKU2", name="Product 2",
            unit_net=Decimal("20.00"), vat_rate=Decimal("0.21"),
            qty=1, total_net=Decimal("20.00"),
            total_vat=Decimal("4.20"), total_gross=Decimal("24.20"),
            unit_vat=Decimal("4.20"), unit_gross=Decimal("24.20"),
        )
        parcel = {"currency": "EUR", "net": "3.00", "vat": "0.63", "gross": "3.63"}
        Order.objects.filter(id=self.order.id).update(
            shipping_preference="split", shipping_charged_parcels=2,
            shipping_groups=[
                {"key": "local", "line_ids": [self.line1.id], "shipping": parcel},
                {"key": "remote", "line_ids": [self.line2.id], "shipping": parcel},
            ],
            items_net=Decimal("30.00"), items_vat=Decimal("6.30"),
            items_gross=Decimal("36.30"),
            shipping_net=Decimal("6.00"), shipping_vat=Decimal("1.26"),
            shipping_gross=Decimal("7.26"),
            total_net=Decimal("36.00"), total_vat=Decimal("7.56"),
            total_gross=Decimal("43.56"))
        self.order.refresh_from_db()
        self.s1 = Shipment.objects.create(order=self.order, kind="outbound")
        ShipmentLine.objects.create(shipment=self.s1, order_line=self.line1, qty=1)
        self.s2 = Shipment.objects.create(order=self.order, kind="outbound")
        ShipmentLine.objects.create(shipment=self.s2, order_line=self.line2, qty=1)

    def test_invoice_per_shipment(self):
        from billing.services import issue_invoice_for_shipment

        inv1 = issue_invoice_for_shipment(self.s1)
        self.assertEqual(inv1.shipment_id, self.s1.id)
        self.assertEqual([ln.name for ln in inv1.lines.all()], ["Product 1", "Pristatymas"])
        self.assertEqual(inv1.totals["gross"], "15.73")
        self.assertEqual(issue_invoice_for_shipment(self.s1).id, inv1.id)

        inv2 = issue_invoice_for_shipment(self.s2)
        self.assertNotEqual(inv1.number, inv2.number)
        self.assertEqual([ln.name for ln in inv2.lines.all()], ["Product 2", "Pristatymas"])
        self.assertEqual(
            Decimal(inv1.totals["gross"]) + Decimal(inv2.totals["gross"]),
            self.order.total_gross)

    def test_discount_split_sums_to_order_discount(self):
        from billing.services import issue_invoice_for_shipment
        from checkout.models import OrderDiscount

        OrderDiscount.objects.create(
            order=self.order, kind="manual", name="Nuolaida",
            net=Decimal("3.00"), vat=Decimal("0.63"), gross=Decimal("3.63"))
        inv1 = issue_invoice_for_shipment(self.s1)
        inv2 = issue_invoice_for_shipment(self.s2)
        disc = [Decimal(ln.total_gross) for inv in (inv1, inv2)
                for ln in inv.lines.filter(line_type="discount")]
        self.assertEqual(len(disc), 2)
        self.assertEqual(sum(disc), Decimal("-3.63"))

    def test_same_named_discounts_sum_to_order_discount(self):
        from billing.services import issue_invoice_for_shipment
        from checkout.models import OrderDiscount

        for net, vat, gross in (("1.00", "0.21", "1.21"), ("2.00", "0.42", "2.42")):
            OrderDiscount.objects.create(
                order=self.order, kind="manual", name="Nuolaida",
                net=Decimal(net), vat=Decimal(vat), gross=Decimal(gross))
        inv1 = issue_invoice_for_shipment(self.s1)
        inv2 = issue_invoice_for_shipment(self.s2)
        disc = [Decimal(ln.total_gross) for inv in (inv1, inv2)
                for ln in inv.lines.filter(line_type="discount")]
        self.assertEqual(sum(disc), Decimal("-3.63"))

    def test_group_shipping_billed_once_across_its_parcels(self):
        from billing.services import issue_invoice_for_shipment
        from checkout.models import Shipment, ShipmentLine

        line3 = OrderLine.objects.create(
            order=self.order, sku="SKU3", name="Product 3",
            unit_net=Decimal("10.00"), vat_rate=Decimal("0.21"),
            qty=1, total_net=Decimal("10.00"),
            total_vat=Decimal("2.10"), total_gross=Decimal("12.10"),
            unit_vat=Decimal("2.10"), unit_gross=Decimal("12.10"),
        )
        groups = self.order.shipping_groups
        groups[0]["line_ids"].append(line3.id)
        Order.objects.filter(id=self.order.id).update(shipping_groups=groups)
        self.order.refresh_from_db()
        s3 = Shipment.objects.create(order=self.order, kind="outbound")
        ShipmentLine.objects.create(shipment=s3, order_line=line3, qty=1)
        issue_invoice_for_shipment(self.s1)
        inv3 = issue_invoice_for_shipment(s3)
        inv2 = issue_invoice_for_shipment(self.s2)
        self.assertFalse(inv3.lines.filter(line_type="shipping").exists())
        self.assertEqual(
            inv2.lines.get(line_type="shipping").total_gross, Decimal("3.63"))

    def test_relabelled_shipment_keeps_its_invoice(self):
        from billing.services import issue_invoice_for_shipment
        from checkout.ops.shared import _fork_labelled_shipment

        self.s1.status = "packed"
        self.s1.save()
        inv1 = issue_invoice_for_shipment(self.s1)
        fresh = _fork_labelled_shipment(self.s1)
        inv1.refresh_from_db()
        self.assertEqual(inv1.shipment_id, fresh.id)
        self.assertEqual(issue_invoice_for_shipment(fresh).id, inv1.id)

    def test_last_shipment_takes_shipping_remainder(self):
        from billing.services import issue_invoice_for_shipment

        # Ops pakeitė vežėją – užsakymo pristatymas nebeatitinka nuotraukos.
        Order.objects.filter(id=self.order.id).update(
            shipping_net=Decimal("8.00"), shipping_vat=Decimal("1.68"),
            shipping_gross=Decimal("9.68"))
        self.order.refresh_from_db()
        issue_invoice_for_shipment(self.s1)
        inv2 = issue_invoice_for_shipment(self.s2)
        self.assertEqual(
            inv2.lines.get(line_type="shipping").total_gross, Decimal("6.05"))

    def test_delivered_shipment_dispatches_invoice_task(self):
        from billing.tasks import issue_shipment_invoice_task

        with patch("config.celery.safe_delay") as delay, \
                self.captureOnCommitCallbacks(execute=True):
            self.s1.status = "delivered"
            self.s1.save()
        delay.assert_called_once_with(issue_shipment_invoice_task, self.s1.id)

    def test_order_invoice_task_issues_per_delivered_shipment(self):
        from billing.tasks import issue_invoice_task

        self.s1.status = "delivered"
        self.s1.save()
        with patch("billing.services.send_invoice_email"), \
                patch("billing.services.ensure_invoice_pdf"):
            issue_invoice_task.apply(args=[self.order.id]).get()
        invs = list(Invoice.objects.filter(order=self.order, kind="sales"))
        self.assertEqual([i.shipment_id for i in invs], [self.s1.id])

    def test_return_window_from_shipment_delivery(self):
        from datetime import timedelta

        from checkout.returns import create_return

        self.s1.status = "delivered"
        self.s1.delivered_at = timezone.now() - timedelta(days=40)
        self.s1.save()
        self.s2.status = "delivered"
        self.s2.save()
        with self.assertRaises(ValueError):
            create_return(self.order, lines=[{"order_line_id": self.line1.id, "qty": 1}])
        ret = create_return(self.order, lines=[{"order_line_id": self.line2.id, "qty": 1}])
        self.assertEqual(ret.lines.count(), 1)

    def test_return_window_from_locker_pickup_not_arrival(self):
        from datetime import timedelta

        from checkout.returns import create_return

        self.s1.status = "at_pickup_point"
        self.s1.arrived_at = timezone.now() - timedelta(days=40)
        self.s1.save()
        self.s1.status = "delivered"
        self.s1.save()
        self.assertIsNotNone(self.s1.delivered_at)
        ret = create_return(self.order, lines=[{"order_line_id": self.line1.id, "qty": 1}])
        self.assertEqual(ret.lines.count(), 1)

    def test_return_credits_the_shipment_invoice(self):
        from billing.services import issue_invoice_for_shipment
        from checkout.returns import create_return, credit_return, receive_return

        issue_invoice_for_shipment(self.s1)
        inv2 = issue_invoice_for_shipment(self.s2)
        ret = create_return(self.order, lines=[{"order_line_id": self.line2.id, "qty": 1}])
        receive_return(ret, items=[{"return_line_id": ret.lines.get().id, "qty": 1}])
        credit = credit_return(ret)
        self.assertEqual(credit.credit_of_id, inv2.id)
        self.assertEqual(credit.shipment_id, self.s2.id)
