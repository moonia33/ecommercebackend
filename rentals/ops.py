"""Admino (ops) nuomos API: /api/v1/ops/rentals/..."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils.text import slugify
from ninja import Schema
from ninja.errors import HttpError
from ninja.files import UploadedFile

from api.shop_context import get_request_shop
from checkout.ops.shared import _auth, _require_ops_user, router

from . import services as svc
from .models import (
    RentalBlackout,
    RentalBooking,
    RentalItem,
    RentalItemImage,
    RentalPrice,
    RentalSettings,
    RentalUnit,
)

IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/avif"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024


# ------------------------------------------------------------ schemos

class SettingsIn(Schema):
    is_enabled: bool
    open_time: str
    close_time: str
    working_weekdays: list[int]
    slot_minutes: int = 30
    hold_minutes: int = 30
    min_lead_minutes: int = 120
    max_advance_days: int = 120
    pickup_address: str = ""
    staff_email: str = ""


class SpecIn(Schema):
    name: str
    value: str = ""


class ItemIn(Schema):
    name: str
    slug: str = ""
    short_description: str = ""
    description: str = ""
    specs: list[SpecIn] = []
    deposit_gross: str
    min_days: int = 1
    max_days: int = 14
    buffer_minutes: int = 60
    is_active: bool = False
    sort_order: int = 0
    seo_title: str = ""
    seo_description: str = ""
    source_product_id: int | None = None


class PriceIn(Schema):
    days: int
    price_gross: str


class PricesIn(Schema):
    prices: list[PriceIn]
    extra_day_gross: str | None = None


class CopyIn(Schema):
    product_id: int
    text: bool = True
    images: bool = True


class ImageIn(Schema):
    alt_text: str = ""
    sort_order: int = 0


class UnitIn(Schema):
    label: str
    serial_number: str = ""
    status: str = RentalUnit.Status.ACTIVE
    notes: str = ""


class BlackoutIn(Schema):
    starts_on: date
    ends_on: date
    reason: str = ""


class OpsQuoteIn(Schema):
    item_id: int
    pickup_at: str
    return_at: str
    unit_id: int | None = None


class AdminBookingIn(Schema):
    item_id: int
    unit_id: int | None = None
    pickup_at: str
    return_at: str
    email: str
    full_name: str
    phone: str = ""
    notes: str = ""
    staff_notes: str = ""


class PickupIn(Schema):
    deposit_received: bool = False
    balance_collected: bool = False
    notes: str = ""


class ReturnIn(Schema):
    balance_collected: bool = False
    damage_notes: str = ""
    deposit_retained_gross: str = "0"


class ExtendIn(Schema):
    return_at: str


class CancelIn(Schema):
    reason: str = ""


class NoteIn(Schema):
    text: str


# ------------------------------------------------------------ pagalbinės

def _guard(request):
    return _require_ops_user(request)


def _shop(request, shop_id: int | None):
    from api.models import Shop

    shop = Shop.objects.filter(id=shop_id).first() if shop_id else get_request_shop(request)
    if shop is None:
        raise HttpError(400, "Parduotuvė nerasta")
    return shop


def _err(exc: svc.RentalError):
    return HttpError(exc.status, exc.detail)


def _dec(value, label: str, *, allow_none: bool = False) -> Decimal | None:
    raw = (str(value).strip().replace(",", ".") if value is not None else "")
    if not raw:
        if allow_none:
            return None
        raise HttpError(400, f"{label}: privaloma")
    try:
        d = Decimal(raw)
    except InvalidOperation:
        raise HttpError(400, f"{label}: neteisinga suma")
    if d < 0:
        raise HttpError(400, f"{label}: negali būti neigiama")
    return svc.q2(d)


def _time(value: str, label: str) -> time:
    try:
        return datetime.strptime((value or "").strip(), "%H:%M").time()
    except ValueError:
        raise HttpError(400, f"{label}: formatas HH:MM")


def _settings_out(cfg: RentalSettings) -> dict:
    return {
        "shop_id": cfg.shop_id, "is_enabled": cfg.is_enabled,
        "open_time": f"{cfg.open_time:%H:%M}", "close_time": f"{cfg.close_time:%H:%M}",
        "working_weekdays": cfg.working_weekdays, "slot_minutes": cfg.slot_minutes,
        "hold_minutes": cfg.hold_minutes, "min_lead_minutes": cfg.min_lead_minutes,
        "max_advance_days": cfg.max_advance_days, "pickup_address": cfg.pickup_address,
        "staff_email": cfg.staff_email,
    }


def _image_out(img: RentalItemImage) -> dict:
    return {"id": img.id, "url": img.image.url if img.image else "", "alt_text": img.alt_text,
            "sort_order": img.sort_order}


def _unit_out(u: RentalUnit) -> dict:
    return {"id": u.id, "item_id": u.item_id, "label": u.label, "serial_number": u.serial_number,
            "status": u.status, "status_label": u.get_status_display(), "notes": u.notes}


def _item_out(item: RentalItem, *, full: bool = True) -> dict:
    prices = sorted(item.prices.all(), key=lambda p: p.days)
    images = list(item.images.all())
    out = {
        "id": item.id, "shop_id": item.shop_id, "slug": item.slug, "name": item.name,
        "is_active": item.is_active, "sort_order": item.sort_order,
        "deposit_gross": svc.money(item.deposit_gross),
        "image_url": images[0].image.url if images and images[0].image else "",
        "prices": [{"days": p.days, "price_gross": svc.money(p.price_gross)} for p in prices],
        "units": [_unit_out(u) for u in item.units.all()],
    }
    if full:
        product = item.source_product
        out.update({
            "short_description": item.short_description, "description": item.description,
            "specs": item.specs or [], "images": [_image_out(i) for i in images],
            "extra_day_gross": (svc.money(item.extra_day_gross)
                                if item.extra_day_gross is not None else None),
            "min_days": item.min_days, "max_days": item.max_days,
            "buffer_minutes": item.buffer_minutes, "seo_title": item.seo_title,
            "seo_description": item.seo_description,
            "source_product": ({"id": product.id, "name": product.name, "sku": product.sku,
                                "slug": product.slug, "is_active": product.is_active}
                               if product is not None else None),
        })
    return out


def _booking_out(b: RentalBooking, *, events: bool = False) -> dict:
    from checkout.surcharges import balance_due, paid_amount_gross

    shop = b.shop
    order = b.order
    out = {
        "id": b.id, "status": b.status, "status_label": b.get_status_display(),
        "source": b.source,
        "item": {"id": b.item_id, "name": b.item.name},
        "unit": {"id": b.unit_id, "label": b.unit.label},
        "pickup_at": svc.local(b.pickup_at, shop).isoformat(),
        "return_at": svc.local(b.return_at, shop).isoformat(),
        "blocked_until": svc.local(b.blocked_until, shop).isoformat(),
        "days": b.days, "price_gross": svc.money(b.price_gross),
        "payment_choice": b.payment_choice, "prepay_gross": svc.money(b.prepay_gross),
        "paid_gross": svc.money(paid_amount_gross(order=order)) if order else "0.00",
        "balance_due_gross": svc.money(max(balance_due(order=order), Decimal("0"))) if order else "0.00",
        "deposit_gross": svc.money(b.deposit_gross), "deposit_status": b.deposit_status,
        "deposit_status_label": b.get_deposit_status_display(),
        "deposit_retained_gross": svc.money(b.deposit_retained_gross),
        "customer_name": b.customer_name, "customer_email": b.customer_email,
        "customer_phone": b.customer_phone, "customer_notes": b.customer_notes,
        "staff_notes": b.staff_notes, "damage_notes": b.damage_notes,
        "order_id": b.order_id,
        "order_status": getattr(order, "status", None),
        "payment_status": getattr(order, "payment_status", None),
        "hold_expires_at": b.hold_expires_at.isoformat() if b.hold_expires_at else None,
        "picked_up_at": b.picked_up_at.isoformat() if b.picked_up_at else None,
        "returned_at": b.returned_at.isoformat() if b.returned_at else None,
        "cancelled_at": b.cancelled_at.isoformat() if b.cancelled_at else None,
        "cancel_reason": b.cancel_reason,
        "created_at": b.created_at.isoformat(),
    }
    if events:
        out["events"] = [{"kind": e.kind, "message": e.message, "payload": e.payload,
                          "user_email": getattr(e.user, "email", "") if e.user_id else "",
                          "created_at": e.created_at.isoformat()}
                         for e in b.events.select_related("user")]
    return out


def _booking(booking_id: int) -> RentalBooking:
    b = (RentalBooking.objects.select_related("item", "unit", "shop", "order")
         .filter(id=booking_id).first())
    if b is None:
        raise HttpError(404, "Rezervacija nerasta")
    return b


def _item(item_id: int) -> RentalItem:
    item = (RentalItem.objects.select_related("source_product")
            .prefetch_related("prices", "images", "units").filter(id=item_id).first())
    if item is None:
        raise HttpError(404, "Nuomos daiktas nerastas")
    return item


def _cfg_for(shop) -> RentalSettings:
    cfg, _ = RentalSettings.objects.select_related("shop").get_or_create(shop=shop)
    return cfg


# ------------------------------------------------------------ nustatymai

@router.get("/rentals/settings", auth=_auth)
def ops_rental_settings(request, shop_id: int | None = None):
    _guard(request)
    return _settings_out(_cfg_for(_shop(request, shop_id)))


@router.put("/rentals/settings", auth=_auth)
def ops_rental_settings_update(request, payload: SettingsIn, shop_id: int | None = None):
    _guard(request)
    cfg = _cfg_for(_shop(request, shop_id))
    open_t, close_t = _time(payload.open_time, "Pradžia"), _time(payload.close_time, "Pabaiga")
    if close_t <= open_t:
        raise HttpError(400, "Darbo pabaiga turi būti vėliau nei pradžia")
    days = sorted({int(d) for d in payload.working_weekdays if 0 <= int(d) <= 6})
    if not days:
        raise HttpError(400, "Pasirinkite bent vieną darbo dieną")
    if payload.slot_minutes not in (15, 30, 60):
        raise HttpError(400, "Laiko žingsnis: 15, 30 arba 60 min.")
    cfg.is_enabled = payload.is_enabled
    cfg.open_time, cfg.close_time, cfg.working_weekdays = open_t, close_t, days
    cfg.slot_minutes = payload.slot_minutes
    cfg.hold_minutes = max(10, min(int(payload.hold_minutes), 240))
    cfg.min_lead_minutes = max(0, int(payload.min_lead_minutes))
    cfg.max_advance_days = max(1, min(int(payload.max_advance_days), 365))
    cfg.pickup_address = payload.pickup_address.strip()[:255]
    cfg.staff_email = payload.staff_email.strip()[:254]
    cfg.save()
    return _settings_out(cfg)


# ------------------------------------------------------------ daiktai

def _apply_item(item: RentalItem, p: ItemIn) -> None:
    name = p.name.strip()
    if not name:
        raise HttpError(400, "Pavadinimas privalomas")
    slug = slugify(p.slug.strip() or name, allow_unicode=False)[:200]
    if not slug:
        raise HttpError(400, "Netinkamas adresas (slug)")
    clash = RentalItem.objects.filter(shop_id=item.shop_id, slug=slug).exclude(id=item.id or 0)
    if clash.exists():
        raise HttpError(400, f"Adresas „{slug}“ jau naudojamas")
    deposit = _dec(p.deposit_gross, "Užstatas")
    if deposit <= 0:
        raise HttpError(400, "Užstatas privalomas")
    if p.min_days < 1 or p.max_days < p.min_days:
        raise HttpError(400, "Neteisinga nuomos trukmė")
    if p.source_product_id:
        from catalog.models import Product
        if not Product.objects.filter(id=p.source_product_id).exists():
            raise HttpError(400, "Prekė nerasta")
    item.name, item.slug = name[:255], slug
    item.short_description, item.description = p.short_description.strip(), p.description
    item.specs = [{"name": s.name.strip(), "value": s.value.strip()} for s in p.specs if s.name.strip()]
    item.deposit_gross = deposit
    item.min_days, item.max_days = p.min_days, p.max_days
    item.buffer_minutes = max(0, int(p.buffer_minutes))
    item.is_active, item.sort_order = p.is_active, p.sort_order
    item.seo_title, item.seo_description = p.seo_title.strip()[:255], p.seo_description.strip()[:320]
    item.source_product_id = p.source_product_id or None


@router.get("/rentals/items", auth=_auth)
def ops_rental_items(request, shop_id: int | None = None):
    _guard(request)
    shop = _shop(request, shop_id)
    qs = RentalItem.objects.filter(shop=shop).prefetch_related("prices", "images", "units")
    return [_item_out(i, full=False) for i in qs]


@router.post("/rentals/items", auth=_auth)
def ops_rental_item_create(request, payload: ItemIn, shop_id: int | None = None):
    _guard(request)
    item = RentalItem(shop=_shop(request, shop_id))
    _apply_item(item, payload)
    item.save()
    return _item_out(_item(item.id))


@router.get("/rentals/items/{item_id}", auth=_auth)
def ops_rental_item(request, item_id: int):
    _guard(request)
    return _item_out(_item(item_id))


@router.put("/rentals/items/{item_id}", auth=_auth)
def ops_rental_item_update(request, item_id: int, payload: ItemIn):
    _guard(request)
    item = _item(item_id)
    _apply_item(item, payload)
    item.save()
    return _item_out(_item(item.id))


@router.put("/rentals/items/{item_id}/prices", auth=_auth)
def ops_rental_item_prices(request, item_id: int, payload: PricesIn):
    _guard(request)
    item = _item(item_id)
    rows = {}
    for p in payload.prices:
        if p.days < 1 or p.days > 365:
            raise HttpError(400, "Parų skaičius 1–365")
        if p.days in rows:
            raise HttpError(400, f"{p.days} par. kaina nurodyta du kartus")
        rows[p.days] = _dec(p.price_gross, f"{p.days} par. kaina")
    if 1 not in rows:
        raise HttpError(400, "Būtina vienos paros kaina (ji – mažiausias mokėjimas internetu)")
    with transaction.atomic():
        item.prices.all().delete()
        RentalPrice.objects.bulk_create([RentalPrice(item=item, days=d, price_gross=v)
                                         for d, v in sorted(rows.items())])
        item.extra_day_gross = _dec(payload.extra_day_gross, "Papildomos paros kaina", allow_none=True)
        item.save(update_fields=["extra_day_gross", "updated_at"])
    return _item_out(_item(item.id))


def _copy_image(item: RentalItem, src, sort_order: int) -> RentalItemImage | None:
    if not src.image:
        return None
    try:
        with src.image.open("rb") as fh:
            data = fh.read()
    except Exception:
        return None
    img = RentalItemImage(item=item, alt_text=src.alt_text or item.name, sort_order=sort_order)
    img.image.save(src.image.name.rsplit("/", 1)[-1], ContentFile(data), save=True)
    return img


@router.post("/rentals/items/{item_id}/copy-from-product", auth=_auth)
def ops_rental_item_copy(request, item_id: int, payload: CopyIn):
    """Vienkartinis kopijavimas: po jo nuomos turinys taisomas atskirai."""
    _guard(request)
    from catalog.localization import localize_product
    from catalog.models import Product

    item = _item(item_id)
    product = (Product.objects.prefetch_related("translations", "images",
                                                "feature_values__feature",
                                                "feature_values__feature_value")
               .filter(id=payload.product_id).first())
    if product is None:
        raise HttpError(404, "Prekė nerasta")
    lang = item.shop.default_language_code or "lt"
    if payload.text:
        loc = localize_product(product, language_code=lang)
        item.description = loc.get("description") or product.description or ""
        item.seo_title = (loc.get("seo_title") or "")[:255]
        item.seo_description = (loc.get("seo_description") or "")[:320]
        specs = []
        for fv in product.feature_values.all():
            label = getattr(fv.feature_value, "label", "") or fv.feature_value.value
            unit = f" {fv.feature.unit}" if fv.feature.unit else ""
            specs.append({"name": fv.feature.name, "value": f"{label}{unit}"})
        if specs:
            item.specs = specs
    item.source_product = product
    item.save()
    copied = 0
    if payload.images:
        start = item.images.count()
        for i, src in enumerate(product.images.order_by("sort_order", "id")):
            copied += int(_copy_image(item, src, start + i) is not None)
    out = _item_out(_item(item.id))
    out["copied_images"] = copied
    return out


@router.post("/rentals/items/{item_id}/images", auth=_auth)
def ops_rental_item_upload(request, item_id: int, file: UploadedFile, alt_text: str = ""):
    _guard(request)
    item = _item(item_id)
    if (file.content_type or "") not in IMAGE_TYPES:
        raise HttpError(400, "Netinkamas failas – reikalingas JPEG/PNG/WebP/AVIF")
    if (file.size or 0) > MAX_IMAGE_BYTES:
        raise HttpError(400, "Failas per didelis (daugiausia 10 MB)")
    from PIL import Image

    try:
        with Image.open(file) as im:
            im.verify()
    except Exception:
        raise HttpError(400, "Failas nėra tinkamas paveikslėlis")
    file.seek(0)
    img = RentalItemImage.objects.create(item=item, image=file, alt_text=alt_text.strip()[:255],
                                         sort_order=item.images.count())
    return _image_out(img)


@router.put("/rentals/images/{image_id}", auth=_auth)
def ops_rental_image_update(request, image_id: int, payload: ImageIn):
    _guard(request)
    img = RentalItemImage.objects.filter(id=image_id).first()
    if img is None:
        raise HttpError(404, "Nuotrauka nerasta")
    img.alt_text, img.sort_order = payload.alt_text.strip()[:255], payload.sort_order
    img.save(update_fields=["alt_text", "sort_order"])
    return _image_out(img)


@router.delete("/rentals/images/{image_id}", auth=_auth)
def ops_rental_image_delete(request, image_id: int):
    _guard(request)
    img = RentalItemImage.objects.filter(id=image_id).first()
    if img is None:
        raise HttpError(404, "Nuotrauka nerasta")
    img.image.delete(save=False)
    img.delete()
    return {"ok": True}


# ------------------------------------------------------------ vienetai

def _apply_unit(u: RentalUnit, p: UnitIn) -> None:
    if not p.label.strip():
        raise HttpError(400, "Vieneto pavadinimas privalomas")
    if p.status not in RentalUnit.Status.values:
        raise HttpError(400, "Neteisinga būsena")
    u.label, u.serial_number = p.label.strip()[:80], p.serial_number.strip()[:120]
    u.status, u.notes = p.status, p.notes


@router.post("/rentals/items/{item_id}/units", auth=_auth)
def ops_rental_unit_create(request, item_id: int, payload: UnitIn):
    _guard(request)
    u = RentalUnit(item=_item(item_id))
    _apply_unit(u, payload)
    u.save()
    return _unit_out(u)


@router.put("/rentals/units/{unit_id}", auth=_auth)
def ops_rental_unit_update(request, unit_id: int, payload: UnitIn):
    _guard(request)
    u = RentalUnit.objects.filter(id=unit_id).first()
    if u is None:
        raise HttpError(404, "Vienetas nerastas")
    _apply_unit(u, payload)
    u.save()
    out = _unit_out(u)
    out["future_bookings"] = (RentalBooking.objects.filter(
        unit=u, status__in=[RentalBooking.Status.PENDING, RentalBooking.Status.CONFIRMED])
        .count() if u.status != RentalUnit.Status.ACTIVE else 0)
    return out


@router.delete("/rentals/units/{unit_id}", auth=_auth)
def ops_rental_unit_delete(request, unit_id: int):
    _guard(request)
    u = RentalUnit.objects.filter(id=unit_id).first()
    if u is None:
        raise HttpError(404, "Vienetas nerastas")
    if u.bookings.exists():
        raise HttpError(409, "Vienetas turi rezervacijų – pažymėkite jį „Nurašytas“")
    u.delete()
    return {"ok": True}


# ------------------------------------------------------------ uždarytos dienos

@router.get("/rentals/blackouts", auth=_auth)
def ops_rental_blackouts(request, shop_id: int | None = None):
    _guard(request)
    shop = _shop(request, shop_id)
    return [{"id": b.id, "starts_on": b.starts_on, "ends_on": b.ends_on, "reason": b.reason}
            for b in RentalBlackout.objects.filter(shop=shop, ends_on__gte=date.today()
                                                   - timedelta(days=30))]


@router.post("/rentals/blackouts", auth=_auth)
def ops_rental_blackout_create(request, payload: BlackoutIn, shop_id: int | None = None):
    _guard(request)
    if payload.ends_on < payload.starts_on:
        raise HttpError(400, "Pabaiga ankstesnė nei pradžia")
    b = RentalBlackout.objects.create(shop=_shop(request, shop_id), starts_on=payload.starts_on,
                                      ends_on=payload.ends_on, reason=payload.reason.strip()[:255])
    return {"id": b.id, "starts_on": b.starts_on, "ends_on": b.ends_on, "reason": b.reason}


@router.delete("/rentals/blackouts/{blackout_id}", auth=_auth)
def ops_rental_blackout_delete(request, blackout_id: int):
    _guard(request)
    RentalBlackout.objects.filter(id=blackout_id).delete()
    return {"ok": True}


# ------------------------------------------------------------ kalendorius, rezervacijos

@router.get("/rentals/calendar", auth=_auth)
def ops_rental_calendar(request, date_from: date, date_to: date, shop_id: int | None = None):
    _guard(request)
    shop = _shop(request, shop_id)
    if date_to < date_from or (date_to - date_from) > timedelta(days=93):
        raise HttpError(400, "Laikotarpis – iki 93 dienų")
    cfg = _cfg_for(shop)
    tz = svc.shop_tz(shop)
    start = datetime.combine(date_from, time.min, tz)
    end = datetime.combine(date_to + timedelta(days=1), time.min, tz)
    units = (RentalUnit.objects.filter(item__shop=shop).exclude(status=RentalUnit.Status.RETIRED)
             .select_related("item").order_by("item__sort_order", "item_id", "id"))
    bookings = (RentalBooking.objects.filter(shop=shop, pickup_at__lt=end, blocked_until__gt=start)
                .exclude(status=RentalBooking.Status.CANCELLED)
                .select_related("item", "unit", "shop", "order"))
    return {
        "date_from": date_from, "date_to": date_to,
        "closed_dates": svc.closed_dates(cfg, date_from, date_to),
        "units": [{**_unit_out(u), "item_name": u.item.name} for u in units],
        "bookings": [_booking_out(b) for b in bookings],
    }


@router.get("/rentals/bookings", auth=_auth)
def ops_rental_bookings(request, status: str = "", q: str = "", date_from: date | None = None,
                        date_to: date | None = None, shop_id: int | None = None):
    _guard(request)
    shop = _shop(request, shop_id)
    qs = RentalBooking.objects.filter(shop=shop).select_related("item", "unit", "shop", "order")
    if status:
        qs = qs.filter(status__in=[s for s in status.split(",") if s])
    if q.strip():
        term = q.strip()
        cond = (Q(customer_name__icontains=term) | Q(customer_email__icontains=term)
                | Q(customer_phone__icontains=term))
        if term.isdigit():
            cond |= Q(id=int(term)) | Q(order_id=int(term))
        qs = qs.filter(cond)
    tz = svc.shop_tz(shop)
    if date_from:
        qs = qs.filter(return_at__gte=datetime.combine(date_from, time.min, tz))
    if date_to:
        qs = qs.filter(pickup_at__lt=datetime.combine(date_to + timedelta(days=1), time.min, tz))
    return [_booking_out(b) for b in qs.order_by("pickup_at")[:300]]


@router.get("/rentals/bookings/{booking_id}", auth=_auth)
def ops_rental_booking(request, booking_id: int):
    _guard(request)
    return _booking_out(_booking(booking_id), events=True)


@router.post("/rentals/quote", auth=_auth)
def ops_rental_quote(request, payload: OpsQuoteIn):
    _guard(request)
    item = _item(payload.item_id)
    cfg = _cfg_for(item.shop)
    try:
        qt = svc.quote(cfg, item, svc.parse_dt(payload.pickup_at, item.shop),
                       svc.parse_dt(payload.return_at, item.shop), online=False,
                       prefer_unit_id=payload.unit_id)
    except svc.RentalError as exc:
        raise _err(exc)
    return {"available": qt.available, "unit_id": qt.unit.id if qt.unit else None,
            "days": qt.days, "price_gross": svc.money(qt.price_gross),
            "min_prepay_gross": svc.money(qt.min_prepay_gross),
            "deposit_gross": svc.money(qt.deposit_gross)}


@router.post("/rentals/bookings", auth=_auth)
def ops_rental_booking_create(request, payload: AdminBookingIn):
    user = _guard(request)
    item = _item(payload.item_id)
    cfg = _cfg_for(item.shop)
    if not payload.full_name.strip():
        raise HttpError(400, "Kliento vardas privalomas")
    try:
        b = svc.create_admin_booking(
            cfg=cfg, item=item, unit_id=payload.unit_id,
            pickup=svc.parse_dt(payload.pickup_at, item.shop),
            ret=svc.parse_dt(payload.return_at, item.shop), email=payload.email,
            full_name=payload.full_name.strip()[:200], phone=payload.phone.strip()[:40],
            notes=payload.notes.strip(), staff_notes=payload.staff_notes.strip(), created_by=user)
    except svc.RentalError as exc:
        raise _err(exc)
    return _booking_out(_booking(b.id), events=True)


def _action(booking_id: int, fn):
    try:
        b = fn(_booking(booking_id))
    except svc.RentalError as exc:
        raise _err(exc)
    return _booking_out(_booking(b.id), events=True)


@router.post("/rentals/bookings/{booking_id}/pickup", auth=_auth)
def ops_rental_pickup(request, booking_id: int, payload: PickupIn):
    user = _guard(request)
    return _action(booking_id, lambda b: svc.mark_picked_up(
        b, user=user, deposit_received=payload.deposit_received,
        balance_collected=payload.balance_collected, notes=payload.notes.strip()))


@router.post("/rentals/bookings/{booking_id}/return", auth=_auth)
def ops_rental_return(request, booking_id: int, payload: ReturnIn):
    user = _guard(request)
    retained = _dec(payload.deposit_retained_gross or "0", "Išskaičiuota suma")
    return _action(booking_id, lambda b: svc.mark_returned(
        b, user=user, damage_notes=payload.damage_notes, deposit_retained_gross=retained,
        balance_collected=payload.balance_collected))


@router.post("/rentals/bookings/{booking_id}/extend", auth=_auth)
def ops_rental_extend(request, booking_id: int, payload: ExtendIn):
    user = _guard(request)
    b = _booking(booking_id)
    try:
        new_return = svc.parse_dt(payload.return_at, b.shop)
    except svc.RentalError as exc:
        raise _err(exc)
    return _action(booking_id, lambda b: svc.extend_booking(b, new_return_at=new_return, user=user))


@router.post("/rentals/bookings/{booking_id}/cancel", auth=_auth)
def ops_rental_cancel(request, booking_id: int, payload: CancelIn):
    user = _guard(request)
    return _action(booking_id, lambda b: svc.cancel_booking(b, user=user, reason=payload.reason.strip()))


@router.post("/rentals/bookings/{booking_id}/note", auth=_auth)
def ops_rental_note(request, booking_id: int, payload: NoteIn):
    user = _guard(request)
    b = _booking(booking_id)
    if not payload.text.strip():
        raise HttpError(400, "Tuščia pastaba")
    svc.log_event(b, "note", payload.text.strip(), user=user)
    return _booking_out(_booking(b.id), events=True)
