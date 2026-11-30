from django.test import TestCase

# Create your tests here.


class TemplateShopFallbackTests(TestCase):
    def test_missing_language_falls_back_to_shop_language(self):
        from types import SimpleNamespace

        from notifications.models import EmailTemplate
        from notifications.services import send_templated_email

        EmailTemplate.objects.create(key="t_shop_fb", language_code="pl", name="pl", subject="PL", body_text="pl")
        EmailTemplate.objects.create(key="t_shop_fb", language_code="lt", name="lt", subject="LT", body_text="lt")
        shop = SimpleNamespace(default_language_code="pl", languages=None)
        res = send_templated_email(template_key="t_shop_fb", to_email="a@example.com", language_code="en", shop=shop)
        from notifications.models import OutboundEmail

        self.assertEqual(OutboundEmail.objects.get(id=res.outbound_id).subject, "PL")
