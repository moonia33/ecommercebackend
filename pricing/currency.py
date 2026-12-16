"""Multi-currency conversion (EUR base -> shop currency), psychological rounding, and ECB sync."""
from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable
from urllib.request import Request, urlopen

from django.core.cache import cache

from api.models import CurrencyRate
from pricing.services import compute_vat, quantize_money

logger = logging.getLogger(__name__)

ECB_DAILY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
CACHE_TTL = 300
CENT = Decimal("0.01")


def get_shop_currency(shop) -> str:
    if shop is None:
        return "EUR"
    return (getattr(shop, "currency", None) or "EUR").strip().upper()


def get_shop_currency_by_id(shop_id: int | None) -> str:
    if not shop_id:
        return "EUR"
    cache_key = f"shop-currency:{int(shop_id)}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    from api.models import Shop

    cur = (
        Shop.objects.filter(id=int(shop_id))
        .values_list("currency", flat=True)
        .first()
        or "EUR"
    ).strip().upper()
    cache.set(cache_key, cur, timeout=CACHE_TTL)
    return cur


def get_currency_rate(currency: str) -> CurrencyRate | None:
    code = (currency or "EUR").strip().upper()
    if code == "EUR":
        return None
    cache_key = f"currency-rate:{code}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached if cached != "__MISSING__" else None
    obj = CurrencyRate.objects.filter(currency=code, is_active=True).first()
    cache.set(cache_key, obj if obj is not None else "__MISSING__", timeout=CACHE_TTL)
    return obj


def _round_target_gross(raw_gross: Decimal, mode: str) -> Decimal:
    q = quantize_money(raw_gross)
    if q <= 0:
        return Decimal("0.00")
    if mode == CurrencyRate.RoundingMode.INTEGER:
        return q.quantize(Decimal("1"), rounding=ROUND_HALF_UP).quantize(CENT)
    if mode == CurrencyRate.RoundingMode.PSYCH_99:
        whole = int(q)
        return Decimal(whole) + Decimal("0.99")
    if mode == CurrencyRate.RoundingMode.PSYCH_90:
        whole = int(q)
        cand = Decimal(whole) + Decimal("0.90")
        return cand if cand >= q else Decimal(whole + 1) + Decimal("0.90")
    return q


def _net_for_target_gross(target_gross: Decimal, vat_rate: Decimal) -> Decimal:
    """Find 2-decimal unit_net whose compute_vat(..., vat_rate).unit_gross matches target_gross."""
    if target_gross <= 0:
        return Decimal("0.00")
    factor = Decimal("1") + Decimal(vat_rate)
    base_net = quantize_money(target_gross / factor)
    if vat_rate == 0:
        return base_net
    best_net = base_net
    best_diff = abs(compute_vat(unit_net=base_net, vat_rate=vat_rate, qty=1).unit_gross - target_gross)
    for delta in (CENT, -CENT):
        cand = base_net + delta
        if cand < 0:
            continue
        gross = compute_vat(unit_net=cand, vat_rate=vat_rate, qty=1).unit_gross
        diff = abs(gross - target_gross)
        if diff < best_diff or (diff == best_diff and gross >= target_gross):
            best_net = cand
            best_diff = diff
    return best_net


def convert_eur_net_to_currency(
    *,
    unit_net_eur: Decimal,
    currency: str,
    vat_rate: Decimal = Decimal("0"),
    apply_rounding: bool = True,
) -> Decimal:
    """Convert an EUR net unit amount to `currency` net unit amount."""
    code = (currency or "EUR").strip().upper()
    amount = Decimal(unit_net_eur)
    if code == "EUR":
        return quantize_money(amount)
    if amount == 0:
        return Decimal("0.00")

    rate_obj = get_currency_rate(code)
    rate = rate_obj.effective_rate() if rate_obj else None
    if rate is None or rate <= 0:
        raise LookupError(f"Currency rate not configured for {code}")

    raw_net = amount * rate
    if not apply_rounding or rate_obj.rounding_mode == CurrencyRate.RoundingMode.EXACT or raw_net < 0:
        return quantize_money(raw_net)

    raw_gross = raw_net * (Decimal("1") + Decimal(vat_rate))
    target_gross = _round_target_gross(raw_gross, rate_obj.rounding_mode)
    return _net_for_target_gross(target_gross, Decimal(vat_rate))


def get_variant_shop_override(*, variant_id: int, shop_id: int | None) -> Decimal | None:
    if not shop_id:
        return None
    from catalog.models import VariantShopPrice

    row = (
        VariantShopPrice.objects.filter(shop_id=shop_id, variant_id=variant_id, is_active=True)
        .only("net_amount")
        .first()
    )
    return Decimal(row.net_amount) if row is not None else None


def get_variant_shop_overrides(*, variant_ids: Iterable[int], shop_id: int | None) -> dict[int, Decimal]:
    if not shop_id:
        return {}
    ids = [int(v) for v in variant_ids if v is not None]
    if not ids:
        return {}
    from catalog.models import VariantShopPrice

    return {
        int(vid): Decimal(net)
        for vid, net in VariantShopPrice.objects.filter(
            shop_id=shop_id, variant_id__in=ids, is_active=True
        ).values_list("variant_id", "net_amount")
    }


def fetch_ecb_rates(*, timeout: int = 15) -> tuple[date | None, dict[str, Decimal]]:
    req = Request(ECB_DAILY_URL, headers={"User-Agent": "ecommercebackend-ecb-sync/1.0"})
    with urlopen(req, timeout=timeout) as resp:
        xml_bytes = resp.read()
    root = ET.fromstring(xml_bytes)
    rate_date: date | None = None
    rates: dict[str, Decimal] = {}
    for el in root.iter():
        if el.tag.endswith("Cube"):
            t = el.attrib.get("time")
            if t and rate_date is None:
                try:
                    rate_date = date.fromisoformat(t)
                except ValueError:
                    pass
            cur = el.attrib.get("currency")
            val = el.attrib.get("rate")
            if cur and val:
                rates[cur.strip().upper()] = Decimal(val.strip())
    return rate_date, rates


def sync_ecb_rates(*, timeout: int = 15) -> dict:
    """Update ecb_rate and ecb_rate_date on all configured CurrencyRate rows."""
    rate_date, rates = fetch_ecb_rates(timeout=timeout)
    updated: dict[str, str] = {}
    for obj in CurrencyRate.objects.all():
        code = (obj.currency or "").strip().upper()
        if code in rates:
            obj.ecb_rate = rates[code]
            obj.ecb_rate_date = rate_date
            obj.save(update_fields=["ecb_rate", "ecb_rate_date", "updated_at"])
            updated[code] = str(rates[code])
    logger.info("Synced ECB rates (%s): %s", rate_date, updated)
    return {"date": str(rate_date) if rate_date else None, "updated": updated}
