"""Įvykiai į Plunk (marketingo automatizacijos per SES).

BE tik įrašo įvykį į `PlunkEvent` outbox'ą po sėkmingos tranzakcijos; siunčia
`flush_plunk_events_task`. Įvykių vardai ir `data` laukai – tie patys kaip
`prestashop-plunk` modulio, kad tie patys Plunk workflow'ai veiktų abiem
parduotuvėms. Nepersistentiniai objektai (`cart`, `order`) siunčiami kaip
`{"value": ..., "persistent": false}`: patenka tik į workflow kontekstą.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import timedelta, timezone as dt_timezone
from decimal import Decimal
from urllib.parse import quote

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Min, Sum
from django.utils import timezone

logger = logging.getLogger(__name__)

BATCH = 100
MAX_ATTEMPTS = 12
STALE_SENDING = timedelta(minutes=10)
TIMEOUT = (5, 15)


@dataclass(frozen=True)
class Config:
    api_url: str
    public_key: str
    secret_key: str
    double_optin: bool
    consent_source: str


def _env_config() -> Config | None:
    url, key = (settings.PLUNK_API_URL or "").strip(), (settings.PLUNK_PUBLIC_KEY or "").strip()
    if not (url and key):
        return None
    return Config(url, key, (settings.PLUNK_SECRET_KEY or "").strip(), bool(settings.PLUNK_DOUBLE_OPTIN),
                  settings.PLUNK_CONSENT_SOURCE)


def config(shop=None) -> Config | None:
    """Parduotuvės Plunk projektas (`ShopPlunkConfig`); jo neturinčiai – bendri `PLUNK_*`.
    Išjungtas `ShopPlunkConfig` išjungia įvykius tai parduotuvei."""
    from api.models import ShopPlunkConfig

    shop_id = getattr(shop, "pk", None)
    row = ShopPlunkConfig.objects.filter(shop_id=shop_id).first() if shop_id else None
    if row is None:
        return _env_config()
    url = (row.api_url or settings.PLUNK_API_URL or "").strip()
    key = (row.public_key or "").strip()
    if not (row.is_active and url and key):
        return None
    return Config(url, key, (row.secret_key or "").strip(), row.double_optin,
                  row.consent_source or settings.PLUNK_CONSENT_SOURCE)


def enabled(shop=None) -> bool:
    return config(shop) is not None


def any_enabled() -> bool:
    from api.models import ShopPlunkConfig

    return _env_config() is not None or \
        ShopPlunkConfig.objects.filter(is_active=True).exclude(public_key="").exists()


def _iso(dt) -> str | None:
    return dt.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def _money(value) -> float:
    return float(Decimal(value or 0).quantize(Decimal("0.01")))


def _shop_code(shop=None) -> str:
    return (settings.PLUNK_SHOP_CODE or getattr(shop, "code", "") or "").strip()


def base(lang: str, shop=None) -> dict:
    from .emails import resolve_language

    return {"locale": resolve_language(lang, shop), "shopCode": _shop_code(shop)}


def contact(user, lang: str, shop=None) -> dict:
    data = base(lang, shop)
    if user is not None:
        data.update(customerId=user.id, firstName=user.first_name or "", lastName=user.last_name or "")
    return data


def enqueue(event: str, email: str, data: dict, *, subscribed: bool | None = None,
            dedupe_key: str | None = None, collapse_key: str = "", shop=None) -> bool:
    """Įrašo įvykį parduotuvės Plunk projektui; niekada nemeta klaidos į pirkėjo užklausą."""
    from .models import PlunkEvent

    if not enabled(shop):
        return False
    shop_id = getattr(shop, "pk", None)
    email = (email or "").strip().lower()
    try:
        validate_email(email)
    except ValidationError:
        return False
    try:
        if collapse_key:
            pending = PlunkEvent.objects.filter(collapse_key=collapse_key, status=PlunkEvent.Status.PENDING)
            if pending.update(event=event, email=email, data=data, subscribed=subscribed, shop_id=shop_id,
                              next_attempt_at=timezone.now(), updated_at=timezone.now()):
                return True
        with transaction.atomic():
            PlunkEvent.objects.create(event=event, email=email, data=data, subscribed=subscribed,
                                      dedupe_key=dedupe_key, collapse_key=collapse_key, shop_id=shop_id)
        return True
    except IntegrityError:
        return False  # dedupe_key: jau įrašytas
    except Exception:
        logger.exception("Plunk enqueue failed: %s", event)
        return False


def on_commit(fn, *args, **kwargs) -> None:
    """Įvykį kuria tik po commit'o; klaida neperduodama kviečiančiam kodui."""
    if not any_enabled():
        return

    def run():
        try:
            fn(*args, **kwargs)
        except Exception:
            logger.exception("Plunk event %s failed", getattr(fn, "__name__", fn))

    transaction.on_commit(run)


# --- Naujienlaiškis ir paskyra ---------------------------------------------

def _signup_key(email: str, shop=None) -> str:
    digest = hashlib.sha1(email.strip().lower().encode()).hexdigest()
    return f"signup:{getattr(shop, 'pk', '') or ''}:{digest}"


def newsletter_signup(email: str, *, user=None, lang: str = "", shop=None, ip: str = "",
                      referer: str = "") -> bool:
    cfg = config(shop)
    if cfg is None:
        return False
    doi = cfg.double_optin
    data = contact(user, lang, shop)
    data.update(source="ecommerce", consentSource=cfg.consent_source,
                consentRequestedAt=_iso(timezone.now()))
    if ip:
        data["consentIp"] = ip
    if referer:
        data["consentReferer"] = referer[:500]
    return enqueue("newsletter.signup_requested" if doi else "newsletter.subscribed", email, data,
                   subscribed=not doi, collapse_key=_signup_key(email, shop),
                   shop=shop)


def newsletter_unsubscribed(email: str, *, lang: str = "", shop=None) -> bool:
    return enqueue("newsletter.unsubscribed", email, base(lang, shop), subscribed=False, shop=shop)


def customer_registered(user, *, lang: str = "", shop=None) -> bool:
    data = contact(user, lang, shop)
    data["registeredAt"] = _iso(getattr(user, "date_joined", None) or timezone.now())
    return enqueue("customer.registered", user.email, data, dedupe_key=f"customer:{user.id}:registered",
                   shop=shop)


# --- Krepšelis ---------------------------------------------------------------

def _cart_items(cart_out) -> list[dict]:
    items = []
    for it in getattr(cart_out, "items", None) or []:
        image = getattr(it, "image", None)
        items.append({
            "id": it.variant_id,
            "sku": it.sku,
            "name": it.name,
            "variantName": it.variant_name or "",
            "slug": it.product_slug or "",
            "image": getattr(image, "url", "") or "",
            "price": _money(it.unit_price.gross),
            "regularPrice": _money(it.compare_at_price.gross) if it.compare_at_price else None,
            "quantity": int(it.qty),
            "total": _money(it.line_total.gross),
        })
    return items


def cart_updated(*, user, cart_id: int, cart_out, lang: str, shop=None) -> bool:
    """Tik prisijungusiam pirkėjui (žinomas el. paštas)."""
    from .emails.urls import storefront_url

    email = (getattr(user, "email", "") or "").strip()
    if not email:
        return False
    items = _cart_items(cart_out)
    for item in items:
        item["url"] = storefront_url(f"/p/{item.pop('slug')}", lang, shop) if item.get("slug") else ""
    total = _money(cart_out.items_total.gross)
    data = base(lang, shop)
    data.update(cartItemsCount=sum(i["quantity"] for i in items), cartTotal=total,
                cartUpdatedAt=_iso(timezone.now()))
    data["cart"] = {"value": {
        "id": cart_id, "items": items, "total": total,
        "currency": getattr(cart_out, "currency", "EUR") or "EUR",
        "restoreUrl": storefront_url("/krepselis", lang, shop),
    }, "persistent": False}
    return enqueue("cart.updated", email, data, collapse_key=f"cart:{cart_id}", shop=shop)


# --- Užsakymai ---------------------------------------------------------------

ORDER_EVENTS = ("placed", "paid", "shipped", "delivered", "cancelled", "refunded")


def _last_status(order) -> str:
    from checkout.models import Order

    if order.payment_status == Order.PaymentStatus.REFUNDED:
        return "refunded"
    if order.status == Order.Status.CANCELLED:
        return "cancelled"
    if order.delivery_status == Order.DeliveryStatus.DELIVERED:
        return "delivered"
    if order.shipments.exclude(dispatched_at=None).exists():
        return "shipped"
    if order.payment_status in Order.PAID_PAYMENT_STATUSES:
        return "paid"
    return "placed"


def contact_aggregates(order) -> dict:
    """Persistentiniai kontakto laukai iš pirkėjo užsakymų toje parduotuvėje."""
    from checkout.models import Order, OrderLine

    orders = Order.objects.filter(user_id=order.user_id, shop_id=order.shop_id)
    valid = orders.filter(payment_status__in=[*Order.PAID_PAYMENT_STATUSES, Order.PaymentStatus.COD])
    agg = valid.aggregate(cnt=Count("id"), spent=Sum("total_gross"),
                          first=Min("created_at"), last=Max("created_at"))
    count, spent = agg["cnt"] or 0, agg["spent"] or Decimal("0")
    last = valid.order_by("-created_at", "-id").first()
    latest = orders.order_by("-created_at", "-id").first()

    lines = (OrderLine.objects.filter(order__in=valid, variant__isnull=False)
             .select_related("variant__product__category", "variant__product__brand")[:2000])
    categories: dict[str, None] = {}
    brands: dict[str, None] = {}
    for ln in lines:
        product = ln.variant.product
        if product.category_id:
            for cat in product.category.get_ancestors(include_self=True):
                categories.setdefault(cat.slug)
        if product.brand_id:
            brands.setdefault(product.brand.name)
    return {
        "ordersCount": count,
        "totalSpent": _money(spent),
        "aov": _money(spent / count) if count else 0.0,
        "firstOrderAt": _iso(agg["first"]),
        "lastOrderAt": _iso(agg["last"]),
        "lastOrderValue": _money(last.total_gross) if last else 0.0,
        "lastOrderStatus": _last_status(latest) if latest else None,
        "isCustomer": count > 0,
        "purchasedCategories": list(categories)[:50],
        "purchasedBrands": list(brands)[:50],
    }


def order_payload(order, lang: str) -> dict:
    from checkout.models import Order, PaymentIntent

    from .emails.urls import storefront_url

    shop = order.shop
    items = []
    for ln in order.lines.select_related("variant__product").all():
        product = getattr(ln.variant, "product", None)
        items.append({
            "id": ln.variant_id,
            "productId": getattr(product, "id", None),
            "sku": ln.sku,
            "name": ln.name,
            "url": storefront_url(f"/p/{product.slug}", lang, shop) if product else "",
            "quantity": int(ln.qty),
            "unitPrice": _money(ln.unit_gross),
            "total": _money(ln.total_gross),
        })
    coupon = order.discounts.filter(kind="coupon").exclude(code="").values_list("code", flat=True).first()
    pi = PaymentIntent.objects.filter(order=order).order_by("-id").first()
    first = not Order.objects.filter(user_id=order.user_id, shop_id=order.shop_id,
                                     created_at__lt=order.created_at).exists()
    out = {
        "id": order.id,
        "reference": str(order.id),
        "couponCode": coupon or None,
        "total": _money(order.total_gross),
        "shipping": _money(order.shipping_gross),
        "discounts": _money(order.discounts.aggregate(t=Sum("gross"))["t"]),
        "items": items,
        "payment": getattr(pi, "provider", "") or "",
        "currency": order.currency or "EUR",
        "isFirstOrder": first,
        "url": storefront_url(f"/paskyra/uzsakymai/{order.id}", lang, shop),
    }
    tracking = order.shipments.exclude(tracking_number="").order_by("-id").first()
    if tracking is not None:
        out["trackingNumber"] = tracking.tracking_number
    return out


def order_data(order, event: str) -> dict:
    lang = order.customer_language
    data = contact(order.user, lang, order.shop)
    data.update(contact_aggregates(order))
    if event == "placed":
        data["cartItemsCount"] = 0
    data["order"] = {"value": order_payload(order, lang), "persistent": False}
    return data


def order_event(order_id: int, event: str) -> bool:
    """`order.<event>` vieną kartą užsakymui. Duomenys (agregatai, būsena)
    sudaromi siunčiant, kai būsenos pakeitimas jau tikrai išsaugotas."""
    from checkout.models import Order

    if event not in ORDER_EVENTS:
        raise ValueError(event)
    order = Order.objects.select_related("user", "shop").filter(pk=order_id).first()
    email = (getattr(getattr(order, "user", None), "email", "") or "").strip()
    if order is None or not email:
        return False
    return enqueue(f"order.{event}", email, {"orderId": order.id},
                   dedupe_key=f"order:{order.id}:{event}", shop=order.shop)


def _resolve_order_data(ev) -> None:
    from checkout.models import Order

    if not ev.event.startswith("order.") or set(ev.data or {}) != {"orderId"}:
        return
    order = Order.objects.select_related("user", "shop").filter(pk=ev.data["orderId"]).first()
    # Užsakymas perskirtas kitam pirkėjui – svetimų duomenų šiam kontaktui nesiunčiame.
    if order is not None and (getattr(order.user, "email", "") or "").strip().lower() == ev.email:
        ev.data = order_data(order, ev.event.split(".", 1)[1])


def emit_order(order_id: int, event: str) -> None:
    on_commit(order_event, order_id, event)


# --- Siuntimas ---------------------------------------------------------------

def _url(cfg: Config, path: str) -> str:
    return cfg.api_url.rstrip("/") + path


def _request(method: str, url: str, key: str, *, json=None, idempotency_key: str = ""):
    import requests

    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    return requests.request(method, url, json=json, headers=headers, timeout=TIMEOUT)


def _is_subscribed_contact(email: str, cfg: Config) -> bool | None:
    """DOI apsauga: ar Plunk kontaktas jau prenumeruoja? None – nežinoma (laikina klaida)."""
    if not cfg.secret_key:
        return None
    resp = _request("GET", _url(cfg, "/contacts?limit=5&search=" + quote(email, safe="")), cfg.secret_key)
    if resp.status_code != 200:
        return None
    body = resp.json() or {}
    rows = body.get("data") or body.get("contacts") or []
    return any((r.get("email") or "").lower() == email and r.get("subscribed") for r in rows
               if isinstance(r, dict))


def _body(ev, cfg: Config | None = None) -> dict:
    _resolve_order_data(ev)
    body = {"event": ev.event, "email": ev.email, "data": ev.data or {}}
    if ev.subscribed is not None:
        body["subscribed"] = ev.subscribed
    if ev.event == "newsletter.signup_requested" and ev.subscribed is False:
        # Pakartotinė registracija neturi atsisakyti jau patvirtintos prenumeratos.
        # Be secret key patikrinti negalima – lieka subscribed=false.
        cfg = cfg or config(ev.shop)
        if cfg is not None and cfg.secret_key:
            known = _is_subscribed_contact(ev.email, cfg)
            if known is None:
                raise _Retry("contact lookup failed")
            if known:
                body.pop("subscribed", None)
    return body


class _Retry(Exception):
    pass


def _backoff(attempts: int) -> timedelta:
    return timedelta(minutes=min(2 ** attempts, 360))


def _deliver(ev) -> None:
    from .models import PlunkEvent

    now = timezone.now()
    ev.attempts += 1
    cfg = config(ev.shop)
    status, error = None, "Plunk nesukonfigūruotas šiai parduotuvei"
    if cfg is not None:
        try:
            resp = _request("POST", _url(cfg, "/v1/track"), cfg.public_key, json=_body(ev, cfg),
                            idempotency_key=str(ev.uuid))
            status, error = resp.status_code, resp.text[:500]
        except _Retry as exc:
            status, error = 0, str(exc)
        except Exception as exc:  # tinklas, timeout
            status, error = 0, f"{type(exc).__name__}: {exc}"[:500]

    if status is None:
        ev.status, ev.last_error = PlunkEvent.Status.FAILED, error
    elif 200 <= status < 300 or status == 409:  # 409: tas pats Idempotency-Key jau priimtas
        ev.status, ev.sent_at, ev.last_error = PlunkEvent.Status.SENT, now, ""
    elif (status == 0 or status == 429 or status >= 500) and ev.attempts < MAX_ATTEMPTS:
        ev.status, ev.next_attempt_at, ev.last_error = PlunkEvent.Status.PENDING, now + _backoff(ev.attempts), error
    else:
        ev.status, ev.last_error = PlunkEvent.Status.FAILED, f"HTTP {status}: {error}"
        logger.warning("Plunk event %s failed: HTTP %s %s", ev.id, status, error[:200])
    ev.save(update_fields=["status", "attempts", "next_attempt_at", "last_error", "sent_at", "data",
                           "updated_at"])


def flush(*, limit: int = BATCH) -> int:
    from .models import PlunkEvent

    if not any_enabled():
        return 0
    now = timezone.now()
    PlunkEvent.objects.filter(status=PlunkEvent.Status.SENDING, updated_at__lt=now - STALE_SENDING) \
        .update(status=PlunkEvent.Status.PENDING)
    with transaction.atomic():
        ids = list(PlunkEvent.objects.select_for_update(skip_locked=True)
                   .filter(status=PlunkEvent.Status.PENDING, next_attempt_at__lte=now)
                   .order_by("id").values_list("id", flat=True)[:limit])
        PlunkEvent.objects.filter(id__in=ids).update(status=PlunkEvent.Status.SENDING, updated_at=now)
    for ev in PlunkEvent.objects.select_related("shop").filter(id__in=ids).order_by("id"):
        _deliver(ev)
    return len(ids)
