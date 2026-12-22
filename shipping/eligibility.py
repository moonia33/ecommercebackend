"""Pristatymo būdo tinkamumas krepšeliui ir nemokamo pristatymo slenkstis.

Ribos – `ShippingMethod.max_*` (0 = neribojama): visas krepšelis turi neviršyti
svorio, kiekviena prekė (pasukta bet kuria kryptimi) – tilpti į talpą, o bendras
tūris – neviršyti talpos tūrio. Prekės su nežinomu svoriu/matmenimis (0) leidžiamos
tik su `allow_unknown_size`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal


@dataclass
class Parcel:
    weight_g: int = 0
    volume_cm3: int = 0
    unknown_weight: list[str] = field(default_factory=list)
    unknown_dims: list[str] = field(default_factory=list)
    lines: list[tuple[str, tuple[int, int, int]]] = field(default_factory=list)
    locker_excluded: list[str] = field(default_factory=list)


def _label(variant) -> str:
    product = getattr(variant, "product", None)
    return (getattr(product, "name", "") or getattr(variant, "sku", "") or "").strip()


def _locker_excluded_category_ids(category_ids: set[int]) -> set[int]:
    """Kategorijos, kurios pačios ar jų protėvis pažymėtos `locker_excluded`."""
    if not category_ids:
        return set()
    from catalog.models import Category

    flagged = list(Category.objects.filter(locker_excluded=True).values_list("tree_id", "lft", "rght"))
    if not flagged:
        return set()
    out = set()
    for cid, tree_id, lft, rght in Category.objects.filter(id__in=category_ids).values_list(
            "id", "tree_id", "lft", "rght"):
        if any(t == tree_id and fl <= lft and rght <= fr for t, fl, fr in flagged):
            out.add(cid)
    return out


def parcel_for_items(items) -> Parcel:
    """`items` – CartItem/OrderLine tipo objektai su `.variant` ir `.qty`."""
    p = Parcel()
    items = list(items)
    excluded = _locker_excluded_category_ids({
        cid for it in items
        if (cid := getattr(getattr(getattr(it, "variant", None), "product", None), "category_id", None))
    })
    for it in items:
        v = getattr(it, "variant", None)
        if v is None or getattr(getattr(v, "product", None), "is_gift_card", False):
            continue
        qty = max(int(getattr(it, "qty", 0) or 0), 0)
        if not qty:
            continue
        label = _label(v)
        if getattr(v.product, "category_id", None) in excluded:
            p.locker_excluded.append(label)
        weight = int(getattr(v, "weight_g", 0) or 0)
        if weight > 0:
            p.weight_g += weight * qty
        else:
            p.unknown_weight.append(label)
        dims = tuple(sorted(
            (int(getattr(v, "length_cm", 0) or 0), int(getattr(v, "width_cm", 0) or 0),
             int(getattr(v, "height_cm", 0) or 0)),
            reverse=True,
        ))
        if all(dims):
            p.volume_cm3 += dims[0] * dims[1] * dims[2] * qty
            p.lines.append((label, dims))
        else:
            p.unknown_dims.append(label)
    return p


def _kg(grams: int) -> str:
    return f"{Decimal(grams) / 1000:.1f}".rstrip("0").rstrip(".").replace(".", ",")


def unfit_reason(method, parcel: Parcel) -> str:
    """Tuščia eilutė – krepšelis tinka; kitaip – priežastis pirkėjui."""
    name = getattr(method, "name", "") or getattr(method, "code", "")
    allow_unknown = bool(getattr(method, "allow_unknown_size", True))
    max_weight = int(getattr(method, "max_weight_g", 0) or 0)
    box = tuple(sorted(
        (int(getattr(method, "max_length_cm", 0) or 0), int(getattr(method, "max_width_cm", 0) or 0),
         int(getattr(method, "max_height_cm", 0) or 0)),
        reverse=True,
    ))
    has_box = all(box)

    if max_weight:
        if parcel.weight_g > max_weight:
            return (f"{name}: krepšelio svoris {_kg(parcel.weight_g)} kg viršija "
                    f"{_kg(max_weight)} kg ribą")
        if parcel.unknown_weight and not allow_unknown:
            return f"{name}: nežinomas prekės „{parcel.unknown_weight[0]}“ svoris"
    if has_box:
        if parcel.locker_excluded:
            return f"{name}: prekė „{parcel.locker_excluded[0]}“ netelpa (didelių gabaritų prekė)"
        for label, dims in parcel.lines:
            if any(d > b for d, b in zip(dims, box)):
                return f"{name}: prekė „{label}“ netelpa ({'×'.join(map(str, dims))} cm)"
        if parcel.volume_cm3 > box[0] * box[1] * box[2]:
            return f"{name}: krepšelio prekės netelpa į vieną siuntą"
        if parcel.unknown_dims and not allow_unknown:
            return f"{name}: nežinomi prekės „{parcel.unknown_dims[0]}“ matmenys"
    return ""


def free_shipping_threshold(*, shop_id: int | None, method_code: str, country_code: str) -> Decimal | None:
    """Parduotuvės politikos slenkstis (konkreti šalis pirmiau už bendrą)."""
    if not shop_id:
        return None
    from shipping.models import ShopShippingMethodPolicy

    pol = (
        ShopShippingMethodPolicy.objects.filter(
            shop_id=shop_id, method__code=method_code, is_active=True,
            country_code__in=["", (country_code or "").upper()],
        )
        .order_by("-country_code")
        .first()
    )
    if pol is None or pol.free_over_gross is None:
        return None
    return Decimal(pol.free_over_gross)
