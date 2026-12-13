"""Inbank e-POS (redirect) integration — Partner API v2 (LT).

The contract mirrors the live Inbank PrestaShop module (v2.6.4): snake_case
payloads, ``pos_sessions`` / ``calculations`` / ``contracts`` endpoints.

Auth: Bearer API key. Shop identified by UUID in the URL path.
Callbacks (and the customer return) are form posts (message, hmac,
timestamp); the HMAC is SHA512 over "{timestamp}.{message}" keyed by the
API key.

Settings:
    INBANK_API_URL          https://demo-api.inbank.lt/partner/v2 (prod:
                            https://api.inbank.lt/partner/v2)
    INBANK_API_KEY          secret Bearer key
    INBANK_SHOP_UUID        shop UUID for URL paths
    INBANK_PRODUCT_CODE     product code(s), comma-separated; first = default
    INBANK_LOCALE           lt-lt (default)
    INBANK_PAYMENT_DAY      default payment day for calculations (5)
    INBANK_MERCHANT_NAME / INBANK_MERCHANT_DOMAIN
    INBANK_RETURN_URL / INBANK_CANCEL_URL / INBANK_CALLBACK_URL
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urljoin

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class InbankError(Exception):
    def __init__(self, message: str, *, status: int | None = None,
                 codes: list[str] | None = None):
        super().__init__(message)
        self.status = status
        self.codes = codes or []


def api_url() -> str:
    return (
        getattr(settings, "INBANK_API_URL", "")
        or "https://demo-api.inbank.lt/partner/v2"
    ).rstrip("/") + "/"


def api_key() -> str:
    return (getattr(settings, "INBANK_API_KEY", "") or "").strip()


def shop_uuid() -> str:
    return (getattr(settings, "INBANK_SHOP_UUID", "") or "").strip()


def product_codes() -> list[str]:
    raw = getattr(settings, "INBANK_PRODUCT_CODE", "") or ""
    return [c.strip() for c in str(raw).split(",") if c.strip()]


def product_code() -> str:
    codes = product_codes()
    return codes[0] if codes else ""


def payment_day() -> int:
    try:
        return int(getattr(settings, "INBANK_PAYMENT_DAY", 5) or 5)
    except (TypeError, ValueError):
        return 5


def is_configured() -> bool:
    return bool(api_key() and shop_uuid() and product_code())


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {api_key()}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _shop_url(path: str) -> str:
    return urljoin(api_url(), f"shops/{shop_uuid()}/{path.lstrip('/')}")


def _handle(resp) -> dict | list:
    if resp.status_code >= 400:
        codes: list[str] = []
        try:
            body = resp.json()
            msg = body.get("message") if isinstance(body, dict) else None
            if isinstance(msg, list):
                codes = [str(c) for c in msg]
            elif isinstance(body, dict) and isinstance(body.get("errors"), list):
                codes = [str(c) for c in body["errors"]]
        except ValueError:
            pass
        raise InbankError(
            f"Inbank {resp.status_code}: {resp.text[:300]}",
            status=resp.status_code, codes=codes)
    if not resp.content:
        return {}
    try:
        return resp.json()
    except ValueError as exc:
        raise InbankError("Inbank returned non-JSON response") from exc


def _post(path: str, payload: dict | None = None) -> dict:
    try:
        resp = requests.post(
            _shop_url(path), headers=_headers(),
            data=json.dumps(payload or {}), timeout=30)
    except requests.RequestException as exc:
        raise InbankError(f"Inbank request failed: {exc}") from exc
    return _handle(resp)


def _get(path: str, params: dict | None = None):
    try:
        resp = requests.get(
            _shop_url(path), headers=_headers(), params=params, timeout=30)
    except requests.RequestException as exc:
        raise InbankError(f"Inbank request failed: {exc}") from exc
    return _handle(resp)


@dataclass
class PosSession:
    uuid: str
    redirect_url: str
    status: str
    raw: dict


def _locale(locale: str | None) -> str:
    loc = (getattr(settings, "INBANK_LOCALE", "") or locale or "lt-lt")
    return str(loc).strip().lower()


def create_pos_session(*, order, locale: str = "lt-lt",
                       product_code_override: str | None = None) -> PosSession:
    """POST /shops/{uuid}/pos_sessions -> customer redirect to e-POS."""
    site = (getattr(settings, "INBANK_MERCHANT_DOMAIN", "") or "").strip()
    if not site:
        site = (getattr(settings, "STOREFRONT_URL", "") or "").strip()
    site = site.rstrip("/")

    code = (product_code_override or "").strip()
    if not code or code not in product_codes():
        code = product_code()

    user = getattr(order, "user", None)
    email = (getattr(user, "email", "") or "").strip()
    first_name = (getattr(user, "first_name", "") or "").strip()
    last_name = (getattr(user, "last_name", "") or "").strip()
    if not (first_name or last_name):
        parts = (getattr(order, "shipping_full_name", "") or "").split()
        if parts:
            first_name, last_name = parts[0], " ".join(parts[1:])
    phone = (getattr(order, "shipping_phone", "") or "").strip()

    payload = {
        "product_code": code,
        "total_amount": str(Decimal(order.total_gross).quantize(Decimal("0.01"))),
        "currency": (order.currency or "EUR").upper(),
        "locale": _locale(locale),
        "purchase": {
            "purchase_reference": str(order.id),
            "merchant": {
                "merchant_name": (
                    getattr(settings, "INBANK_MERCHANT_NAME", "")
                    or "Baltijos žvynas"),
                "merchant_domain_name": site,
                "merchant_order_reference": str(order.id),
            },
        },
        "partner_urls": {
            "return_url": getattr(settings, "INBANK_RETURN_URL", ""),
            "cancel_url": getattr(settings, "INBANK_CANCEL_URL", ""),
            "callback_url": getattr(settings, "INBANK_CALLBACK_URL", ""),
        },
        "origin": {"value": "plugin", "detail": "django-ecommerce"},
    }
    if first_name or last_name:
        payload["customer_data"] = {
            "first_name": first_name, "last_name": last_name}
    contact = {}
    if email:
        contact["email"] = email
    if phone:
        contact["mobile"] = phone
    if contact:
        payload["customer_contact_data"] = contact

    body = _post("pos_sessions", payload)
    return PosSession(
        uuid=str(body.get("uuid") or ""),
        redirect_url=str(body.get("redirect_url") or body.get("redirectUrl") or ""),
        status=str(body.get("status") or ""),
        raw=body,
    )


def get_pos_session(session_uuid: str) -> dict:
    """GET /shops/{uuid}/pos_sessions/{session_uuid}."""
    return _get(f"pos_sessions/{session_uuid}")


def calculate(*, amount, period: int, down_payment_amount=None,
              code: str | None = None, response_level: str = "advanced") -> dict:
    """POST /shops/{uuid}/calculations — monthly payment + representative
    example (``advanced``). Server-side only: the API key never reaches
    the browser."""
    payload = {
        "product_code": code or product_code(),
        "amount": float(amount),
        "period": int(period),
        "currency": "EUR",
        "response_level": response_level,
        "payment_day": payment_day(),
    }
    if down_payment_amount is not None:
        payload["down_payment_amount"] = float(down_payment_amount)
    return _post("calculations", payload)


def get_contract(contract_uuid: str) -> dict:
    return _get(f"contracts/{contract_uuid}")


def cancel_contract(contract_uuid: str) -> dict:
    """POST /contracts/{uuid}/cancel — cancels a signed contract (refund)."""
    return _post(f"contracts/{contract_uuid}/cancel")


def get_products() -> list:
    """GET /shops/{uuid}/products — configured product codes only.

    The shop also has non-e-POS products (e.g. partner-portal ``hp_pp_*``);
    only INBANK_PRODUCT_CODE entries are offered at checkout.
    """
    body = _get("products")
    items = body if isinstance(body, list) else (
        body.get("products", []) if isinstance(body, dict) else [])
    allowed = product_codes()
    out = [p for p in items if isinstance(p, dict)
           and str(p.get("code") or p.get("product_code") or "") in allowed]
    out.sort(key=lambda p: allowed.index(
        str(p.get("code") or p.get("product_code"))))
    return out


def product_limits(product: dict) -> dict:
    """Normalised bounds from a v2 product (``parameters`` block)."""
    params = product.get("parameters") or {}

    def _dec(v):
        try:
            return float(Decimal(str(v)))
        except Exception:
            return None

    periods = [int(p) for p in (params.get("period_options") or [])
               if str(p).isdigit()]
    return {
        "code": str(product.get("code") or product.get("product_code") or ""),
        "name": str(product.get("name") or ""),
        "min_amount": _dec(params.get("min_amount")),
        "max_amount": _dec(params.get("max_amount")),
        "allowed_periods": periods,
        "min_period": min(periods) if periods else None,
        "max_period": max(periods) if periods else None,
        "default_period": params.get("default_period"),
        "down_payment_enabled": bool(params.get("down_payment_enabled")),
    }


def get_products_cached(*, ttl: int = 300) -> list:
    """Cached + failure-tolerant get_products for checkout rendering."""
    if not is_configured():
        return []
    from django.core.cache import cache

    key = f"inbank:products:{shop_uuid()}:{api_url()}:{','.join(product_codes())}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        products = get_products()
    except InbankError as exc:
        logger.warning("Inbank products fetch failed: %s", exc)
        return []
    cache.set(key, products, ttl)
    return products


def default_limits() -> dict | None:
    products = get_products_cached()
    return product_limits(products[0]) if products else None


def verify_callback(*, timestamp: str, message: str, hmac_value: str) -> bool:
    """HMAC-SHA512 over '{timestamp}.{message}' keyed by the API key."""
    if not (timestamp and message and hmac_value and api_key()):
        return False
    data = f"{timestamp}.{message}".encode("utf-8")
    expected = hmac.new(api_key().encode("utf-8"), data,
                        hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, hmac_value.strip().lower())
