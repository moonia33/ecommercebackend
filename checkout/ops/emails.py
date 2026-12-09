from __future__ import annotations

from .shared import *


class OpsEmailTemplateOut(Schema):
    key: str
    title: str
    languages: list[str]


class OpsEmailPreviewOut(Schema):
    key: str
    language_code: str
    subject: str
    body_html: str
    body_text: str


class OpsEmailTestIn(Schema):
    language_code: str = "lt"
    to_email: str = ""


class OpsEmailTestOut(Schema):
    ok: bool
    to_email: str
    outbound_id: int | None = None


def _email_spec(key: str):
    from notifications.emails import EMAILS

    spec = EMAILS.get(key)
    if spec is None:
        raise HttpError(404, "Email template not found")
    return spec


@router.get("/emails", response=list[OpsEmailTemplateOut], auth=_auth)
def ops_email_templates(request):
    _ensure_shop_context_if_strict(request)
    _require_ops_user(request)
    from notifications.emails import EMAIL_LANGUAGES, EMAILS

    return [OpsEmailTemplateOut(key=s.key, title=s.title, languages=list(EMAIL_LANGUAGES))
            for s in EMAILS.values()]


@router.get("/emails/{key}/preview", response=OpsEmailPreviewOut, auth=_auth)
def ops_email_preview(request, key: str, language_code: str = "lt"):
    _ensure_shop_context_if_strict(request)
    _require_ops_user(request)
    spec = _email_spec(key)
    from notifications.emails import render_sample, resolve_language

    lang = resolve_language(language_code, getattr(request, "shop", None))
    r = render_sample(spec.key, language_code=lang, shop=getattr(request, "shop", None))
    return OpsEmailPreviewOut(key=spec.key, language_code=r.language_code, subject=r.subject,
                              body_html=r.body_html, body_text=r.body_text)


@router.post("/emails/{key}/test", response=OpsEmailTestOut, auth=_auth)
def ops_email_test(request, key: str, payload: OpsEmailTestIn):
    _ensure_shop_context_if_strict(request)
    user = _require_ops_user(request)
    spec = _email_spec(key)
    from notifications.services import send_sample_email

    to_email = (payload.to_email or "").strip() or (getattr(user, "email", "") or "")
    res = send_sample_email(template_key=spec.key, to_email=to_email,
                            language_code=payload.language_code,
                            shop=getattr(request, "shop", None))
    if not res.ok:
        raise HttpError(400, res.error or "Email not sent")
    return OpsEmailTestOut(ok=True, to_email=to_email, outbound_id=res.outbound_id)
