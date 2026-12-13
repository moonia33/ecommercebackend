from django.conf import settings
from django.db import models


class NewsletterSubscriber(models.Model):
    """Newsletter subscription — guest email or linked user.

    Single row per email (case-insensitive via lowercasing at write).
    `unsubscribed_at` set = opted out; row kept as suppression record so
    a re-import/re-subscribe can reactivate knowingly.
    """

    email = models.EmailField(unique=True)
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
