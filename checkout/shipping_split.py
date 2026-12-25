"""Siuntimas kartu / atskirai (BZ-43).

Fizinės krepšelio prekės skirstomos į grupes pagal sandėlio tipą:
`local` (savas / centrinis sandėlis, be offer'io) ir `remote` (tiekėjų
sandėliai). Kai krepšelyje yra abi grupės ir nuotolinė vėlesnė, pirkėjas
renkasi: `together` – viena siunta pagal vėliausią terminą, `split` – dvi
siuntos, kiekviena su savo terminu ir pilna pristatymo kaina. Dovanų
kortelės (skaitmeninės) į grupes nepatenka.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

GROUP_LOCAL = "local"
GROUP_REMOTE = "remote"
GROUP_ORDER = (GROUP_LOCAL, GROUP_REMOTE)

PREF_TOGETHER = "together"
PREF_SPLIT = "split"


def warehouse_group(warehouse_id: int | None) -> str:
    from shipping.services import _warehouse_kind_code

    wh = _warehouse_kind_code(int(warehouse_id)) if warehouse_id else None
    return GROUP_REMOTE if wh and wh[0] == "remote" else GROUP_LOCAL


def _item_warehouse_id(item) -> int | None:
    offer = getattr(item, "offer", None) if getattr(item, "offer_id", None) else None
    return int(offer.warehouse_id) if offer is not None and offer.warehouse_id else None


def _dw_get(dw, key: str):
    if dw is None:
        return None
    if isinstance(dw, dict):
        return dw.get(key)
    return getattr(dw, key, None)


def _as_date(raw) -> date | None:
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None


def build_shipping_groups(*, items, out_items) -> list[dict]:
    """Grupės iš krepšelio eilučių ir jų serializuotų (`CartItemOut`) atitikmenų.

    Grupės terminas – vėliausias jos prekių terminas. Grąžina
    `[{"key", "item_ids", "delivery_window"}]` fiksuota tvarka (local, remote).
    """
    out_by_id = {int(o.id): o for o in out_items}
    groups: dict[str, dict] = {}
    for it in items:
        out = out_by_id.get(int(it.id))
        if out is None or getattr(out, "is_gift_card", False):
            continue
        key = warehouse_group(_item_warehouse_id(it))
        g = groups.setdefault(key, {"key": key, "item_ids": [], "delivery_window": None})
        g["item_ids"].append(int(it.id))
        dw = getattr(out, "delivery_window", None)
        dw_max = _as_date(_dw_get(dw, "max_date"))
        dw_min = _as_date(_dw_get(dw, "min_date"))
        if dw_max is None or dw_min is None:
            continue
        cur = g["delivery_window"]
        if cur is None:
            g["delivery_window"] = {
                "min_date": dw_min.isoformat(),
                "max_date": dw_max.isoformat(),
                "kind": str(_dw_get(dw, "kind") or "estimated"),
                "rule_code": str(_dw_get(dw, "rule_code") or ""),
                "source": str(_dw_get(dw, "source") or ""),
            }
            continue
        if dw_max > date.fromisoformat(cur["max_date"]):
            cur.update(
                max_date=dw_max.isoformat(),
                kind=str(_dw_get(dw, "kind") or "estimated"),
                rule_code=str(_dw_get(dw, "rule_code") or ""),
                source=str(_dw_get(dw, "source") or ""),
            )
        if dw_min > date.fromisoformat(cur["min_date"]):
            cur["min_date"] = dw_min.isoformat()
    return [groups[k] for k in GROUP_ORDER if k in groups]


def split_available(groups: list[dict]) -> bool:
    """Atskirai siųsti verta tik kai nuotolinės prekės atvyks vėliau."""
    if len(groups) < 2:
        return False
    by_key = {g["key"]: g for g in groups}
    local_dw = (by_key.get(GROUP_LOCAL) or {}).get("delivery_window")
    remote_dw = (by_key.get(GROUP_REMOTE) or {}).get("delivery_window")
    if not local_dw or not remote_dw:
        return True
    return remote_dw["max_date"] > local_dw["max_date"]


def resolve_preference(requested: str | None, groups: list[dict]) -> str:
    req = (requested or "").strip().lower()
    if req == PREF_SPLIT and split_available(groups):
        return PREF_SPLIT
    return PREF_TOGETHER


def charged_parcels(
    *,
    preference: str,
    groups_count: int,
    physical_gross: Decimal,
    free_over_gross: Decimal | None,
) -> int:
    """Kiek siuntų apmokestinama pilna pristatymo kaina.

    `split` – kiekviena fizinė siunta mokama; kai fizinių prekių suma
    pasiekia nemokamo pristatymo ribą, viena siunta nemokama, kita mokama.
    """
    if groups_count <= 0:
        return 0
    parcels = groups_count if preference == PREF_SPLIT else 1
    if free_over_gross is not None and Decimal(free_over_gross) >= 0 and Decimal(physical_gross) >= Decimal(free_over_gross):
        parcels -= 1
    return max(0, parcels)


def _snapshot_groups(order) -> list[dict]:
    return [g for g in (order.shipping_groups or []) if isinstance(g, dict) and g.get("key")]


def billable_parcels(order) -> int:
    """recalculate_totals(): kiek siuntų apmokestinti dabar.

    Split užsakyme, kai ops pašalina visas vienos grupės prekes, ta siunta
    nebeegzistuoja – jos kaina nebeskaičiuojama. Nemokamų siuntų skaičius
    (checkout'e pasiekta riba) išlaikomas.
    """
    stored = int(order.shipping_charged_parcels)
    groups = _snapshot_groups(order)
    if order.shipping_preference != PREF_SPLIT or not groups:
        return stored
    # Grupės – pagal checkout'o nuotrauką (nepriklauso nuo vėlesnių sandėlių
    # pakeitimų). Po checkout'o pridėtos eilutės (pvz. prekės pakeitimas) –
    # nežinia, kuria siunta keliaus, todėl paliekama checkout'o kaina.
    snap_ids = {int(i) for g in groups for i in (g.get("line_ids") or [])}
    ids = {
        ln.id for ln in order.lines.select_related("variant__product")
        if not getattr(getattr(ln.variant, "product", None), "is_gift_card", False)
    }
    if ids - snap_ids:
        return stored
    live = sum(
        1 for g in groups if ids & {int(i) for i in (g.get("line_ids") or [])})
    free = max(0, len(groups) - stored)
    return max(0, live - free)


def recompute_charged_parcels(order) -> int:
    """Apmokestintų siuntų skaičius pagal dabartinį pristatymo būdą
    (pvz. ops pakeitus vežėją – kito būdo nemokamo pristatymo riba)."""
    from checkout.services import get_free_shipping_threshold

    physical = [
        ln for ln in order.lines.select_related("variant__product")
        if not getattr(getattr(ln.variant, "product", None), "is_gift_card", False)
    ]
    groups = _snapshot_groups(order)
    return charged_parcels(
        preference=order.shipping_preference,
        groups_count=(len(groups) if groups else (1 if physical else 0)),
        physical_gross=sum((Decimal(ln.total_gross or 0) for ln in physical), Decimal("0.00")),
        free_over_gross=get_free_shipping_threshold(
            shipping_method=order.shipping_method, country_code=order.country_code,
            currency=(order.currency or "EUR"), shop_id=order.shop_id),
    )
