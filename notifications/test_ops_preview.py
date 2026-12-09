from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from accounts.jwt_utils import issue_access_token
from accounts.models import User
from api.models import Shop
from notifications.emails import EMAILS
from notifications.models import OutboundEmail


@override_settings(ALLOWED_HOSTS=["*"], SHOP_CONTEXT_ENABLED=True, SHOP_CONTEXT_STRICT=True)
class OpsEmailPreviewTests(TestCase):
    def setUp(self):
        Shop.objects.create(code="ops", name="Ops", primary_domain="ops.local",
                            default_language_code="lt", is_active=True)
        self.staff = User.objects.create_user(email="staff@example.com", password="x", is_staff=True)
        self.user = User.objects.create_user(email="user@example.com", password="x")
        self.client = Client()

    def _as(self, user):
        self.client.cookies["access_token"] = issue_access_token(user_id=user.id)

    def test_requires_staff(self):
        self.assertEqual(self.client.get("/api/v1/ops/emails", HTTP_HOST="ops.local").status_code, 401)
        self._as(self.user)
        self.assertEqual(self.client.get("/api/v1/ops/emails", HTTP_HOST="ops.local").status_code, 403)
        res = self.client.post("/api/v1/ops/emails/order_paid/test", data={},
                               content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 403)
        self.assertFalse(OutboundEmail.objects.exists())

    def test_list_and_preview(self):
        self._as(self.staff)
        keys = [t["key"] for t in self.client.get("/api/v1/ops/emails", HTTP_HOST="ops.local").json()]
        self.assertEqual(set(keys), set(EMAILS))
        res = self.client.get("/api/v1/ops/emails/order_paid/preview?language_code=pl", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200)
        out = res.json()
        self.assertEqual(out["language_code"], "pl")
        self.assertIn("<html", out["body_html"])
        self.assertTrue(out["body_text"].strip())
        self.assertEqual(self.client.get("/api/v1/ops/emails/nope/preview",
                                         HTTP_HOST="ops.local").status_code, 404)

    def test_test_send_defaults_to_staff_email(self):
        self._as(self.staff)
        with patch("config.celery.safe_delay"):
            res = self.client.post("/api/v1/ops/emails/payment_reminder/test",
                                   data={"language_code": "lv"},
                                   content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 200, res.content)
        mail = OutboundEmail.objects.get(id=res.json()["outbound_id"])
        self.assertEqual((mail.to_email, mail.template_key, mail.language_code),
                         ("staff@example.com", "test-payment_reminder", "lv"))
        self.assertTrue(mail.subject.startswith("[TEST] "))

    def test_test_send_rejects_bad_address(self):
        self._as(self.staff)
        res = self.client.post("/api/v1/ops/emails/order_paid/test", data={"to_email": "x@"},
                               content_type="application/json", HTTP_HOST="ops.local")
        self.assertEqual(res.status_code, 400)
