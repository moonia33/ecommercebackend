"""Newsletter endpoints.

Public subscribe/unsubscribe (footer form) + authed preference toggles
for the account page. subscribe is idempotent and never leaks whether
an email already exists.
"""

from __future__ import annotations

from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.utils import timezone

from ninja import Router, Schema
from ninja.errors import HttpError

from accounts.auth import JWTAuth

from api.i18n import get_request_language_code

from . import plunk
from .models import NewsletterSubscriber

router = Router(tags=["newsletter"])

_auth = JWTAuth()


class SubscribeIn(Schema):
    email: str
    source: str = "footer"


class StatusOut(Schema):
    subscribed: bool
    email: str = ""


class PreferenceIn(Schema):
    subscribed: bool


def _norm_email(raw: str) -> str:
    email = (raw or "").strip().lower()
    try:
        validate_email(email)
    except ValidationError:
        raise HttpError(400, "Invalid email")
    return email


def _shop(request):
    return getattr(request, "shop", None)


def _subscribe(email: str, shop, *, user=None, source: str = "") -> NewsletterSubscriber:
    sub, _ = NewsletterSubscriber.objects.get_or_create(
        email=email,
        shop=shop,
        defaults={"user": user, "source": source[:60]},
    )
    changed = False
    if user is not None and sub.user_id != user.id:
        sub.user = user
        changed = True
    if not sub.is_active:
        sub.is_active = True
        sub.unsubscribed_at = None
        changed = True
    if changed:
        sub.save()
    return sub


def _unsubscribe(email: str, shop) -> bool:
    sub = NewsletterSubscriber.objects.filter(email=email, shop=shop).first()
    if sub is not None and sub.is_active:
        sub.is_active = False
        sub.unsubscribed_at = timezone.now()
        sub.save(update_fields=["is_active", "unsubscribed_at", "updated_at"])
        return True
    return False


def _plunk_signup(request, email: str, user) -> None:
    from legal.services import client_ip

    plunk.on_commit(plunk.newsletter_signup, email, user=user,
                    lang=get_request_language_code(request), shop=_shop(request),
                    ip=client_ip(request) or "", referer=request.META.get("HTTP_REFERER", ""))


def _plunk_unsubscribe(request, email: str) -> None:
    plunk.on_commit(plunk.newsletter_unsubscribed, email,
                    lang=get_request_language_code(request), shop=_shop(request))


@router.post("/subscribe", response=StatusOut)
def subscribe(request, payload: SubscribeIn):
    email = _norm_email(payload.email)
    user = getattr(request, "auth", None) or _optional_user(request)
    sub = _subscribe(email, _shop(request), user=user, source=payload.source)
    _plunk_signup(request, email, user)
    return {"subscribed": True, "email": sub.email}


@router.post("/unsubscribe", response=StatusOut)
def unsubscribe(request, payload: SubscribeIn):
    email = _norm_email(payload.email)
    # Viešas endpoint'as be autentifikacijos: į parduotuvės Plunk projektą
    # perduodamas tik šioje parduotuvėje prenumeravusio adreso atsisakymas.
    if _unsubscribe(email, _shop(request)):
        _plunk_unsubscribe(request, email)
    return {"subscribed": False, "email": email}


def _optional_user(request):
    try:
        cookie_name = "access_token"
        from django.conf import settings
        cookie_name = getattr(settings, "AUTH_COOKIE_ACCESS_NAME", cookie_name)
        token = (request.COOKIES.get(cookie_name) or "").strip()
        if not token:
            return None
        from accounts.jwt_utils import decode_token
        from django.contrib.auth import get_user_model
        payload = decode_token(token)
        if payload.get("type") != "access" or not payload.get("sub"):
            return None
        return get_user_model().objects.filter(
            id=int(payload["sub"]), is_active=True).first()
    except Exception:
        return None


@router.get("/status", response=StatusOut, auth=_auth)
def status(request):
    sub = NewsletterSubscriber.objects.filter(
        email=request.auth.email.lower(), shop=_shop(request)).first()
    return {"subscribed": bool(sub and sub.is_active), "email": request.auth.email}


@router.put("/preference", response=StatusOut, auth=_auth)
def preference(request, payload: PreferenceIn):
    email = request.auth.email.strip().lower()
    if payload.subscribed:
        _subscribe(email, _shop(request), user=request.auth, source="account")
        _plunk_signup(request, email, request.auth)
        return {"subscribed": True, "email": email}
    _unsubscribe(email, _shop(request))
    _plunk_unsubscribe(request, email)
    return {"subscribed": False, "email": email}
