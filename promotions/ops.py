"""Ops API (ecommerceadmin): kuponai ir akcijos (PromoRule)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.text import slugify
from ninja import Schema
from ninja.errors import HttpError

from checkout.ops.shared import _auth, _to_iso, router
from cms.ops import _guard

from .models import (
    Coupon,
    CouponRedemption,
    PromoRule,
    PromoRuleCondition,
    PromoRuleConditionGroup,
    SalesChannel,
)

STATUS_LABELS = {
    "active": "Galioja",
    "scheduled": "Suplanuota",
    "expired": "Pasibaigė",
    "disabled": "Išjungta",
    "used_up": "Išnaudota",
}


def _status(obj, *, now=None) -> str:
    now = now or timezone.now()
    if not obj.is_active:
        return "disabled"
    if obj.end_at and now > obj.end_at:
        return "expired"
    limit = getattr(obj, "usage_limit_total", None)
    if limit is not None and int(obj.times_redeemed) >= int(limit):
        return "used_up"
    if obj.start_at and now < obj.start_at:
        return "scheduled"
    return "active"


def _status_q(status: str, *, now, has_limit: bool) -> Q:
    used_up = Q(usage_limit_total__isnull=False, times_redeemed__gte=F("usage_limit_total"))
    expired = Q(end_at__isnull=False, end_at__lt=now)
    scheduled = Q(start_at__isnull=False, start_at__gt=now)
    if status == "disabled":
        return Q(is_active=False)
    q = Q(is_active=True)
    if status == "expired":
        return q & expired
    q &= ~expired
    if status == "used_up":
        return q & used_up if has_limit else Q(pk__in=[])
    if has_limit:
        q &= ~used_up
    if status == "scheduled":
        return q & scheduled
    if status == "active":
        return q & ~scheduled
    raise HttpError(400, f"Nežinoma būsena: {status}")


def _discount(percent_off, amount_off) -> tuple[int | None, Decimal | None]:
    if percent_off is not None and amount_off not in (None, ""):
        raise HttpError(400, "Nurodykite arba procentą, arba sumą, ne abu.")
    if percent_off is not None:
        pct = int(percent_off)
        if not 1 <= pct <= 100:
            raise HttpError(400, "Procentas turi būti nuo 1 iki 100.")
        return pct, None
    if amount_off not in (None, ""):
        try:
            amt = Decimal(str(amount_off)).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            raise HttpError(400, "Neteisinga suma.")
        if amt <= 0 or amt >= Decimal(10000000000):
            raise HttpError(400, "Suma turi būti didesnė už 0.")
        return None, amt
    return None, None


def _discount_patch(obj, payload, sent: set[str]):
    """PATCH: keičiamas tik atsiųstas laukas; nauja reikšmė išvalo kitą nuolaidos tipą."""
    if obj.pk is None:
        return _discount(payload.percent_off, payload.amount_off_net_eur)
    pct, amt = obj.percent_off, obj.amount_off_net_eur
    if "percent_off" in sent:
        pct = payload.percent_off
        if pct is not None and "amount_off_net_eur" not in sent:
            amt = None
    if "amount_off_net_eur" in sent:
        amt = payload.amount_off_net_eur
        if amt not in (None, "") and "percent_off" not in sent:
            pct = None
    return _discount(pct, amt)


def _period(start_at, end_at):
    if start_at and end_at and end_at <= start_at:
        raise HttpError(400, "Pabaiga turi būti vėliau nei pradžia.")
    return start_at, end_at


def _text(value: str, limit: int, label: str) -> str:
    value = (value or "").strip()
    if len(value) > limit:
        raise HttpError(400, f"{label} per ilgas: daugiausia {limit} simb., įvesta {len(value)}.")
    return value


def _money(v) -> str | None:
    return None if v is None else str(v)


def _bump_listing():
    from catalog.signals import bump_listing_ver

    transaction.on_commit(bump_listing_ver)


# --- Lookups -----------------------------------------------------------------


class OpsPromoLookupOption(Schema):
    id: int
    code: str = ""
    name: str


class OpsPromoLookupsOut(Schema):
    shops: list[OpsPromoLookupOption]
    channels: list[OpsPromoLookupOption]
    customer_groups: list[OpsPromoLookupOption]
    shipping_methods: list[OpsPromoLookupOption]


@router.get("/promotions/lookups", response=OpsPromoLookupsOut, auth=_auth)
def ops_promotions_lookups(request):
    from accounts.models import CustomerGroup
    from api.models import Shop
    from shipping.models import ShippingMethod

    _guard(request)

    def opts(qs):
        return [OpsPromoLookupOption(id=int(o.id), code=o.code or "", name=o.name or o.code or "")
                for o in qs]

    return OpsPromoLookupsOut(
        shops=opts(Shop.objects.filter(is_active=True).order_by("name")),
        channels=opts(SalesChannel.objects.filter(is_active=True)),
        customer_groups=opts(CustomerGroup.objects.filter(is_active=True)),
        shipping_methods=opts(ShippingMethod.objects.filter(is_active=True).order_by("sort_order", "name")),
    )


# --- Kuponai -----------------------------------------------------------------


class OpsCouponOut(Schema):
    id: int
    code: str
    name: str
    status: str
    status_label: str
    is_active: bool
    percent_off: int | None = None
    amount_off_net_eur: str | None = None
    apply_on_discounted_items: bool
    free_shipping: bool
    free_shipping_method_ids: list[int] = []
    usage_limit_total: int | None = None
    usage_limit_per_user: int | None = None
    times_redeemed: int
    start_at: str = ""
    end_at: str = ""
    created_at: str
    updated_at: str


class OpsCouponRedemptionOut(Schema):
    order_id: int
    order_status: str
    payment_status: str
    customer_email: str
    order_total_gross: str
    created_at: str


class OpsCouponDetailOut(OpsCouponOut):
    redemptions: list[OpsCouponRedemptionOut] = []


class OpsCouponListOut(Schema):
    page: int
    page_size: int
    total_count: int
    results: list[OpsCouponOut]


class OpsCouponIn(Schema):
    code: str = ""
    name: str = ""
    is_active: bool = True
    percent_off: int | None = None
    amount_off_net_eur: str | None = None
    apply_on_discounted_items: bool = False
    free_shipping: bool = False
    free_shipping_method_ids: list[int] = []
    usage_limit_total: int | None = None
    usage_limit_per_user: int | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None


def _free_shipping_ids(c: Coupon) -> list[int]:
    ids = [int(m.id) for m in c.free_shipping_methods.all()]
    if ids or not c.free_shipping_methods_json:
        return ids
    from shipping.models import ShippingMethod

    # Senas JSON kodų sąrašas rodomas kaip ID — išsaugojus jis perkeliamas į M2M.
    return sorted(ShippingMethod.objects.filter(code__in=list(c.free_shipping_methods_json))
                  .values_list("id", flat=True))


def _coupon_out(c: Coupon, cls=OpsCouponOut, **extra):
    status = _status(c)
    return cls(
        id=int(c.id),
        code=c.code,
        name=c.name or "",
        status=status,
        status_label=STATUS_LABELS[status],
        is_active=bool(c.is_active),
        percent_off=c.percent_off,
        amount_off_net_eur=_money(c.amount_off_net_eur),
        apply_on_discounted_items=bool(c.apply_on_discounted_items),
        free_shipping=bool(c.free_shipping),
        free_shipping_method_ids=_free_shipping_ids(c),
        usage_limit_total=c.usage_limit_total,
        usage_limit_per_user=c.usage_limit_per_user,
        times_redeemed=int(c.times_redeemed),
        start_at=_to_iso(c.start_at),
        end_at=_to_iso(c.end_at),
        created_at=_to_iso(c.created_at),
        updated_at=_to_iso(c.updated_at),
        **extra,
    )


def _coupon_detail(c: Coupon) -> OpsCouponDetailOut:
    reds = (
        CouponRedemption.objects.filter(coupon=c)
        .select_related("order", "order__user", "user")
        .order_by("-created_at", "-id")[:100]
    )
    redemptions = [
        OpsCouponRedemptionOut(
            order_id=int(r.order_id),
            order_status=r.order.status or "",
            payment_status=r.order.payment_status or "",
            customer_email=(getattr(r.order.user, "email", "") or getattr(r.user, "email", "") or ""),
            order_total_gross=str(r.order.total_gross),
            created_at=_to_iso(r.created_at),
        )
        for r in reds
    ]
    return _coupon_out(c, OpsCouponDetailOut, redemptions=redemptions)


def _get_coupon(coupon_id: int) -> Coupon:
    c = Coupon.objects.prefetch_related("free_shipping_methods").filter(id=int(coupon_id)).first()
    if c is None:
        raise HttpError(404, "Kuponas nerastas")
    return c


def _coupon_code(raw: str) -> str:
    code = slugify((raw or "").strip()).lower()
    if not code:
        raise HttpError(400, "Kupono kodas privalomas (raidės, skaičiai, brūkšneliai).")
    if len(code) > 40:
        raise HttpError(400, f"Kupono kodas per ilgas: daugiausia 40 simb., įvesta {len(code)}.")
    return code


def _apply_coupon(c: Coupon, payload: OpsCouponIn, sent: set[str]) -> None:
    from shipping.models import ShippingMethod

    if "code" in sent or c.pk is None:
        code = _coupon_code(payload.code)
        if Coupon.objects.filter(code=code).exclude(pk=c.pk).exists():
            raise HttpError(400, f"Kuponas „{code}“ jau yra.")
        if c.pk and code != c.code and int(c.times_redeemed) > 0:
            raise HttpError(400, "Panaudoto kupono kodo keisti negalima — sukurkite naują kuponą.")
        c.code = code
    if "name" in sent:
        c.name = _text(payload.name, 150, "Pavadinimas")
    for f in ("is_active", "apply_on_discounted_items", "free_shipping"):
        if f in sent:
            setattr(c, f, bool(getattr(payload, f)))
    if sent & {"percent_off", "amount_off_net_eur"} or c.pk is None:
        c.percent_off, c.amount_off_net_eur = _discount_patch(c, payload, sent)
    for f in ("usage_limit_total", "usage_limit_per_user"):
        if f in sent:
            v = getattr(payload, f)
            if v is not None and int(v) < 1:
                raise HttpError(400, "Limitas turi būti bent 1 arba tuščias.")
            setattr(c, f, v)
    if sent & {"start_at", "end_at"}:
        c.start_at = payload.start_at if "start_at" in sent else c.start_at
        c.end_at = payload.end_at if "end_at" in sent else c.end_at
        _period(c.start_at, c.end_at)
    if c.percent_off is None and c.amount_off_net_eur is None and not c.free_shipping:
        raise HttpError(400, "Nurodykite nuolaidą (% arba sumą) arba nemokamą pristatymą.")

    methods = None
    if "free_shipping_method_ids" in sent:
        ids = sorted({int(i) for i in payload.free_shipping_method_ids})
        methods = list(ShippingMethod.objects.filter(id__in=ids))
        if len(methods) != len(ids):
            raise HttpError(400, "Nerastas pristatymo būdas.")
    c.save()
    if methods is not None:
        c.free_shipping_methods.set(methods)
        if c.free_shipping_methods_json:
            Coupon.objects.filter(pk=c.pk).update(free_shipping_methods_json=[])


@router.get("/promotions/coupons", response=OpsCouponListOut, auth=_auth)
def ops_coupons_list(request, q: str = "", status: str = "", page: int = 1, page_size: int = 50):
    _guard(request)
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 50), 200))
    qs = Coupon.objects.prefetch_related("free_shipping_methods").order_by("-created_at", "-id")
    term = (q or "").strip()
    if term:
        qs = qs.filter(Q(code__icontains=term) | Q(name__icontains=term))
    if status:
        qs = qs.filter(_status_q(status, now=timezone.now(), has_limit=True))
    total = qs.count()
    rows = qs[(page - 1) * page_size: page * page_size]
    return OpsCouponListOut(page=page, page_size=page_size, total_count=total,
                            results=[_coupon_out(c) for c in rows])


@router.get("/promotions/coupons/{coupon_id}", response=OpsCouponDetailOut, auth=_auth)
def ops_coupon_detail(request, coupon_id: int):
    _guard(request)
    return _coupon_detail(_get_coupon(coupon_id))


@router.post("/promotions/coupons", response=OpsCouponDetailOut, auth=_auth)
def ops_coupon_create(request, payload: OpsCouponIn):
    _guard(request)
    c = Coupon()
    with transaction.atomic():
        _apply_coupon(c, payload, set(payload.model_fields_set) | {"code"})
    return _coupon_detail(_get_coupon(c.id))


@router.patch("/promotions/coupons/{coupon_id}", response=OpsCouponDetailOut, auth=_auth)
def ops_coupon_update(request, coupon_id: int, payload: OpsCouponIn):
    _guard(request)
    with transaction.atomic():
        c = Coupon.objects.select_for_update().filter(id=int(coupon_id)).first()
        if c is None:
            raise HttpError(404, "Kuponas nerastas")
        _apply_coupon(c, payload, set(payload.model_fields_set))
    return _coupon_detail(_get_coupon(c.id))


@router.delete("/promotions/coupons/{coupon_id}", response={204: None}, auth=_auth)
def ops_coupon_delete(request, coupon_id: int):
    _guard(request)
    with transaction.atomic():
        # Ta pati eilutės rakinimo tvarka kaip reserve_coupon_for_order.
        c = Coupon.objects.select_for_update().filter(id=int(coupon_id)).first()
        if c is None:
            raise HttpError(404, "Kuponas nerastas")
        if int(c.times_redeemed) > 0 or CouponRedemption.objects.filter(coupon=c).exists():
            raise HttpError(409, "Kuponas jau panaudotas užsakymuose — jį galima tik išjungti.")
        c.delete()
    return 204, None


# --- Akcijos (PromoRule) -----------------------------------------------------

CONDITION_KINDS = tuple(PromoRuleCondition._KIND_FIELD)
KIND_LABELS = {
    "category": "Kategorija",
    "brand": "Prekės ženklas",
    "product": "Prekė",
    "variant": "Variantas",
    "product_group": "Kolekcija",
    "feature_value": "Savybė",
}


class OpsPromoConditionIn(Schema):
    kind: str
    target_id: int


class OpsPromoConditionOut(OpsPromoConditionIn):
    kind_label: str
    label: str


class OpsPromoGroupIn(Schema):
    conditions: list[OpsPromoConditionIn]


class OpsPromoGroupOut(Schema):
    conditions: list[OpsPromoConditionOut]


class OpsPromoRuleOut(Schema):
    id: int
    name: str
    status: str
    status_label: str
    is_active: bool
    priority: int
    percent_off: int | None = None
    amount_off_net_eur: str | None = None
    start_at: str = ""
    end_at: str = ""
    shop_id: int | None = None
    shop_name: str = ""
    channel_ids: list[int] = []
    customer_group_ids: list[int] = []
    customer_group_names: list[str] = []
    groups: list[OpsPromoGroupOut] = []
    created_at: str
    updated_at: str


class OpsPromoRuleListOut(Schema):
    page: int
    page_size: int
    total_count: int
    results: list[OpsPromoRuleOut]


class OpsPromoRuleIn(Schema):
    name: str = ""
    is_active: bool = True
    priority: int = 0
    percent_off: int | None = None
    amount_off_net_eur: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    shop_id: int | None = None
    channel_ids: list[int] = []
    customer_group_ids: list[int] = []
    groups: list[OpsPromoGroupIn] = []


def _target_label(kind: str, obj) -> str:
    if obj is None:
        return "—"
    if kind == "variant":
        product = getattr(obj, "product", None)
        return f"{obj.sku} · {getattr(product, 'name', '')}".strip(" ·")
    if kind == "feature_value":
        feature = getattr(obj, "feature", None)
        value = getattr(obj, "label", "") or obj.value
        return f"{getattr(feature, 'name', '') or getattr(feature, 'code', '')}: {value}"
    return getattr(obj, "name", "") or str(obj)


def _condition_out(kind: str, obj) -> OpsPromoConditionOut:
    return OpsPromoConditionOut(kind=kind, target_id=int(obj.id) if obj else 0,
                                kind_label=KIND_LABELS.get(kind, kind), label=_target_label(kind, obj))


def _rule_groups(rule: PromoRule) -> list[OpsPromoGroupOut]:
    groups = []
    db_groups = list(rule.condition_groups.all())
    for g in db_groups:
        conds = [_condition_out(c.kind, getattr(c, PromoRuleCondition._KIND_FIELD.get(c.kind, ""), None))
                 for c in g.conditions.all() if c.kind in PromoRuleCondition._KIND_FIELD]
        if not conds:
            # Tuščia grupė variklyje (OR) atitinka visas prekes.
            return []
        groups.append(OpsPromoGroupOut(conditions=conds))
    if not db_groups and rule.scope != PromoRule.Scope.ALL:
        obj = getattr(rule, rule.scope, None)
        if obj is not None:
            groups.append(OpsPromoGroupOut(conditions=[_condition_out(rule.scope, obj)]))
    return groups


def _rule_qs():
    cond = PromoRuleCondition.objects.select_related(
        "category", "brand", "product", "variant__product", "product_group", "feature_value__feature")
    from django.db.models import Prefetch

    return PromoRule.objects.select_related(
        "shop", "category", "brand", "product", "variant__product",
    ).prefetch_related(
        "channels", "customer_groups",
        Prefetch("condition_groups", queryset=PromoRuleConditionGroup.objects.order_by("sort_order", "id")),
        Prefetch("condition_groups__conditions", queryset=cond),
    )


def _rule_out(r: PromoRule) -> OpsPromoRuleOut:
    status = _status(r)
    groups = list(r.customer_groups.all())
    return OpsPromoRuleOut(
        id=int(r.id),
        name=r.name or "",
        status=status,
        status_label=STATUS_LABELS[status],
        is_active=bool(r.is_active),
        priority=int(r.priority),
        percent_off=r.percent_off,
        amount_off_net_eur=_money(r.amount_off_net_eur),
        start_at=_to_iso(r.start_at),
        end_at=_to_iso(r.end_at),
        shop_id=r.shop_id,
        shop_name=(r.shop.name if r.shop else ""),
        channel_ids=[int(c.id) for c in r.channels.all()],
        customer_group_ids=[int(g.id) for g in groups],
        customer_group_names=[g.name for g in groups],
        groups=_rule_groups(r),
        created_at=_to_iso(r.created_at),
        updated_at=_to_iso(r.updated_at),
    )


def _get_rule(rule_id: int) -> PromoRule:
    r = _rule_qs().filter(id=int(rule_id)).first()
    if r is None:
        raise HttpError(404, "Akcija nerasta")
    return r


def _condition_targets(groups: list[OpsPromoGroupIn]) -> dict[str, dict[int, object]]:
    from catalog.models import (
        Brand,
        Category,
        FeatureValue,
        Product,
        ProductGroup,
        Variant,
    )

    models = {"category": Category, "brand": Brand, "product": Product, "variant": Variant,
              "product_group": ProductGroup, "feature_value": FeatureValue}
    wanted: dict[str, set[int]] = {}
    for g in groups:
        for c in g.conditions:
            if c.kind not in models:
                raise HttpError(400, f"Nežinomas sąlygos tipas: {c.kind}")
            wanted.setdefault(c.kind, set()).add(int(c.target_id))
    found: dict[str, dict[int, object]] = {}
    for kind, ids in wanted.items():
        found[kind] = {int(o.id): o for o in models[kind].objects.filter(id__in=ids)}
        missing = ids - set(found[kind])
        if missing:
            raise HttpError(400, f"{KIND_LABELS[kind]} nerasta: {', '.join(map(str, sorted(missing)))}")
    return found


def _apply_rule(r: PromoRule, payload: OpsPromoRuleIn, sent: set[str]) -> None:
    from accounts.models import CustomerGroup
    from api.models import Shop

    if "name" in sent or r.pk is None:
        r.name = _text(payload.name, 200, "Pavadinimas")
        if not r.name:
            raise HttpError(400, "Akcijos pavadinimas privalomas.")
    if "is_active" in sent:
        r.is_active = bool(payload.is_active)
    if "priority" in sent:
        r.priority = int(payload.priority or 0)
    if sent & {"percent_off", "amount_off_net_eur"} or r.pk is None:
        r.percent_off, r.amount_off_net_eur = _discount_patch(r, payload, sent)
        if r.percent_off is None and r.amount_off_net_eur is None:
            raise HttpError(400, "Nurodykite nuolaidą: % arba sumą.")
    if sent & {"start_at", "end_at"}:
        r.start_at = payload.start_at if "start_at" in sent else r.start_at
        r.end_at = payload.end_at if "end_at" in sent else r.end_at
        _period(r.start_at, r.end_at)
    if "shop_id" in sent:
        if payload.shop_id and not Shop.objects.filter(id=int(payload.shop_id)).exists():
            raise HttpError(400, "Parduotuvė nerasta.")
        r.shop_id = int(payload.shop_id) if payload.shop_id else None

    channels = groups = None
    if "channel_ids" in sent:
        ids = {int(i) for i in payload.channel_ids}
        channels = list(SalesChannel.objects.filter(id__in=ids))
        if len(channels) != len(ids):
            raise HttpError(400, "Nerastas pardavimo kanalas.")
    if "customer_group_ids" in sent:
        ids = {int(i) for i in payload.customer_group_ids}
        groups = list(CustomerGroup.objects.filter(id__in=ids))
        if len(groups) != len(ids):
            raise HttpError(400, "Nerasta klientų grupė.")
    targets = None
    if "groups" in sent:
        payload_groups = [g for g in payload.groups if g.conditions]
        targets = _condition_targets(payload_groups)
        # Sąlygos visada saugomos grupėmis — legacy scope išvalomas.
        r.scope = PromoRule.Scope.ALL
        r.category = r.brand = r.product = r.variant = None

    r.save()
    if channels is not None:
        r.channels.set(channels)
        if r.allowed_channels_json:
            PromoRule.objects.filter(pk=r.pk).update(allowed_channels_json=[])
    if groups is not None:
        r.customer_groups.set(groups)
    if targets is not None:
        r.condition_groups.all().delete()
        for idx, g in enumerate(payload_groups):
            grp = PromoRuleConditionGroup.objects.create(promo_rule=r, sort_order=idx)
            for c in g.conditions:
                field = PromoRuleCondition._KIND_FIELD[c.kind]
                PromoRuleCondition.objects.create(
                    group=grp, kind=c.kind, **{field: targets[c.kind][int(c.target_id)]})
    _bump_listing()


@router.get("/promotions/rules", response=OpsPromoRuleListOut, auth=_auth)
def ops_promo_rules_list(request, q: str = "", status: str = "", page: int = 1, page_size: int = 50):
    _guard(request)
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 50), 200))
    qs = _rule_qs().order_by("-priority", "name", "id")
    term = (q or "").strip()
    if term:
        qs = qs.filter(name__icontains=term)
    if status:
        qs = qs.filter(_status_q(status, now=timezone.now(), has_limit=False))
    total = qs.count()
    rows = qs[(page - 1) * page_size: page * page_size]
    return OpsPromoRuleListOut(page=page, page_size=page_size, total_count=total,
                               results=[_rule_out(r) for r in rows])


@router.get("/promotions/rules/{rule_id}", response=OpsPromoRuleOut, auth=_auth)
def ops_promo_rule_detail(request, rule_id: int):
    _guard(request)
    return _rule_out(_get_rule(rule_id))


@router.post("/promotions/rules", response=OpsPromoRuleOut, auth=_auth)
def ops_promo_rule_create(request, payload: OpsPromoRuleIn):
    _guard(request)
    r = PromoRule()
    with transaction.atomic():
        _apply_rule(r, payload, set(payload.model_fields_set) | {"name", "groups"})
    return _rule_out(_get_rule(r.id))


@router.patch("/promotions/rules/{rule_id}", response=OpsPromoRuleOut, auth=_auth)
def ops_promo_rule_update(request, rule_id: int, payload: OpsPromoRuleIn):
    _guard(request)
    with transaction.atomic():
        r = PromoRule.objects.select_for_update().filter(id=int(rule_id)).first()
        if r is None:
            raise HttpError(404, "Akcija nerasta")
        _apply_rule(r, payload, set(payload.model_fields_set))
    return _rule_out(_get_rule(r.id))


@router.delete("/promotions/rules/{rule_id}", response={204: None}, auth=_auth)
def ops_promo_rule_delete(request, rule_id: int):
    _guard(request)
    r = _get_rule(rule_id)
    with transaction.atomic():
        r.delete()
        _bump_listing()
    return 204, None
