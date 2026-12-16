import json
import re
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings

from notifications.emails import EMAIL_LANGUAGES, EMAILS, render_sample, resolve_language
from notifications.emails.formatting import fdate, money
from notifications.emails.i18n import LOCALE_DIR, load_catalog
from notifications.emails.urls import localize_path, storefront_url
from notifications.models import EmailTemplate, OutboundEmail
from notifications.services import send_templated_email

PLACEHOLDER = re.compile(r"{{\s*([a-z_]+)")


class LocaleCompletenessTests(TestCase):
    """Kiekviena kalba turi visus raktus, kuriuos turi LT – kitaip CI krenta."""

    def test_every_language_has_every_key(self):
        ref = load_catalog("lt")
        self.assertEqual(sorted(p.stem for p in LOCALE_DIR.glob("*.json")), sorted(EMAIL_LANGUAGES))
        for lang in EMAIL_LANGUAGES:
            cat = json.loads((LOCALE_DIR / f"{lang}.json").read_text(encoding="utf-8"))
            for section, strings in ref.items():
                self.assertEqual(sorted(cat.get(section, {})), sorted(strings), f"{lang}.{section}")
                for name, text in strings.items():
                    self.assertTrue(cat[section][name].strip(), f"{lang}.{section}.{name} empty")
                    self.assertEqual(
                        sorted(set(PLACEHOLDER.findall(cat[section][name]))),
                        sorted(set(PLACEHOLDER.findall(text))),
                        f"{lang}.{section}.{name} placeholders differ from lt")

    def test_every_email_has_strings(self):
        ref = load_catalog("lt")
        for key in EMAILS:
            self.assertIn(key, ref)
            for name in ("subject", "preheader", "title"):
                self.assertIn(name, ref[key], f"{key}.{name}")


class RenderSamplesTests(TestCase):
    def test_every_email_renders_in_every_language(self):
        for key in EMAILS:
            for lang in EMAIL_LANGUAGES:
                with self.subTest(key=key, lang=lang):
                    r = render_sample(key, language_code=lang)
                    self.assertTrue(r.subject)
                    self.assertNotIn("{{", r.subject + r.body_text + r.body_html)
                    self.assertNotIn("{%", r.subject + r.body_text + r.body_html)
                    self.assertIn(f'lang="{lang}"', r.body_html)
                    self.assertIn(load_catalog(lang)["common"]["signoff"], r.body_text)

    def test_order_summary_formats_money_per_language(self):
        lt = render_sample("order_paid", language_code="lt")
        en = render_sample("order_paid", language_code="en")
        self.assertIn("114,69\u00a0€", lt.body_text)
        self.assertIn("€114.69", en.body_text)
        self.assertIn("-10,00\u00a0€", lt.body_text)

    def test_html_escapes_context(self):
        from notifications.emails import render_email

        r = render_email("catalog_back_in_stock", language_code="lt", context={
            "product_name": "<script>x</script>", "product_url": "https://e.lt/p/x"})
        self.assertNotIn("<script>", r.body_html)
        self.assertIn("&lt;script&gt;", r.body_html)
        self.assertIn("<script>x</script>", r.body_text)

    def test_team_signoff_uses_shop_site_name(self):
        from api.models import Shop, ShopConfig
        from notifications.emails import render_email

        pl_shop = Shop.objects.create(
            code="ifisher_pl_test",
            name="iFisher.pl",
            primary_domain="ifisher.pl",
            default_language_code="pl",
        )
        ShopConfig.objects.create(shop=pl_shop, site_name="iFisher.pl")
        r = render_email(
            "auth_otp_code",
            language_code="pl",
            shop=pl_shop,
            context={"code": "123456", "ttl_minutes": 10},
        )
        self.assertIn("Zespół iFisher.pl", r.body_text)
        self.assertIn("Zespół iFisher.pl", r.body_html)
        self.assertNotIn("Baltijos Žvynas", r.body_text)
        self.assertNotIn("Baltijos Žvynas", r.body_html)


class LanguageAndUrlTests(TestCase):
    def test_resolve_language(self):
        self.assertEqual(resolve_language("lv"), "lv")
        self.assertEqual(resolve_language("pl-PL"), "pl")
        self.assertEqual(resolve_language("de"), "en")
        self.assertEqual(resolve_language(""), "lt")

    def test_localize_path(self):
        self.assertEqual(localize_path("/paskyra/uzsakymai/5", "lt"), "/paskyra/uzsakymai/5")
        self.assertEqual(localize_path("/paskyra/uzsakymai/5", "lv"), "/account/uzsakymai/5")
        self.assertEqual(localize_path("/paskyrav", "en"), "/paskyrav")
        self.assertEqual(localize_path("/p/slug", "pl"), "/p/slug")

    @override_settings(STOREFRONT_URL="", STOREFRONT_URLS={"lt": "https://bz.lt", "lv": "bz.lv"})
    def test_language_domain(self):
        self.assertEqual(storefront_url("/paskyra/uzsakymai/1", "lv"), "https://bz.lv/account/uzsakymai/1")
        self.assertEqual(storefront_url("/paskyra/uzsakymai/1", "lt"), "https://bz.lt/paskyra/uzsakymai/1")
        # Kalbos be domeno – numatytasis (LT) domenas su LT keliu.
        self.assertEqual(storefront_url("/paskyra/uzsakymai/1", "pl"), "https://bz.lt/paskyra/uzsakymai/1")

    def test_formatting(self):
        self.assertEqual(money(Decimal("1234.5"), "EUR", "lt"), "1\u00a0234,50\u00a0€")
        self.assertEqual(money(Decimal("1234.5"), "EUR", "en"), "€1,234.50")
        self.assertEqual(fdate("2026-12-08", "lv"), "08.12.2026.")
        self.assertEqual(fdate("2026-12-08", "en"), "8 Dec 2026")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   EMAIL_REPLY_TO="pagalba@example.com")
class SendFromCodeTests(TestCase):
    def test_code_template_wins_over_db_row(self):
        EmailTemplate.objects.update_or_create(
            key="auth_otp_code", language_code="lv",
            defaults={"subject": "DB", "body_text": "db", "is_active": True})
        with patch("config.celery.safe_delay"):
            res = send_templated_email(template_key="auth_otp_code", to_email="a@example.com",
                                       context={"code": "123456", "ttl_minutes": 10},
                                       language_code="lv")
        out = OutboundEmail.objects.get(id=res.outbound_id)
        self.assertEqual(out.subject, "123456 – pieteikšanās kods")
        self.assertEqual(out.language_code, "lv")
        self.assertIn("<html", out.body_html)

    def test_db_template_used_for_language_without_code_locale(self):
        EmailTemplate.objects.update_or_create(
            key="order_shipped", language_code="et",
            defaults={"subject": "ET {{ order_id }}", "body_text": "et", "is_active": True})
        with patch("config.celery.safe_delay"):
            res = send_templated_email(template_key="order_shipped", to_email="a@example.com",
                                       context={"order_id": 7}, language_code="et")
        self.assertEqual(OutboundEmail.objects.get(id=res.outbound_id).subject, "ET 7")

    @override_settings(STOREFRONT_URLS={}, STOREFRONT_URL="https://bz.example")
    def test_db_template_gets_order_url(self):
        EmailTemplate.objects.update_or_create(
            key="order_paid", language_code="et",
            defaults={"subject": "ET {{ order_id }}", "body_text": "{{ order_url }}", "is_active": True})

        class FakeOrder:
            id = 9
            currency = "EUR"

        with patch("config.celery.safe_delay"):
            res = send_templated_email(template_key="order_paid", to_email="a@example.com",
                                       context={"order": FakeOrder()}, language_code="et")
        out = OutboundEmail.objects.get(id=res.outbound_id)
        self.assertEqual(out.subject, "ET 9")
        self.assertEqual(out.body_text, "https://bz.example/paskyra/uzsakymai/9")

    def test_unknown_language_falls_back_to_english_code_template(self):
        with patch("config.celery.safe_delay"):
            res = send_templated_email(template_key="order_delayed", to_email="a@example.com",
                                       context={"order_id": 7}, language_code="de")
        out = OutboundEmail.objects.get(id=res.outbound_id)
        self.assertEqual(out.language_code, "en")
        self.assertEqual(out.subject, "Order #7 is delayed")

    def test_reply_to_and_auto_headers(self):
        from django.core import mail

        from notifications.tasks import send_email_task

        out = OutboundEmail.objects.create(to_email="a@example.com", subject="s", body_text="b")
        send_email_task.apply(args=[out.id]).get()
        msg = mail.outbox[-1]
        self.assertEqual(msg.reply_to, ["pagalba@example.com"])
        self.assertEqual(msg.extra_headers["Auto-Submitted"], "auto-generated")
