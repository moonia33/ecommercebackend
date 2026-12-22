"""Nuomos logika: laikas, kainos, prieinamumas, rezervacija, užsakymas, veiksmai."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from django.conf import settings as dj_settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import (
    RENTAL_SHIPPING_METHOD,
    RentalBlackout,
    RentalBooking,
    RentalBookingEvent,
    RentalItem,
    RentalSettings,
    RentalUnit,
)

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")
DAY = timedelta(days=1)
ACTIVE = RentalBooking.ACTIVE_STATUSES
RENTAL_TERMS_KIND = "rental_terms"
# Automatiškai atšauktos (neapmokėta laiku) – atkuriamos, jei apmokama vėliau.
REVIVABLE_CANCELS = ("hold_expired", "order_cancelled")


class RentalError(Exception):
    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def q2(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def money(value) -> str:
    return f"{q2(value or 0):.2f}"


# ------------------------------------------------------------ laikas

def shop_tz(shop) -> ZoneInfo:
    try:
        return ZoneInfo(getattr(shop, "timezone", "") or "Europe/Vilnius")
    except Exception:
        return ZoneInfo("Europe/Vilnius")


def get_settings(shop) -> RentalSettings | None:
    if shop is None:
        return None
    return RentalSettings.objects.select_related("shop").filter(shop=shop).first()


def enabled_settings(shop) -> RentalSettings:
    cfg = get_settings(shop)
    if cfg is None or not cfg.is_enabled:
        raise RentalError("Nuoma šioje parduotuvėje neprieinama", 404)
    return cfg


def parse_dt(value, shop) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
        except ValueError:
            raise RentalError("Neteisinga data ir laikas")
    if timezone.is_naive(dt):
        dt = dt.replace(tzinfo=shop_tz(shop))
    return dt


def local(dt: datetime, shop) -> datetime:
    return dt.astimezone(shop_tz(shop))


def fmt_local(dt: datetime | None, shop) -> str:
    return f"{local(dt, shop):%Y-%m-%d %H:%M}" if dt else ""


def closed_dates(cfg: RentalSettings, d_from: date, d_to: date) -> list[date]:
    """Dienos, kai atsiimti ir grąžinti negalima: ne darbo savaitės diena,
    valstybinė šventė (shipping.Holiday) arba nuomos uždarymas."""
    from shipping.models import Holiday

    country = (cfg.shop.default_country_code or "LT").upper()
    closed = set(Holiday.objects.filter(is_active=True, country_code=country,
                                        date__gte=d_from, date__lte=d_to)
                 .values_list("date", flat=True))
    for b in RentalBlackout.objects.filter(shop_id=cfg.shop_id, starts_on__lte=d_to, ends_on__gte=d_from):
        d = max(b.starts_on, d_from)
        while d <= min(b.ends_on, d_to):
            closed.add(d)
            d += DAY
    weekdays = {int(x) for x in (cfg.working_weekdays or [])}
    out, d = [], d_from
    while d <= d_to:
        if d.weekday() not in weekdays or d in closed:
            out.append(d)
        d += DAY
    return out


def validate_slot(cfg: RentalSettings, dt: datetime, *, label: str) -> None:
    loc = local(dt, cfg.shop)
    if closed_dates(cfg, loc.date(), loc.date()):
        raise RentalError(f"{label}: {loc:%Y-%m-%d} parduotuvė nedirba")
    if loc.second or loc.microsecond:
        raise RentalError(f"{label}: netinkamas laikas")
    t = loc.time()
    if t < cfg.open_time or t > cfg.close_time:
        raise RentalError(f"{label}: galima {cfg.open_time:%H:%M}–{cfg.close_time:%H:%M}")
    slot = int(cfg.slot_minutes or 30)
    offset = (loc.hour * 60 + loc.minute) - (cfg.open_time.hour * 60 + cfg.open_time.minute)
    if offset % slot:
        raise RentalError(f"{label}: laiką rinkitės kas {slot} min.")


def rental_days(pickup: datetime, ret: datetime, shop) -> int:
    """Para = 24 val. nuo atsiėmimo pagal sieninį laiką (vasaros laiko
    perėjimas parų skaičiaus nekeičia)."""
    a = local(pickup, shop).replace(tzinfo=None)
    b = local(ret, shop).replace(tzinfo=None)
    seconds = (b - a).total_seconds()
    return max(1, int(-(-seconds // 86400)))


# ------------------------------------------------------------ kainos

def price_for_days(item: RentalItem, days: int) -> Decimal:
    """Kainų lentelė pagal paras; tarp eilučių ir virš jų – + paros kaina,
    bet niekada brangiau už ilgesnio laikotarpio eilutę."""
    tiers = sorted(item.prices.all(), key=lambda p: p.days)
    if not tiers:
        raise RentalError("Nuomos kaina nenustatyta", 409)
    for p in tiers:
        if p.days == days:
            return q2(p.price_gross)
    lower = [p for p in tiers if p.days < days]
    higher = [p for p in tiers if p.days > days]
    if not lower:
        return q2(tiers[0].price_gross)
    if item.extra_day_gross is None:
        if higher:
            return q2(higher[0].price_gross)
        raise RentalError("Tokiam laikotarpiui kaina nenustatyta", 409)
    base = lower[-1]
    total = q2(base.price_gross + item.extra_day_gross * (days - base.days))
    return min(total, q2(higher[0].price_gross)) if higher else total


def min_prepay(item: RentalItem, price: Decimal) -> Decimal:
    return min(price, price_for_days(item, 1))


# ------------------------------------------------------------ prieinamumas

def _overlapping(units, start: datetime, end: datetime, *, exclude_booking_id=None):
    qs = RentalBooking.objects.filter(unit__in=units, status__in=ACTIVE,
                                      pickup_at__lt=end, blocked_until__gt=start)
    if exclude_booking_id:
        qs = qs.exclude(id=exclude_booking_id)
    return qs


def active_units(item: RentalItem, *, lock: bool = False) -> list[RentalUnit]:
    qs = RentalUnit.objects.filter(item=item, status=RentalUnit.Status.ACTIVE).order_by("id")
    return list(qs.select_for_update() if lock else qs)


def free_unit(item, pickup, blocked_until, *, units=None, exclude_booking_id=None,
              prefer_unit_id=None) -> RentalUnit | None:
    units = active_units(item) if units is None else units
    if not units:
        return None
    busy = set(_overlapping(units, pickup, blocked_until, exclude_booking_id=exclude_booking_id)
               .values_list("unit_id", flat=True))
    free = [u for u in units if u.id not in busy]
    for u in free:
        if prefer_unit_id and u.id == prefer_unit_id:
            return u
    if prefer_unit_id:
        return None
    return free[0] if free else None


def _merge(intervals):
    out = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def _intersect(a, b):
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        s, e = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if s < e:
            out.append([s, e])
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def availability(cfg: RentalSettings, item: RentalItem, d_from: date, d_to: date) -> dict:
    """Uždarytos dienos ir intervalai, kai užimti visi vienetai."""
    tz = shop_tz(cfg.shop)
    start = datetime.combine(d_from, time.min, tz)
    end = datetime.combine(d_to + DAY, time.min, tz)
    expire_stale_holds()
    units = active_units(item)
    if units:
        per_unit = {u.id: [] for u in units}
        for unit_id, s, e in _overlapping(units, start, end).values_list(
                "unit_id", "pickup_at", "blocked_until"):
            per_unit[unit_id].append((max(s, start), min(e, end)))
        busy = None
        for intervals in per_unit.values():
            merged = _merge(intervals)
            busy = merged if busy is None else _intersect(busy, merged)
    else:
        busy = [[start, end]]
    return {
        "date_from": d_from, "date_to": d_to, "units": len(units),
        "closed_dates": closed_dates(cfg, d_from, d_to),
        "busy": [{"start": local(s, cfg.shop), "end": local(e, cfg.shop)} for s, e in busy or []],
    }


@dataclass
class Quote:
    pickup_at: datetime
    return_at: datetime
    blocked_until: datetime
    days: int
    price_gross: Decimal
    min_prepay_gross: Decimal
    deposit_gross: Decimal
    unit: RentalUnit | None

    @property
    def available(self) -> bool:
        return self.unit is not None


def quote(cfg, item, pickup, ret, *, online: bool = True, units=None,
          exclude_booking_id=None, prefer_unit_id=None, now=None) -> Quote:
    now = now or timezone.now()
    if ret <= pickup:
        raise RentalError("Grąžinimas turi būti vėliau nei atsiėmimas")
    validate_slot(cfg, pickup, label="Atsiėmimas")
    validate_slot(cfg, ret, label="Grąžinimas")
    if online:
        if pickup < now + timedelta(minutes=int(cfg.min_lead_minutes or 0)):
            raise RentalError("Šiam laikui užsakyti jau per vėlu, rinkitės vėlesnį atsiėmimą")
        if pickup > now + timedelta(days=int(cfg.max_advance_days or 0)):
            raise RentalError(f"Rezervuoti galima ne daugiau kaip {cfg.max_advance_days} d. į priekį")
    days = rental_days(pickup, ret, cfg.shop)
    if online and days < item.min_days:
        raise RentalError(f"Mažiausia nuomos trukmė – {item.min_days} par.")
    if online and item.max_days and days > item.max_days:
        raise RentalError(f"Ilgiausia nuomos trukmė – {item.max_days} par.")
    price = price_for_days(item, days)
    blocked = ret + timedelta(minutes=int(item.buffer_minutes or 0))
    unit = free_unit(item, pickup, blocked, units=units, exclude_booking_id=exclude_booking_id,
                     prefer_unit_id=prefer_unit_id)
    return Quote(pickup_at=pickup, return_at=ret, blocked_until=blocked, days=days,
                 price_gross=price, min_prepay_gross=min_prepay(item, price),
                 deposit_gross=q2(item.deposit_gross or 0), unit=unit)


# ------------------------------------------------------------ įvykiai, laiškai

def log_event(booking, kind: str, message: str = "", *, user=None, **payload) -> None:
    RentalBookingEvent.objects.create(booking=booking, kind=kind, message=message,
                                      payload=payload, user=user)


def booking_context(b: RentalBooking) -> dict:
    from checkout.surcharges import balance_due, paid_amount_gross

    cfg = get_settings(b.shop)
    ctx = {
        "booking_id": b.id, "item_name": b.item.name, "unit_label": b.unit.label,
        "pickup": fmt_local(b.pickup_at, b.shop), "return": fmt_local(b.return_at, b.shop),
        "days": b.days, "address": (cfg.pickup_address if cfg else "") or b.shop.name,
        "price_gross": b.price_gross, "deposit_gross": b.deposit_gross, "currency": "EUR",
        "customer_name": b.customer_name, "customer_phone": b.customer_phone,
        "customer_email": b.customer_email,
    }
    if b.order_id:
        ctx["order"] = b.order
        ctx["paid_gross"] = paid_amount_gross(order=b.order)
        ctx["balance_gross"] = max(balance_due(order=b.order), Decimal("0"))
    return ctx


def _send(b: RentalBooking, key: str, *, to_email: str = "", **extra) -> bool:
    to_email = to_email or b.customer_email or getattr(getattr(b, "user", None), "email", "")
    if not to_email:
        return False
    try:
        from notifications.services import send_templated_email

        return send_templated_email(
            template_key=key, to_email=to_email,
            language_code=(b.order.customer_language if b.order_id else b.shop.default_language_code),
            shop=b.shop, context={**booking_context(b), **extra}).ok
    except Exception:
        logger.exception("%s email failed for rental %s", key, b.id)
        return False


def send_confirmation(booking_id: int) -> None:
    if not RentalBooking.objects.filter(pk=booking_id, confirmation_sent_at__isnull=True).update(
            confirmation_sent_at=timezone.now()):
        return
    b = RentalBooking.objects.select_related("item", "unit", "shop", "order", "user").get(pk=booking_id)
    _send(b, "rental_confirmed")
    notify_staff(b, "new")


def notify_staff(b: RentalBooking, alert: str) -> bool:
    cfg = get_settings(b.shop)
    if cfg is None or not cfg.staff_email:
        return False
    return _send(b, "rental_staff_alert", to_email=cfg.staff_email, alert=alert)


# ------------------------------------------------------------ užsakymas

def _vat_rate(shop) -> Decimal:
    from catalog.models import TaxClass
    from pricing.services import get_vat_rate

    tax = TaxClass.objects.filter(
        code=getattr(dj_settings, "DEFAULT_SHIPPING_TAX_CLASS_CODE", "standard")).first()
    if tax is None:
        return Decimal("0")
    try:
        return get_vat_rate(country_code=(shop.default_country_code or "LT"), tax_class=tax)
    except Exception:
        return Decimal("0")


def line_name(b: RentalBooking) -> str:
    return f"Nuoma: {b.item.name} ({fmt_local(b.pickup_at, b.shop)} – {fmt_local(b.return_at, b.shop)})"[:255]


def _line_amounts(gross: Decimal, rate: Decimal) -> dict:
    gross = q2(gross)
    net = q2(gross / (Decimal("1") + Decimal(rate)))
    vat = gross - net
    return {"unit_net": net, "unit_vat": vat, "unit_gross": gross,
            "total_net": net, "total_vat": vat, "total_gross": gross}


def _create_order(b: RentalBooking, cfg: RentalSettings, *, user, language_code: str,
                  provider: str, amount: Decimal):
    from checkout.models import Order, OrderLine, PaymentIntent

    shop = b.shop
    country = (shop.default_country_code or "LT").upper()
    zero = Decimal("0.00")
    order = Order.objects.create(
        user=user, shop=shop, status=Order.Status.PENDING, currency=shop.currency or "EUR",
        country_code=country, language_code=(language_code or shop.default_language_code or "lt"),
        shipping_method=RENTAL_SHIPPING_METHOD, shipping_net_manual=zero,
        pickup_point_name=(cfg.pickup_address or shop.name)[:255],
        shipping_full_name=b.customer_name, shipping_phone=b.customer_phone,
        shipping_country_code=country,
        items_net=zero, items_vat=zero, items_gross=zero,
        shipping_net=zero, shipping_vat=zero, shipping_gross=zero,
        total_net=zero, total_vat=zero, total_gross=zero,
    )
    rate = _vat_rate(shop)
    OrderLine.objects.create(order=order, sku=f"NUOMA-{b.item.slug}"[:64], name=line_name(b),
                             vat_rate=rate, qty=1, **_line_amounts(b.price_gross, rate))
    order.recalculate_totals()
    order.save()
    pi = PaymentIntent.objects.create(
        order=order, provider=provider, status=PaymentIntent.Status.PENDING,
        currency=order.currency or "EUR", amount_gross=q2(amount),
        raw_request={"provider": provider, "rental_booking_id": b.id,
                     "created_at": timezone.now().isoformat()})
    if provider == PaymentIntent.Provider.COD:
        from checkout.order_state import mark_order_cod
        mark_order_cod(order)
    return order, pi


def _sync_order_price(b: RentalBooking, *, user=None) -> None:
    if not b.order_id:
        return
    from checkout.surcharges import reconcile_order_balance

    order = b.order
    ln = order.lines.order_by("id").first()
    if ln is not None:
        for k, v in _line_amounts(b.price_gross, ln.vat_rate).items():
            setattr(ln, k, v)
        ln.name = line_name(b)
        ln.save()
    order.recalculate_totals()
    order.save()
    reconcile_order_balance(order=order, reason="Nuomos kainos pakeitimas", user=user)


def _save_booking(b: RentalBooking) -> None:
    try:
        with transaction.atomic():
            b.save()
    except IntegrityError as exc:
        if "rental_booking_no_overlap" in str(exc):
            raise RentalError("Pasirinktas laikas jau užimtas", 409)
        raise


def create_web_booking(*, cfg, item, user, pickup, ret, payment_choice, full_name, phone,
                       notes="", language_code="lt"):
    from checkout.models import PaymentIntent

    if payment_choice not in (RentalBooking.PaymentChoice.MINIMUM, RentalBooking.PaymentChoice.FULL):
        raise RentalError("Neteisingas mokėjimo pasirinkimas")
    with transaction.atomic():
        units = active_units(item, lock=True)
        expire_stale_holds()
        q = quote(cfg, item, pickup, ret, units=units)
        if q.unit is None:
            raise RentalError("Pasirinktas laikas jau užimtas", 409)
        prepay = q.price_gross if payment_choice == RentalBooking.PaymentChoice.FULL else q.min_prepay_gross
        b = RentalBooking(
            shop=cfg.shop, item=item, unit=q.unit, user=user, source=RentalBooking.Source.WEB,
            status=RentalBooking.Status.PENDING, pickup_at=q.pickup_at, return_at=q.return_at,
            blocked_until=q.blocked_until, days=q.days, price_gross=q.price_gross,
            payment_choice=payment_choice, prepay_gross=prepay, deposit_gross=q.deposit_gross,
            customer_name=full_name, customer_email=(user.email or ""), customer_phone=phone,
            customer_notes=notes,
            hold_expires_at=timezone.now() + timedelta(minutes=int(cfg.hold_minutes or 30)))
        _save_booking(b)
        order, pi = _create_order(b, cfg, user=user, language_code=language_code,
                                  provider=PaymentIntent.Provider.MONTONIO, amount=prepay)
        b.order = order
        b.save(update_fields=["order", "updated_at"])
        log_event(b, "created", user=user, payment_choice=payment_choice, prepay=money(prepay))
    return b, order, pi


def create_admin_booking(*, cfg, item, pickup, ret, email, full_name, phone, notes="",
                         staff_notes="", unit_id=None, created_by=None):
    from django.contrib.auth import get_user_model

    from checkout.models import PaymentIntent

    email = (email or "").strip().lower()
    if not email:
        raise RentalError("Kliento el. paštas privalomas")
    User = get_user_model()
    with transaction.atomic():
        user, created = User.objects.get_or_create(email=email, defaults={"is_active": True})
        if created:
            user.set_unusable_password()
            user.save(update_fields=["password"])
        units = active_units(item, lock=True)
        expire_stale_holds()
        q = quote(cfg, item, pickup, ret, online=False, units=units, prefer_unit_id=unit_id)
        if q.unit is None:
            raise RentalError("Pasirinktas laikas jau užimtas", 409)
        b = RentalBooking(
            shop=cfg.shop, item=item, unit=q.unit, user=user, source=RentalBooking.Source.ADMIN,
            status=RentalBooking.Status.CONFIRMED, pickup_at=q.pickup_at, return_at=q.return_at,
            blocked_until=q.blocked_until, days=q.days, price_gross=q.price_gross,
            payment_choice=RentalBooking.PaymentChoice.STORE, prepay_gross=Decimal("0.00"),
            deposit_gross=q.deposit_gross, customer_name=full_name, customer_email=email,
            customer_phone=phone, customer_notes=notes, staff_notes=staff_notes,
            created_by=created_by, confirmation_sent_at=timezone.now())
        _save_booking(b)
        order, _ = _create_order(b, cfg, user=user, language_code=cfg.shop.default_language_code,
                                 provider=PaymentIntent.Provider.COD, amount=q.price_gross)
        b.order = order
        b.save(update_fields=["order", "updated_at"])
        log_event(b, "created", user=created_by, source="admin")
    transaction.on_commit(lambda: _send(
        RentalBooking.objects.select_related("item", "unit", "shop", "order").get(pk=b.pk),
        "rental_confirmed"))
    return b


def start_montonio_payment(b: RentalBooking, pi, *, language_code: str, method: str = "",
                           preferred_provider: str = "") -> str:
    from checkout.models import PaymentIntent
    from payments import montonio as montonio_svc

    order = b.order
    partial = q2(pi.amount_gross) != q2(order.total_gross)
    try:
        res = montonio_svc.create_order_payment(
            order=order, language_code=language_code,
            preferred_provider=(preferred_provider or None),
            method=(method or "paymentInitiation"),
            amount_override=(pi.amount_gross if partial else None),
            description=(f"Nuomos rezervacija #{b.id} (avansas)" if partial
                         else f"Nuomos rezervacija #{b.id}"))
    except montonio_svc.MontonioError as exc:
        pi.status = PaymentIntent.Status.FAILED
        pi.save(update_fields=["status", "updated_at"])
        from checkout.order_state import mark_order_cancelled
        mark_order_cancelled(order)
        raise RentalError("Mokėjimo sistemos klaida, bandykite dar kartą", 502) from exc
    pi.external_id = res.uuid
    pi.redirect_url = res.payment_url
    pi.status = PaymentIntent.Status.REDIRECTED
    pi.raw_request = {**(pi.raw_request or {}), "montonio_order": res.raw_response}
    pi.save(update_fields=["external_id", "redirect_url", "status", "raw_request", "updated_at"])
    return res.payment_url


def on_order_paid(order_id: int) -> None:
    """finalize_paid_order kablys: rezervacija patvirtinama, likutis – AUTO priemoka."""
    with transaction.atomic():
        _on_order_paid(order_id)


def _on_order_paid(order_id: int) -> None:
    from checkout.surcharges import reconcile_order_balance

    b = (RentalBooking.objects.select_for_update(of=("self",))
         .select_related("item", "unit", "shop", "order").filter(order_id=order_id).first())
    if b is None:
        return
    if b.status == RentalBooking.Status.PENDING or (
            b.status == RentalBooking.Status.CANCELLED and b.cancel_reason in REVIVABLE_CANCELS):
        reactivated = b.status == RentalBooking.Status.CANCELLED
        b.status = RentalBooking.Status.CONFIRMED
        b.hold_expires_at = None
        b.cancelled_at = None
        b.cancel_reason = ""
        try:
            _save_booking(b)
        except RentalError:
            b.refresh_from_db()
            log_event(b, "conflict", "Apmokėta po rezervacijos galiojimo, laikas jau užimtas – "
                                     "grąžinkite pinigus arba pasiūlykite kitą laiką")
            transaction.on_commit(lambda: notify_staff(b, "conflict"))
            return
        log_event(b, "paid", "Apmokėta (po rezervacijos galiojimo)" if reactivated else "Apmokėta")
        transaction.on_commit(lambda: send_confirmation(b.id))
    elif b.status == RentalBooking.Status.CANCELLED:
        log_event(b, "conflict", "Apmokėta atšaukta rezervacija – grąžinkite pinigus užsakyme")
        transaction.on_commit(lambda: notify_staff(b, "conflict"))
        return
    reconcile_order_balance(order=b.order, reason="Nuomos likutis (mokamas atsiimant)")


# ------------------------------------------------------------ admino veiksmai

def cancel_booking_record(b: RentalBooking, *, reason: str, user=None) -> None:
    b.status = RentalBooking.Status.CANCELLED
    b.cancelled_at = timezone.now()
    b.cancel_reason = reason[:255]
    b.hold_expires_at = None
    b.save(update_fields=["status", "cancelled_at", "cancel_reason", "hold_expires_at", "updated_at"])
    log_event(b, "cancelled", reason, user=user)


def expire_stale_holds(*, now=None) -> int:
    from checkout.models import Order

    now = now or timezone.now()
    n = 0
    for pk in list(RentalBooking.objects.filter(status=RentalBooking.Status.PENDING,
                                                hold_expires_at__lt=now).values_list("pk", flat=True)):
        with transaction.atomic():
            b = (RentalBooking.objects.select_for_update(of=("self",))
                 .filter(pk=pk, status=RentalBooking.Status.PENDING).first())
            if b is None or (b.order_id and Order.objects.filter(
                    pk=b.order_id, payment_status__in=Order.PAID_PAYMENT_STATUSES).exists()):
                continue
            cancel_booking_record(b, reason="hold_expired")
            n += 1
    return n


def _lock(b: RentalBooking) -> RentalBooking:
    return (RentalBooking.objects.select_for_update(of=("self",))
            .select_related("item", "unit", "shop", "order").get(pk=b.pk))


def collect_balance(b: RentalBooking, *, user=None) -> Decimal:
    """Parduotuvėje sumokėtas likutis: atsiskaitymas atsiimant arba AUTO priemoka."""
    from checkout.models import Order, PaymentIntent, Surcharge
    from checkout.order_state import mark_order_paid
    from checkout.services import finalize_paid_order
    from checkout.surcharges import mark_surcharge_paid

    order = b.order
    if order is None:
        return Decimal("0")
    collected = Decimal("0")
    for pi in PaymentIntent.objects.filter(
            order=order, status=PaymentIntent.Status.PENDING,
            provider__in=[PaymentIntent.Provider.COD, PaymentIntent.Provider.BANK_TRANSFER]):
        pi.status = PaymentIntent.Status.SUCCEEDED
        pi.save(update_fields=["status", "updated_at"])
        collected += Decimal(pi.amount_gross)
    if collected:
        order.refresh_from_db()
        if order.payment_status not in Order.PAID_PAYMENT_STATUSES:
            mark_order_paid(order)
        finalize_paid_order(order_id=order.id)
    for s in order.surcharges.filter(direction=Surcharge.Direction.CHARGE,
                                     status=Surcharge.Status.PENDING):
        s.method = Surcharge.Method.STORE
        s.save(update_fields=["method", "updated_at"])
        mark_surcharge_paid(surcharge=s, user=user)
        collected += Decimal(s.amount_gross)
    if collected:
        log_event(b, "payment", f"Parduotuvėje sumokėta {money(collected)} €", user=user)
    return collected


def mark_picked_up(b: RentalBooking, *, user=None, deposit_received: bool = False,
                   balance_collected: bool = False, notes: str = "") -> RentalBooking:
    with transaction.atomic():
        b = _lock(b)
        if b.status != RentalBooking.Status.CONFIRMED:
            raise RentalError("Atsiimti galima tik patvirtintą rezervaciją", 409)
        out = (RentalBooking.objects.filter(unit_id=b.unit_id, status=RentalBooking.Status.PICKED_UP)
               .exclude(pk=b.pk).first())
        if out is not None:
            raise RentalError(f"{b.unit.label} dar negrąžintas (rezervacija #{out.id}): pirma "
                              f"pažymėkite grąžinimą", 409)
        if b.deposit_gross > 0 and not deposit_received:
            raise RentalError(f"Užstatas privalomas: pažymėkite, kad gavote {money(b.deposit_gross)} €")
        if balance_collected:
            collect_balance(b, user=user)
        b.status = RentalBooking.Status.PICKED_UP
        b.picked_up_at = timezone.now()
        if b.deposit_gross > 0:
            b.deposit_status = RentalBooking.DepositStatus.HELD
        if notes:
            b.staff_notes = "\n".join(x for x in (b.staff_notes, notes) if x)
        b.save()
        log_event(b, "picked_up", notes, user=user, deposit_received=bool(deposit_received))
    return b


def mark_returned(b: RentalBooking, *, user=None, damage_notes: str = "",
                  deposit_retained_gross: Decimal | None = None, balance_collected: bool = False,
                  returned_at: datetime | None = None) -> RentalBooking:
    from checkout.models import Order

    with transaction.atomic():
        b = _lock(b)
        if b.status != RentalBooking.Status.PICKED_UP:
            raise RentalError("Grąžinti galima tik atsiimtą nuomą", 409)
        retained = q2(deposit_retained_gross or 0)
        if retained < 0 or retained > b.deposit_gross:
            raise RentalError("Išskaičiuota suma negali viršyti užstato")
        if retained and not damage_notes.strip():
            raise RentalError("Išskaičiuojant užstatą, aprašykite žalą")
        if balance_collected:
            collect_balance(b, user=user)
        b.status = RentalBooking.Status.RETURNED
        b.returned_at = returned_at or timezone.now()
        b.damage_notes = damage_notes.strip()
        b.deposit_retained_gross = retained
        if b.deposit_gross > 0:
            b.deposit_status = (RentalBooking.DepositStatus.RETAINED if retained
                                else RentalBooking.DepositStatus.RETURNED)
        b.save()
        late = b.returned_at > b.return_at + timedelta(minutes=15)
        log_event(b, "returned", b.damage_notes, user=user, deposit_retained=money(retained),
                  late=late)
        if b.order_id:
            order = b.order
            if order.status != Order.Status.CANCELLED:
                order.delivery_status = Order.DeliveryStatus.DELIVERED
                order.save(update_fields=["delivery_status", "updated_at"])
    return b


def extend_booking(b: RentalBooking, *, new_return_at: datetime, user=None) -> RentalBooking:
    with transaction.atomic():
        b = _lock(b)
        if b.status not in (RentalBooking.Status.CONFIRMED, RentalBooking.Status.PICKED_UP):
            raise RentalError("Pratęsti galima tik patvirtintą arba atsiimtą nuomą", 409)
        cfg = get_settings(b.shop)
        if cfg is None:
            raise RentalError("Nuoma nesukonfigūruota", 409)
        if new_return_at <= b.return_at:
            raise RentalError("Naujas grąžinimo laikas turi būti vėlesnis nei dabartinis")
        validate_slot(cfg, new_return_at, label="Grąžinimas")
        blocked = new_return_at + timedelta(minutes=int(b.item.buffer_minutes or 0))
        clash = _overlapping([b.unit], b.pickup_at, blocked, exclude_booking_id=b.id).first()
        if clash is not None:
            raise RentalError(
                f"Pratęsti negalima: {b.unit.label} rezervuotas nuo {fmt_local(clash.pickup_at, b.shop)} "
                f"(rezervacija #{clash.id})", 409)
        old = fmt_local(b.return_at, b.shop)
        b.return_at = new_return_at
        b.blocked_until = blocked
        b.days = rental_days(b.pickup_at, new_return_at, b.shop)
        b.price_gross = price_for_days(b.item, b.days)
        b.return_reminder_sent_at = None
        b.overdue_notified_at = None
        _save_booking(b)
        _sync_order_price(b, user=user)
        log_event(b, "extended", f"{old} → {fmt_local(new_return_at, b.shop)}", user=user,
                  days=b.days, price=money(b.price_gross))
    return b


def cancel_booking(b: RentalBooking, *, user=None, reason: str = "") -> RentalBooking:
    from checkout.models import Order
    from checkout.order_state import mark_order_cancelled

    with transaction.atomic():
        b = _lock(b)
        if b.status not in (RentalBooking.Status.PENDING, RentalBooking.Status.CONFIRMED):
            raise RentalError("Atšaukti galima tik neatsiimtą rezervaciją", 409)
        cancel_booking_record(b, reason=reason or "admin", user=user)
        order = b.order
        if order is not None and order.status != Order.Status.CANCELLED:
            if order.payment_status in Order.PAID_PAYMENT_STATUSES:
                log_event(b, "note", "Užsakymas apmokėtas – pinigų grąžinimą tvarkykite užsakyme",
                          user=user)
            else:
                mark_order_cancelled(order)
    return b


# ------------------------------------------------------------ priminimai

def _claim(b: RentalBooking, field: str) -> bool:
    return bool(RentalBooking.objects.filter(pk=b.pk, **{f"{field}__isnull": True})
                .update(**{field: timezone.now()}))


def send_reminders(*, now=None) -> dict:
    now = now or timezone.now()
    out = {"pickup": 0, "return": 0, "overdue": 0, "no_show": 0}
    base = RentalBooking.objects.select_related("item", "unit", "shop", "order", "user")
    for b in base.filter(status=RentalBooking.Status.CONFIRMED, pickup_reminder_sent_at__isnull=True,
                         pickup_at__gt=now, pickup_at__lte=now + timedelta(hours=24)):
        if b.created_at > b.pickup_at - timedelta(hours=24):
            continue
        if _claim(b, "pickup_reminder_sent_at") and _send(b, "rental_pickup_reminder"):
            out["pickup"] += 1
    for b in base.filter(status=RentalBooking.Status.PICKED_UP, return_reminder_sent_at__isnull=True,
                         return_at__gt=now, return_at__lte=now + timedelta(hours=3)):
        if _claim(b, "return_reminder_sent_at") and _send(b, "rental_return_reminder"):
            out["return"] += 1
    for b in base.filter(status=RentalBooking.Status.PICKED_UP, overdue_notified_at__isnull=True,
                         return_at__lt=now - timedelta(minutes=30)):
        if _claim(b, "overdue_notified_at"):
            log_event(b, "overdue", "Negrąžinta laiku")
            out["overdue"] += int(notify_staff(b, "overdue"))
    for b in base.filter(status=RentalBooking.Status.CONFIRMED, overdue_notified_at__isnull=True,
                         pickup_at__lt=now - timedelta(hours=2)):
        if _claim(b, "overdue_notified_at"):
            log_event(b, "no_show", "Neatsiimta laiku")
            out["no_show"] += int(notify_staff(b, "no_show"))
    return out


# ------------------------------------------------------------ teisiniai sutikimai

def consent_definitions(shop, language_code: str | None) -> list[dict]:
    """Pirkimo taisyklės + privatumas (kaip checkout'e) ir nuomos taisyklės."""
    from legal.services import (
        _legacy_definitions,
        _title,
        checkout_definitions,
        current_version,
        document_url,
        documents_for_shop,
    )

    defs = [d for d in (checkout_definitions(shop, language_code) or _legacy_definitions())
            if d["kind"] != RENTAL_TERMS_KIND]
    doc = documents_for_shop(shop).get(RENTAL_TERMS_KIND)
    ver = current_version(doc) if doc is not None and doc.is_active else None
    if ver is not None:
        defs.append({"kind": RENTAL_TERMS_KIND, "name": _title(doc, ver, language_code, shop),
                     "document_version": ver.version, "required": True,
                     "url": document_url(doc), "version_obj": ver})
    return defs


def validate_consents(shop, language_code, submitted: dict[str, str]) -> list[dict]:
    defs = consent_definitions(shop, language_code)
    missing = [d["kind"] for d in defs if d["kind"] not in submitted]
    if missing:
        raise RentalError(f"Trūksta sutikimų: {', '.join(missing)}")
    if any(submitted[d["kind"]] != d["document_version"] for d in defs):
        raise RentalError("Taisyklės atnaujintos, perkraukite puslapį", 409)
    return defs


def record_consents(order, user, defs: list[dict], *, request=None, language_code: str = "") -> None:
    from api.client_ip import client_ip
    from checkout.models import OrderConsent
    from legal.models import LegalAcceptance
    from legal.services import record_acceptance

    ip = client_ip(request) if request is not None else None
    ua = (request.META.get("HTTP_USER_AGENT") or "").strip() if request is not None else ""
    for d in defs:
        ver = d.get("version_obj")
        OrderConsent.objects.create(order=order, kind=d["kind"], document_version=d["document_version"],
                                    legal_version=ver, ip_address=ip, user_agent=ua)
        if ver is not None:
            record_acceptance(user=user, version=ver, request=request, order=order,
                              language_code=language_code, source=LegalAcceptance.Source.CHECKOUT)
