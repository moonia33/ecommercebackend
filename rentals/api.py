"""Viešas nuomos API (tik parduotuvėms, kuriose nuoma įjungta)."""
from __future__ import annotations

from datetime import date, timedelta

from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from accounts.auth import JWTAuth
from api.i18n import get_request_language_code
from api.shop_context import get_request_shop

from . import services as svc
from .models import RentalBooking, RentalItem

router = Router(tags=["rentals"])
_auth = JWTAuth()


class ImageOut(Schema):
    url: str
    alt: str = ""


class PriceOut(Schema):
    days: int
    price_gross: str


class SpecOut(Schema):
    name: str
    value: str


class RentalSettingsOut(Schema):
    open_time: str
    close_time: str
    working_weekdays: list[int]
    slot_minutes: int
    min_lead_minutes: int
    max_advance_days: int
    pickup_address: str
    timezone: str


class RentalItemCardOut(Schema):
    id: int
    slug: str
    name: str
    short_description: str
    image: ImageOut | None = None
    from_price_gross: str | None = None
    deposit_gross: str
    currency: str = "EUR"


class RentalItemOut(RentalItemCardOut):
    description: str
    specs: list[SpecOut]
    images: list[ImageOut]
    prices: list[PriceOut]
    extra_day_gross: str | None = None
    min_days: int
    max_days: int
    seo_title: str
    seo_description: str
    product_slug: str | None = None


class BusyOut(Schema):
    start: str
    end: str


class AvailabilityOut(Schema):
    date_from: date
    date_to: date
    units: int
    closed_dates: list[date]
    busy: list[BusyOut]


class QuoteIn(Schema):
    item_slug: str
    pickup_at: str
    return_at: str


class QuoteOut(Schema):
    available: bool
    days: int
    price_gross: str
    min_prepay_gross: str
    deposit_gross: str
    pickup_at: str
    return_at: str


class ConsentOut(Schema):
    kind: str
    name: str
    document_version: str
    url: str


class ConsentIn(Schema):
    kind: str
    document_version: str


class BookingIn(Schema):
    item_slug: str
    pickup_at: str
    return_at: str
    payment: str = "minimum"
    full_name: str
    phone: str
    notes: str = ""
    consents: list[ConsentIn] = []
    montonio_method: str = ""
    payment_provider: str = ""


class BookingCreatedOut(Schema):
    booking_id: int
    order_id: int
    prepay_gross: str
    redirect_url: str


class MyBookingOut(Schema):
    id: int
    status: str
    item_name: str
    item_slug: str
    pickup_at: str
    return_at: str
    days: int
    price_gross: str
    prepay_gross: str
    deposit_gross: str
    order_id: int | None = None


def _cfg(request):
    try:
        return svc.enabled_settings(get_request_shop(request))
    except svc.RentalError as exc:
        raise HttpError(exc.status, exc.detail)


def _item(cfg, slug: str) -> RentalItem:
    return get_object_or_404(RentalItem.objects.prefetch_related("images", "prices"),
                             shop=cfg.shop, slug=slug, is_active=True)


def _image(img) -> dict:
    return {"url": img.image.url if img.image else "", "alt": img.alt_text or ""}


def _card(item: RentalItem) -> dict:
    images = list(item.images.all())
    prices = sorted(item.prices.all(), key=lambda p: p.days)
    return {
        "id": item.id, "slug": item.slug, "name": item.name,
        "short_description": item.short_description,
        "image": _image(images[0]) if images else None,
        "from_price_gross": svc.money(prices[0].price_gross) if prices else None,
        "deposit_gross": svc.money(item.deposit_gross),
    }


def _iso(dt, shop) -> str:
    return svc.local(dt, shop).isoformat()


@router.get("/settings", response=RentalSettingsOut)
def rental_settings(request):
    cfg = _cfg(request)
    return {
        "open_time": f"{cfg.open_time:%H:%M}", "close_time": f"{cfg.close_time:%H:%M}",
        "working_weekdays": [int(x) for x in (cfg.working_weekdays or [])],
        "slot_minutes": cfg.slot_minutes, "min_lead_minutes": cfg.min_lead_minutes,
        "max_advance_days": cfg.max_advance_days, "pickup_address": cfg.pickup_address,
        "timezone": str(svc.shop_tz(cfg.shop)),
    }


@router.get("/items", response=list[RentalItemCardOut])
def rental_items(request):
    cfg = _cfg(request)
    qs = (RentalItem.objects.filter(shop=cfg.shop, is_active=True)
          .prefetch_related("images", "prices").order_by("sort_order", "id"))
    return [_card(i) for i in qs]


@router.get("/items/{slug}", response=RentalItemOut)
def rental_item(request, slug: str):
    cfg = _cfg(request)
    item = _item(cfg, slug)
    product = item.source_product
    return {
        **_card(item),
        "description": item.description,
        "specs": [{"name": str(s.get("name", "")), "value": str(s.get("value", ""))}
                  for s in (item.specs or []) if isinstance(s, dict) and s.get("name")],
        "images": [_image(i) for i in item.images.all()],
        "prices": [{"days": p.days, "price_gross": svc.money(p.price_gross)}
                   for p in sorted(item.prices.all(), key=lambda p: p.days)],
        "extra_day_gross": (svc.money(item.extra_day_gross)
                            if item.extra_day_gross is not None else None),
        "min_days": item.min_days, "max_days": item.max_days,
        "seo_title": item.seo_title, "seo_description": item.seo_description,
        "product_slug": product.slug if product is not None and product.is_active else None,
    }


@router.get("/items/{slug}/availability", response=AvailabilityOut)
def rental_availability(request, slug: str, date_from: date, date_to: date):
    cfg = _cfg(request)
    if date_to < date_from or (date_to - date_from) > timedelta(days=93):
        raise HttpError(400, "Laikotarpis – iki 93 dienų")
    data = svc.availability(cfg, _item(cfg, slug), date_from, date_to)
    data["busy"] = [{"start": b["start"].isoformat(), "end": b["end"].isoformat()}
                    for b in data["busy"]]
    return data


@router.post("/quote", response=QuoteOut)
def rental_quote(request, payload: QuoteIn):
    cfg = _cfg(request)
    item = _item(cfg, payload.item_slug)
    try:
        q = svc.quote(cfg, item, svc.parse_dt(payload.pickup_at, cfg.shop),
                      svc.parse_dt(payload.return_at, cfg.shop))
    except svc.RentalError as exc:
        raise HttpError(exc.status, exc.detail)
    return {
        "available": q.available, "days": q.days, "price_gross": svc.money(q.price_gross),
        "min_prepay_gross": svc.money(q.min_prepay_gross),
        "deposit_gross": svc.money(q.deposit_gross),
        "pickup_at": _iso(q.pickup_at, cfg.shop), "return_at": _iso(q.return_at, cfg.shop),
    }


@router.get("/consents", response=list[ConsentOut])
def rental_consents(request):
    cfg = _cfg(request)
    return svc.consent_definitions(cfg.shop, get_request_language_code(request))


@router.post("/bookings", response=BookingCreatedOut, auth=_auth)
def rental_book(request, payload: BookingIn):
    cfg = _cfg(request)
    user = request.auth
    item = _item(cfg, payload.item_slug)
    full_name = (payload.full_name or "").strip()[:200]
    phone = (payload.phone or "").strip()[:40]
    if not full_name or not phone:
        raise HttpError(400, "Vardas ir telefonas privalomi")
    lang = get_request_language_code(request)
    submitted = {(c.kind or "").strip().lower(): (c.document_version or "").strip()
                 for c in payload.consents}
    try:
        defs = svc.validate_consents(cfg.shop, lang, submitted)
        booking, order, pi = svc.create_web_booking(
            cfg=cfg, item=item, user=user,
            pickup=svc.parse_dt(payload.pickup_at, cfg.shop),
            ret=svc.parse_dt(payload.return_at, cfg.shop),
            payment_choice=(payload.payment or "").strip(), full_name=full_name, phone=phone,
            notes=(payload.notes or "").strip()[:2000], language_code=lang)
        svc.record_consents(order, user, defs, request=request, language_code=lang)
        redirect = svc.start_montonio_payment(
            booking, pi, language_code=lang, method=(payload.montonio_method or "").strip(),
            preferred_provider=(payload.payment_provider or "").strip())
    except svc.RentalError as exc:
        raise HttpError(exc.status, exc.detail)
    return {"booking_id": booking.id, "order_id": order.id,
            "prepay_gross": svc.money(booking.prepay_gross), "redirect_url": redirect}


@router.get("/bookings", response=list[MyBookingOut], auth=_auth)
def rental_my_bookings(request):
    cfg = _cfg(request)
    qs = (RentalBooking.objects.filter(shop=cfg.shop, user=request.auth)
          .exclude(status=RentalBooking.Status.CANCELLED, order__isnull=True)
          .select_related("item").order_by("-pickup_at")[:50])
    return [{
        "id": b.id, "status": b.status, "item_name": b.item.name, "item_slug": b.item.slug,
        "pickup_at": _iso(b.pickup_at, cfg.shop), "return_at": _iso(b.return_at, cfg.shop),
        "days": b.days, "price_gross": svc.money(b.price_gross),
        "prepay_gross": svc.money(b.prepay_gross), "deposit_gross": svc.money(b.deposit_gross),
        "order_id": b.order_id,
    } for b in qs]
