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


def _queue(*, to_email: str, template_key: str, language_code: str, subject: str,
           body_text: str, body_html: str, attachments: list[str] | None) -> SendEmailResult:
    outbound = OutboundEmail.objects.create(
        to_email=to_email,
        template_key=template_key,
        language_code=language_code,
        subject=subject[:255],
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


def _failed(*, to_email: str, template_key: str, error: str, **fields) -> SendEmailResult:
    outbound = OutboundEmail.objects.create(
        to_email=str(to_email or "")[:254],
        template_key=template_key,
        subject=str(fields.pop("subject", ""))[:255],
        status=OutboundEmail.Status.FAILED,
        error_message=error[:2000],
        **fields,
    )
    return SendEmailResult(ok=False, outbound_id=outbound.id, error=outbound.error_message)


def _db_template(template_key: str, langs: list[str]):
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
    return template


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
    """Render and queue a customer email.

    Laiškai iš kodo (notifications.emails.EMAILS) – pagrindinis šaltinis.
    DB EmailTemplate naudojamas tik raktams be kodo šablono ir kalboms,
    kurių kodas neturi (pvz. et), jei DB turi tos kalbos šabloną.
    """

    try:
        validate_email(to_email)
    except ValidationError:
        return _failed(to_email=to_email, template_key=template_key,
                       error=f"{INVALID_RECIPIENT_PREFIX}: {to_email!r}")

    from .emails import EMAIL_LANGUAGES, EMAILS, render_email, resolve_language

    requested = normalize_language_code(language_code)
    if template_key in EMAILS and not (
        requested and requested not in EMAIL_LANGUAGES
        and _db_template(template_key, [requested]) is not None
    ):
        lang = resolve_language(requested, shop)
        try:
            rendered = render_email(template_key, context=context, language_code=lang, shop=shop)
        except Exception as exc:
            return _failed(to_email=to_email, template_key=template_key,
                           language_code=lang, error=f"Render failed: {exc}")
        return _queue(to_email=to_email, template_key=template_key, language_code=lang,
                      subject=rendered.subject, body_text=rendered.body_text,
                      body_html=rendered.body_html, attachments=attachments)

    resolved_language_code = requested or get_default_language_code()
    langs = translation_fallback_chain(resolved_language_code, shop=shop)
    template = _db_template(template_key, langs)
    if not template:
        return _failed(to_email=to_email, template_key=template_key,
                       error="Template not found or inactive")

    from .emails.render import legacy_context

    render_ctx: dict[str, Any] = {
        "site_name": getattr(settings, "SITE_NAME", ""),
        "support_email": getattr(settings, "DEFAULT_FROM_EMAIL", ""),
        **legacy_context(context, normalize_language_code(template.language_code), shop),
    }

    try:
        subject = _render_django_template(template.subject, render_ctx).strip()
        body_text = _render_django_template(template.body_text, render_ctx)
        body_html = _render_django_template(
            template.body_html, render_ctx) if template.body_html else ""
    except Exception as exc:
        return _failed(to_email=to_email, template_key=template_key,
                       subject=template.subject, body_text=template.body_text,
                       body_html=template.body_html, error=f"Render failed: {exc}")

    return _queue(to_email=to_email, template_key=template_key,
                  language_code=normalize_language_code(template.language_code),
                  subject=subject, body_text=body_text, body_html=body_html,
                  attachments=attachments)


def send_sample_email(*, template_key: str, to_email: str, language_code: str,
                      shop=None) -> SendEmailResult:
    """Bandomasis laiškas su pavyzdiniais duomenimis (admino peržiūra)."""
    from .emails import EMAILS, render_sample, resolve_language

    to_email = (to_email or "").strip()
    try:
        validate_email(to_email)
    except ValidationError:
        return SendEmailResult(ok=False, outbound_id=None, error=f"{INVALID_RECIPIENT_PREFIX}: {to_email}")
    if template_key not in EMAILS:
        return SendEmailResult(ok=False, outbound_id=None, error=f"Template not found: {template_key}")
    lang = resolve_language(language_code, shop)
    r = render_sample(template_key, language_code=lang, shop=shop)
    return _queue(to_email=to_email, template_key=f"test-{template_key}"[:100], language_code=lang,
                  subject=f"[TEST] {r.subject}", body_text=r.body_text, body_html=r.body_html,
                  attachments=None)
