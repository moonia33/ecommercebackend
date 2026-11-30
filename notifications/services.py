from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.template import Context, Engine

from api.i18n import get_default_language_code, normalize_language_code, translation_fallback_chain

from .models import EmailTemplate, OutboundEmail


# Nuolatinės klaidos: retry_failed_emails_task jų nebando siųsti iš naujo.
INVALID_RECIPIENT_PREFIX = "Invalid recipient"
RECIPIENT_REFUSED_PREFIX = "Recipient refused"
PERMANENT_ERROR_PREFIXES = (
    "Template not found",
    "Render failed",
    INVALID_RECIPIENT_PREFIX,
    RECIPIENT_REFUSED_PREFIX,
)


@dataclass(frozen=True)
class SendEmailResult:
    ok: bool
    outbound_id: int | None
    error: str | None = None


def _render_django_template(source: str, context: dict[str, Any]) -> str:
    engine = Engine.get_default()
    template = engine.from_string(source)
    return template.render(Context(context))


def send_templated_email(
    *,
    template_key: str,
    to_email: str,
    context: dict[str, Any] | None = None,
    from_email: str | None = None,
    language_code: str | None = None,
    shop=None,
    attachments: list[str] | None = None,
) -> SendEmailResult:
    """Send an email based on a DB-stored template.

    Returns success flag + OutboundEmail log id.
    """

    try:
        validate_email(to_email)
    except ValidationError:
        outbound = OutboundEmail.objects.create(
            to_email=str(to_email or "")[:254],
            template_key=template_key,
            subject="",
            status=OutboundEmail.Status.FAILED,
            error_message=f"{INVALID_RECIPIENT_PREFIX}: {to_email!r}"[:500],
        )
        return SendEmailResult(ok=False, outbound_id=outbound.id, error=outbound.error_message)

    resolved_language_code = normalize_language_code(language_code) or get_default_language_code()
    langs = translation_fallback_chain(resolved_language_code, shop=shop)
    templates = list(
        EmailTemplate.objects.filter(
            key=template_key,
            is_active=True,
            language_code__in=langs,
        )
    )
    order_index = {lang: i for i, lang in enumerate(langs)}
    template = None
    best_idx = 10_000
    for t in templates:
        idx = order_index.get(normalize_language_code(getattr(t, "language_code", "")), 10_000)
        if idx < best_idx:
            template = t
            best_idx = idx
    if not template:
        outbound = OutboundEmail.objects.create(
            to_email=to_email,
            template_key=template_key,
            subject="",
            status=OutboundEmail.Status.FAILED,
            error_message="Template not found or inactive",
        )
        return SendEmailResult(ok=False, outbound_id=outbound.id, error=outbound.error_message)

    render_ctx: dict[str, Any] = {
        "site_name": getattr(settings, "SITE_NAME", ""),
        "support_email": getattr(settings, "DEFAULT_FROM_EMAIL", ""),
        **(context or {}),
    }

    try:
        subject = _render_django_template(template.subject, render_ctx).strip()
        body_text = _render_django_template(template.body_text, render_ctx)
        body_html = _render_django_template(
            template.body_html, render_ctx) if template.body_html else ""
    except Exception as exc:
        outbound = OutboundEmail.objects.create(
            to_email=to_email,
            template_key=template_key,
            subject=template.subject,
            body_text=template.body_text,
            body_html=template.body_html,
            status=OutboundEmail.Status.FAILED,
            error_message=f"Render failed: {exc}",
        )
        return SendEmailResult(ok=False, outbound_id=outbound.id, error=outbound.error_message)

    outbound = OutboundEmail.objects.create(
        to_email=to_email,
        template_key=template_key,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        attachments=list(attachments or []),
        status=OutboundEmail.Status.PENDING,
    )

    from config.celery import safe_delay
    from notifications.tasks import send_email_task
    # If the broker is down, the email stays PENDING and is picked up by the
    # periodic retry_failed_emails_task sweep.
    safe_delay(send_email_task, outbound.id)
    return SendEmailResult(ok=True, outbound_id=outbound.id)
