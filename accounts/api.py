from __future__ import annotations

import secrets

from django.contrib.auth import authenticate, get_user_model
from django.db import transaction
from django.db import IntegrityError
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone
from django.http import JsonResponse
from ninja import Router
from ninja.errors import HttpError

from api.i18n import get_request_language_code
from notifications.services import send_templated_email

from .auth import JWTAuth
from .jwt_utils import issue_access_token, issue_refresh_token, decode_token
from .models import ConsentType, EmailOTP, UserAddress, UserConsent, UserPhone, UserPickupPoint
from .schemas import (
    AddressCreateIn,
    AddressOut,
    AddressUpdateIn,
    LoginIn,
    ConsentUpdateIn,
    MeUpdateIn,
    MeOut,
    PickupPointSetIn,
    OTPRequestIn,
    OTPVerifyIn,
    RefreshIn,
    RegisterIn,
    StatusOut,
)

router = Router(tags=["auth"])
User = get_user_model()
auth = JWTAuth()


def _normalize_phone(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    for ch in [" ", "-", "(", ")"]:
        s = s.replace(ch, "")

    if s.startswith("+"):
        return s

    # LT convenience: 86xxxxxxx -> +3706xxxxxxx
    if s.startswith("86") and len(s) == 9 and s.isdigit():
        return "+370" + s[1:]

    return s


def _validate_e164(phone: str) -> bool:
    # E.164: + followed by 8..15 digits (max length 16 with +)
    if not phone or not phone.startswith("+"):
        return False
    digits = phone[1:]
    if not digits.isdigit():
        return False
    if len(digits) < 8 or len(digits) > 15:
        return False
    if digits[0] == "0":
        return False
    return True


def _serialize_pickup_point(request, obj: UserPickupPoint | None):
    if not obj:
        return None

    shipping_method_image_url = ""
    try:
        from shipping.models import ShippingMethod

        m = ShippingMethod.objects.filter(code=obj.shipping_method_code, is_active=True).only("image").first()
        img = getattr(m, "image", None) if m else None
        if img and getattr(img, "url", None):
            shipping_method_image_url = request.build_absolute_uri(img.url)
    except Exception:
        shipping_method_image_url = ""

    return {
        "shipping_method_code": obj.shipping_method_code,
        "pickup_point_id": obj.pickup_point_id,
        "pickup_point_name": obj.pickup_point_name,
        "pickup_point_raw": obj.pickup_point_raw or {},
        "country_code": obj.country_code,
        "shipping_method_image_url": shipping_method_image_url,
    }


def _pickup_snapshot_from_dpd(*, pickup_point_id: str):
    from dpd.models import DpdLocker

    locker = DpdLocker.objects.filter(locker_id=pickup_point_id, is_active=True).first()
    if not locker:
        raise HttpError(400, "Invalid pickup_point_id")
    return {
        "pickup_point_name": str(locker.name or "").strip(),
        "pickup_point_raw": locker.raw or {},
        "country_code": str(locker.country_code or "").strip().upper(),
    }



PICKUP_POINT_SNAPSHOT_RESOLVERS = {
    "dpd": _pickup_snapshot_from_dpd,
}


def _cookie_samesite() -> str:
    v = (getattr(settings, "AUTH_COOKIE_SAMESITE", "lax") or "lax").lower()
    if v == "strict":
        return "Strict"
    if v == "none":
        return "None"
    return "Lax"


def _cookie_secure(request) -> bool:
    # Prefer explicit override via settings. Otherwise, use actual request scheme.
    explicit = getattr(settings, "AUTH_COOKIE_SECURE", None)
    if explicit is True or explicit is False:
        return bool(explicit)
    try:
        return bool(request.is_secure())
    except Exception:
        return False


def _cookie_domain():
    return getattr(settings, "AUTH_COOKIE_DOMAIN", None) or None


def _set_auth_cookies(request, response: JsonResponse, *, access: str, refresh: str | None):
    access_name = getattr(settings, "AUTH_COOKIE_ACCESS_NAME", "access_token")
    refresh_name = getattr(settings, "AUTH_COOKIE_REFRESH_NAME", "refresh_token")

    response.set_cookie(
        access_name,
        access,
        httponly=True,
        secure=_cookie_secure(request),
        samesite=_cookie_samesite(),
        domain=_cookie_domain(),
        path="/",
    )
    if refresh is not None:
        response.set_cookie(
            refresh_name,
            refresh,
            httponly=True,
            secure=_cookie_secure(request),
            samesite=_cookie_samesite(),
            domain=_cookie_domain(),
            path="/",
        )


def _clear_auth_cookies(response: JsonResponse):
    access_name = getattr(settings, "AUTH_COOKIE_ACCESS_NAME", "access_token")
    refresh_name = getattr(settings, "AUTH_COOKIE_REFRESH_NAME", "refresh_token")

    response.delete_cookie(access_name, path="/", domain=_cookie_domain())
    response.delete_cookie(refresh_name, path="/", domain=_cookie_domain())


def _generate_numeric_code(length: int) -> str:
    length = max(4, min(int(length), 10))
    max_value = 10**length
    return str(secrets.randbelow(max_value)).zfill(length)


@router.post("/otp/request")
def otp_request(request, payload: OTPRequestIn):
    email = payload.email.strip().lower()
    if not email:
        raise HttpError(400, "Email is required")
    try:
        validate_email(email)
    except ValidationError:
        raise HttpError(400, "Invalid email")

    ttl = int(getattr(settings, "EMAIL_OTP_TTL_MINUTES", 10))
    length = int(getattr(settings, "EMAIL_OTP_CODE_LENGTH", 6))
    cooldown = int(getattr(settings, "EMAIL_OTP_RESEND_COOLDOWN_SECONDS", 30))

    existing = (
        EmailOTP.objects.filter(
            email=email, used_at__isnull=True, expires_at__gt=timezone.now())
        .order_by("-created_at")
        .first()
    )
    if existing and existing.last_sent_at:
        seconds_since = (timezone.now() -
                         existing.last_sent_at).total_seconds()
        if seconds_since < cooldown:
            # Neleidžiam spam'inti, bet neatskleidžiam detalių
            return {"status": "ok"}

    code = _generate_numeric_code(length)

    language_code = get_request_language_code(request)

    result = send_templated_email(
        template_key="auth_otp_code",
        to_email=email,
        context={"code": code, "ttl_minutes": ttl},
        language_code=language_code,
        shop=getattr(request, "shop", None),
    )
    if not result.ok:
        if getattr(settings, "DEBUG", False):
            raise HttpError(503, f"Email sending failed: {result.error}")
        raise HttpError(503, "Email sending failed")

    EmailOTP.objects.create(
        email=email,
        code_hash=make_password(code),
        expires_at=EmailOTP.new_expires_at(ttl),
        last_sent_at=timezone.now(),
    )

    return {"status": "ok"}


@router.post("/otp/verify", response=StatusOut)
def otp_verify(request, payload: OTPVerifyIn):
    email = payload.email.strip().lower()
    code = payload.code.strip()
    if not email or not code:
        raise HttpError(400, "Email and code are required")

    max_attempts = int(getattr(settings, "EMAIL_OTP_MAX_ATTEMPTS", 5))

    otp = (
        EmailOTP.objects.filter(email=email, used_at__isnull=True)
        .order_by("-created_at")
        .first()
    )
    if not otp or otp.is_expired:
        raise HttpError(401, "Invalid code")

    if otp.attempts >= max_attempts:
        raise HttpError(429, "Too many attempts")

    ok = check_password(code, otp.code_hash)
    otp.attempts += 1
    otp.save(update_fields=["attempts"])
    if not ok:
        raise HttpError(401, "Invalid code")

    otp.mark_used()

    user, created = User.objects.get_or_create(
        email=email, defaults={"is_active": True})
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
        _plunk_registered(request, user)

    access = issue_access_token(user_id=user.id)
    refresh = issue_refresh_token(user_id=user.id)
    body = {"status": "ok"}
    if bool(getattr(settings, "AUTH_RETURN_ACCESS_IN_BODY", False)):
        body["access"] = access
    resp = JsonResponse(body)
    _set_auth_cookies(request, resp, access=access, refresh=refresh)

    try:
        from analytics.services import merge_recently_viewed_from_visitor_to_user

        merge_recently_viewed_from_visitor_to_user(request=request, user=user)
    except Exception:
        pass
    return resp


def _plunk_registered(request, user) -> None:
    from notifications import plunk

    plunk.on_commit(plunk.customer_registered, user,
                    lang=get_request_language_code(request), shop=getattr(request, "shop", None))


@router.post("/register", response=StatusOut)
def register(request, payload: RegisterIn):
    try:
        user = User.objects.create_user(
            email=payload.email,
            password=payload.password,
            first_name=payload.first_name or "",
            last_name=payload.last_name or "",
        )
    except IntegrityError:
        raise HttpError(400, "User with this email already exists")
    _plunk_registered(request, user)

    access = issue_access_token(user_id=user.id)
    refresh = issue_refresh_token(user_id=user.id)
    resp = JsonResponse({"status": "ok"})
    _set_auth_cookies(request, resp, access=access, refresh=refresh)

    try:
        from analytics.services import merge_recently_viewed_from_visitor_to_user

        merge_recently_viewed_from_visitor_to_user(request=request, user=user)
    except Exception:
        pass
    return resp


@router.post("/login", response=StatusOut)
def login(request, payload: LoginIn):
    user = authenticate(request, username=payload.email,
                        password=payload.password)
    if user is None:
        raise HttpError(401, "Invalid credentials")

    access = issue_access_token(user_id=user.id)
    refresh = issue_refresh_token(user_id=user.id)
    resp = JsonResponse({"status": "ok"})
    _set_auth_cookies(request, resp, access=access, refresh=refresh)

    try:
        from analytics.services import merge_recently_viewed_from_visitor_to_user

        merge_recently_viewed_from_visitor_to_user(request=request, user=user)
    except Exception:
        pass
    return resp


@router.post("/refresh", response=StatusOut)
def refresh(request, payload: RefreshIn | None = None):
    payload = payload or RefreshIn()
    refresh_token = (payload.refresh or "").strip() if getattr(payload, "refresh", None) else ""
    if not refresh_token:
        try:
            refresh_name = getattr(settings, "AUTH_COOKIE_REFRESH_NAME", "refresh_token")
            refresh_token = (request.COOKIES.get(refresh_name) or "").strip()
        except Exception:
            refresh_token = ""

    if not refresh_token:
        raise HttpError(401, "Invalid refresh token")

    try:
        data = decode_token(refresh_token)
    except Exception:
        raise HttpError(401, "Invalid refresh token")

    if data.get("type") != "refresh":
        raise HttpError(401, "Invalid refresh token")

    user_id = data.get("sub")
    if not user_id:
        raise HttpError(401, "Invalid refresh token")

    access = issue_access_token(user_id=int(user_id))
    body = {"status": "ok"}
    if bool(getattr(settings, "AUTH_RETURN_ACCESS_IN_BODY", False)):
        body["access"] = access
    resp = JsonResponse(body)
    _set_auth_cookies(request, resp, access=access, refresh=None)
    return resp


@router.post("/logout", response=StatusOut)
def logout(request):
    resp = JsonResponse({"status": "ok"})
    _clear_auth_cookies(resp)
    return resp


def _legal_pending(request, user) -> list[dict]:
    from api.shop_context import get_request_shop
    from legal.services import pending_for_user

    items = pending_for_user(
        user, get_request_shop(request), get_request_language_code(request))
    return [i.__dict__ for i in items]


@router.get("/me", response=MeOut, auth=auth)
def me(request):
    user = request.auth

    phones_out = [
        {
            "phone": p.phone,
            "label": p.label,
            "is_primary": bool(p.is_primary),
            "is_verified": bool(p.is_verified),
        }
        for p in user.phones.all().order_by("-is_primary", "phone")
    ]

    addresses_out = [
        {
            "id": a.id,
            "label": a.label,
            "full_name": a.full_name,
            "company": a.company,
            "company_reg_no": a.company_reg_no,
            "company_vat_no": a.company_vat_no,
            "line1": a.line1,
            "city": a.city,
            "postal_code": a.postal_code,
            "country_code": a.country_code,
            "phone": a.phone,
            "is_default_shipping": bool(a.is_default_shipping),
            "is_default_billing": bool(a.is_default_billing),
        }
        for a in user.addresses.all().order_by(
            "-is_default_shipping", "-is_default_billing", "-updated_at"
        )
    ]

    groups_qs = user.get_active_customer_groups().order_by("-priority", "code")
    groups = [
        {
            "code": g.code,
            "name": g.name,
            "priority": g.priority,
            "pricing_type": g.pricing_type,
            "allow_additional_discounts": g.allow_additional_discounts,
            "allow_coupons": g.allow_coupons,
        }
        for g in groups_qs
    ]

    primary = user.get_primary_customer_group()
    primary_out = (
        {
            "code": primary.code,
            "name": primary.name,
            "priority": primary.priority,
            "pricing_type": primary.pricing_type,
            "allow_additional_discounts": primary.allow_additional_discounts,
            "allow_coupons": primary.allow_coupons,
        }
        if primary
        else None
    )

    consent_types = ConsentType.objects.filter(is_active=True).order_by(
        "sort_order", "key"
    )
    existing = {
        uc.consent_type_id: uc
        for uc in UserConsent.objects.filter(user=user, consent_type__in=consent_types)
    }

    consents_out = []
    for ct in consent_types:
        uc = existing.get(ct.id)
        consents_out.append(
            {
                "key": ct.key,
                "name": ct.name,
                "version": ct.version or None,
                "required": bool(ct.is_required),
                "accepted": bool(uc.accepted) if uc else False,
                "accepted_at": uc.accepted_at.isoformat() if uc and uc.accepted_at else None,
                "revoked_at": uc.revoked_at.isoformat() if uc and uc.revoked_at else None,
            }
        )

    pickup_point = None
    try:
        pickup_point = getattr(user, "primary_pickup_point", None)
    except Exception:
        pickup_point = None

    return {
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "customer_groups": groups,
        "primary_customer_group": primary_out,
        "consents": consents_out,
        "legal_pending": _legal_pending(request, user),
        "phones": phones_out,
        "addresses": addresses_out,
        "primary_pickup_point": _serialize_pickup_point(request, pickup_point),
    }


@router.patch("/me", response=MeOut, auth=auth)
def update_me(request, payload: MeUpdateIn | None = None):
    user = request.auth

    payload = payload or MeUpdateIn()

    update_fields: list[str] = []

    if payload.first_name is not None:
        user.first_name = (payload.first_name or "").strip()
        update_fields.append("first_name")
    if payload.last_name is not None:
        user.last_name = (payload.last_name or "").strip()
        update_fields.append("last_name")

    phone_raw = payload.phone
    if phone_raw is not None:
        phone = _normalize_phone(phone_raw)
        if phone and not _validate_e164(phone):
            raise HttpError(400, "Invalid phone (expected E.164, e.g. +3706...)")

        with transaction.atomic():
            if phone:
                UserPhone.objects.filter(user=user, is_primary=True).update(is_primary=False)
                obj, _ = UserPhone.objects.update_or_create(
                    user=user,
                    phone=phone,
                    defaults={"is_primary": True},
                )
                if not obj.is_primary:
                    obj.is_primary = True
                    obj.save(update_fields=["is_primary"])
            else:
                UserPhone.objects.filter(user=user, is_primary=True).update(is_primary=False)

    if update_fields:
        user.save(update_fields=update_fields)

    return me(request)


def _resolve_pickup_point_snapshot(*, shipping_method_code: str, pickup_point_id: str):
    from shipping.models import ShippingMethod

    method = ShippingMethod.objects.filter(code=shipping_method_code, is_active=True).first()
    if not method:
        raise HttpError(400, "Invalid shipping_method_code")
    if not bool(getattr(method, "requires_pickup_point", False)):
        raise HttpError(400, "shipping_method_code does not require pickup point")

    carrier_code = (getattr(method, "carrier_code", "") or "").strip().lower()
    if not carrier_code:
        raise HttpError(400, "shipping_method_code has no carrier_code")

    resolver = PICKUP_POINT_SNAPSHOT_RESOLVERS.get(carrier_code)
    if not resolver:
        raise HttpError(400, "pickup points are not supported for this carrier_code")
    return resolver(pickup_point_id=pickup_point_id)


@router.put("/pickup-point", response=MeOut, auth=auth)
def set_pickup_point(request, payload: PickupPointSetIn):
    user = request.auth
    shipping_method_code = (payload.shipping_method_code or "").strip()
    pickup_point_id = (payload.pickup_point_id or "").strip()
    if not shipping_method_code or not pickup_point_id:
        raise HttpError(400, "shipping_method_code and pickup_point_id are required")

    snap = _resolve_pickup_point_snapshot(
        shipping_method_code=shipping_method_code,
        pickup_point_id=pickup_point_id,
    )

    UserPickupPoint.objects.update_or_create(
        user=user,
        defaults={
            "shipping_method_code": shipping_method_code,
            "pickup_point_id": pickup_point_id,
            "pickup_point_name": snap.get("pickup_point_name", ""),
            "pickup_point_raw": snap.get("pickup_point_raw", {}) or {},
            "country_code": snap.get("country_code", ""),
        },
    )

    return me(request)


@router.delete("/pickup-point", response=MeOut, auth=auth)
def delete_pickup_point(request):
    user = request.auth
    UserPickupPoint.objects.filter(user=user).delete()
    return me(request)


def _serialize_address(a: UserAddress) -> dict:
    return {
        "id": a.id,
        "label": a.label,
        "full_name": a.full_name,
        "company": a.company,
        "company_reg_no": a.company_reg_no,
        "company_vat_no": a.company_vat_no,
        "line1": a.line1,
        "city": a.city,
        "postal_code": a.postal_code,
        "country_code": a.country_code,
        "phone": a.phone,
        "is_default_shipping": bool(a.is_default_shipping),
        "is_default_billing": bool(a.is_default_billing),
    }


@router.get("/addresses", response=list[AddressOut], auth=auth)
def list_addresses(request):
    user = request.auth
    qs = UserAddress.objects.filter(user=user).order_by(
        "-is_default_shipping", "-is_default_billing", "-updated_at"
    )
    return [_serialize_address(a) for a in qs]


def _validate_postal_code(country_code: str, postal_code: str) -> str:
    import re

    pc = (postal_code or "").strip()
    cc = (country_code or "").strip().upper()
    if cc == "PL":
        if re.fullmatch(r"\d{5}", pc):
            return f"{pc[:2]}-{pc[2:]}"
        if not re.fullmatch(r"\d{2}-\d{3}", pc):
            raise HttpError(400, "Invalid PL postal code (expected XX-XXX, e.g. 00-001)")
        return pc
    if cc == "LT":
        if not re.fullmatch(r"(?:LT[-\s]?)?\d{5}", pc, flags=re.IGNORECASE):
            raise HttpError(400, "Invalid LT postal code (expected LT-XXXXX or XXXXX)")
        return pc
    if cc == "LV":
        if not re.fullmatch(r"(?:LV[-\s]?)?\d{4}", pc, flags=re.IGNORECASE):
            raise HttpError(400, "Invalid LV postal code (expected LV-XXXX or XXXX)")
        return pc
    return pc


@router.post("/addresses", response=AddressOut, auth=auth)
def create_address(request, payload: AddressCreateIn):
    from api.shop_context import get_request_country_code

    user = request.auth

    country_code = get_request_country_code(request, payload.country_code)
    if len(country_code) != 2:
        raise HttpError(400, "Invalid country_code")
    postal_code = _validate_postal_code(country_code, payload.postal_code)

    with transaction.atomic():
        if payload.is_default_shipping:
            UserAddress.objects.filter(user=user, is_default_shipping=True).update(
                is_default_shipping=False
            )
        if payload.is_default_billing:
            UserAddress.objects.filter(user=user, is_default_billing=True).update(
                is_default_billing=False
            )

        addr = UserAddress.objects.create(
            user=user,
            label=(payload.label or "").strip(),
            full_name=(payload.full_name or "").strip(),
            company=(payload.company or "").strip(),
            company_reg_no=(payload.company_reg_no or "").strip(),
            company_vat_no=(payload.company_vat_no or "").strip(),
            line1=(payload.line1 or "").strip(),
            city=(payload.city or "").strip(),
            postal_code=postal_code,
            country_code=country_code,
            phone=(payload.phone or "").strip(),
            is_default_shipping=bool(payload.is_default_shipping),
            is_default_billing=bool(payload.is_default_billing),
        )

    return _serialize_address(addr)


@router.patch("/addresses/{address_id}", response=AddressOut, auth=auth)
def update_address(request, address_id: int, payload: AddressUpdateIn):
    user = request.auth
    addr = UserAddress.objects.filter(user=user, id=address_id).first()
    if not addr:
        raise HttpError(404, "Address not found")

    with transaction.atomic():
        if payload.is_default_shipping is True:
            UserAddress.objects.filter(user=user, is_default_shipping=True).exclude(
                id=addr.id
            ).update(is_default_shipping=False)
            addr.is_default_shipping = True
        elif payload.is_default_shipping is False:
            addr.is_default_shipping = False

        if payload.is_default_billing is True:
            UserAddress.objects.filter(user=user, is_default_billing=True).exclude(
                id=addr.id
            ).update(is_default_billing=False)
            addr.is_default_billing = True
        elif payload.is_default_billing is False:
            addr.is_default_billing = False

        if payload.label is not None:
            addr.label = (payload.label or "").strip()
        if payload.full_name is not None:
            addr.full_name = (payload.full_name or "").strip()
        if payload.company is not None:
            addr.company = (payload.company or "").strip()
        if payload.company_reg_no is not None:
            addr.company_reg_no = (payload.company_reg_no or "").strip()
        if payload.company_vat_no is not None:
            addr.company_vat_no = (payload.company_vat_no or "").strip()
        if payload.line1 is not None:
            addr.line1 = (payload.line1 or "").strip()
        if payload.city is not None:
            addr.city = (payload.city or "").strip()
        if payload.country_code is not None:
            cc = (payload.country_code or "").strip().upper()
            if len(cc) != 2:
                raise HttpError(400, "Invalid country_code")
            addr.country_code = cc
        if payload.postal_code is not None or payload.country_code is not None:
            raw_pc = payload.postal_code if payload.postal_code is not None else addr.postal_code
            addr.postal_code = _validate_postal_code(addr.country_code, raw_pc)
        if payload.phone is not None:
            addr.phone = (payload.phone or "").strip()

        addr.save()

    return _serialize_address(addr)


@router.delete("/addresses/{address_id}", auth=auth)
def delete_address(request, address_id: int):
    user = request.auth
    deleted = UserAddress.objects.filter(user=user, id=address_id).delete()[0]
    if not deleted:
        raise HttpError(404, "Address not found")
    return {"status": "ok"}


@router.put("/consents", response=MeOut, auth=auth)
def update_consents(request, payload: ConsentUpdateIn):
    user = request.auth
    updates = payload.items or []

    keys = [i.key.strip() for i in updates if i.key and i.key.strip()]
    consent_types = {
        ct.key: ct
        for ct in ConsentType.objects.filter(is_active=True, key__in=keys)
    }
    unknown = sorted({k for k in keys if k not in consent_types})
    if unknown:
        raise HttpError(400, f"Unknown consent keys: {', '.join(unknown)}")

    for item in updates:
        key = item.key.strip()
        ct = consent_types.get(key)
        if not ct:
            continue
        uc, _ = UserConsent.objects.get_or_create(user=user, consent_type=ct)
        uc.set_status(bool(item.accepted), source="api")

    return me(request)
