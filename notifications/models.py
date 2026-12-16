import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class NewsletterSubscriber(models.Model):
    """Newsletter subscription — guest email or linked user.

    Single row per email and shop (case-insensitive via lowercasing at write):
    each shop has its own list and Plunk project.
    `unsubscribed_at` set = opted out; row kept as suppression record so
    a re-import/re-subscribe can reactivate knowingly.
    """

    email = models.EmailField()
    shop = models.ForeignKey(
        "api.Shop", null=True, blank=True, on_delete=models.CASCADE,
        related_name="newsletter_subscribers")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="newsletter_subscriptions")
    source = models.CharField(max_length=60, blank=True, default="")
    is_active = models.BooleanField(default=True)
    subscribed_at = models.DateTimeField(auto_now_add=True)
    unsubscribed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["shop", "email"], name="newsletter_shop_email_uniq"),
            models.UniqueConstraint(fields=["email"], condition=models.Q(shop__isnull=True),
                                    name="newsletter_email_no_shop_uniq"),
        ]

    def __str__(self):
        return f"{self.email} ({'on' if self.is_active else 'off'})"


class EmailTemplate(models.Model):
    key = models.SlugField(max_length=100)
    language_code = models.CharField(max_length=8, default="lt")
    name = models.CharField(max_length=200, blank=True)

    subject = models.CharField(max_length=255)
    body_text = models.TextField(help_text="Django template syntax")
    body_html = models.TextField(blank=True, help_text="Optional HTML body")

    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["key"]
        unique_together = ("key", "language_code")

    def __str__(self) -> str:
        return self.key


class OutboundEmail(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    to_email = models.EmailField()
    template_key = models.SlugField(max_length=100, blank=True)
    language_code = models.CharField(max_length=8, blank=True, default="")
    subject = models.CharField(max_length=255)
    body_text = models.TextField(blank=True)
    body_html = models.TextField(blank=True)

    # Storage-relative file paths attached at send time (e.g. invoice PDFs).
    attachments = models.JSONField(default=list, blank=True)

    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING)
    error_message = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.to_email} [{self.status}]"


class PlunkEvent(models.Model):
    """Outbox įvykiams į Plunk (`POST /v1/track`).

    Pirkėjo užklausa tik įrašo eilutę; siunčia Celery užduotis su
    pakartojimais. `dedupe_key` – įvykis vieną kartą (pvz. `order:5:paid`),
    `collapse_key` – laukiantis įvykis perrašomas naujausiu (krepšelis).
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Laukia"
        SENDING = "sending", "Siunčiama"
        SENT = "sent", "Išsiųsta"
        FAILED = "failed", "Nepavyko"

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    shop = models.ForeignKey("api.Shop", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    event = models.CharField(max_length=80)
    email = models.EmailField()
    subscribed = models.BooleanField(null=True, blank=True)
    data = models.JSONField(default=dict, blank=True)
    dedupe_key = models.CharField(max_length=120, null=True, blank=True, unique=True)
    collapse_key = models.CharField(max_length=120, blank=True, default="", db_index=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["status", "next_attempt_at"])]

    def __str__(self):
        return f"{self.event} → {self.email} ({self.status})"
