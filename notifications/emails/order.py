"""Užsakymo duomenys laiškams (be formatavimo – formatuoja blokai pagal kalbą)."""
from __future__ import annotations

from decimal import Decimal


def _line_name(line, lang: str) -> str:
    name = line.name or line.sku
    product = getattr(getattr(line, "variant", None), "product", None)
    if product is None or lang == "lt":
        return name
    try:
        from catalog.localization import localize_product

        localized = localize_product(product, language_code=lang).get("name") or ""
    except Exception:
        return name
    base = product.name or ""
    if localized and base and name.startswith(base):
        return localized + name[len(base):]
    return name


def _payment_method(order) -> str:
    pi = getattr(order, "payment_intent", None)
    try:
        return (getattr(pi, "provider", "") or "") if pi is not None else ""
    except Exception:
        return ""


def order_summary(order, lang: str) -> dict:
    lines = [
        {"name": _line_name(ln, lang), "qty": ln.qty, "total_gross": ln.total_gross}
        for ln in order.lines.select_related("variant__product").all()
    ]
    if order.pickup_point_name:
        address = [order.pickup_point_name]
    else:
        address = [x for x in (
            order.shipping_full_name,
            order.shipping_company,
            order.shipping_line1,
            " ".join(x for x in (order.shipping_postal_code, order.shipping_city) if x),
            order.shipping_country_code,
        ) if x]
    return {
        "currency": order.currency,
        "lines": lines,
        "items_gross": order.items_gross,
        "fees": [{"name": f.name, "gross": f.gross} for f in order.fees.all()],
        "discounts": [{"name": d.name or d.code, "gross": d.gross}
                      for d in order.discounts.all()],
        "shipping_gross": order.shipping_gross,
        "total_gross": order.total_gross,
        "address": address,
        "is_pickup": bool(order.pickup_point_name),
        "payment_method": _payment_method(order),
    }


def bank_transfer_details(order, amount: Decimal | None = None) -> dict:
    """Pavedimo rekvizitai: mokėjimo būdas (pagal šalį), kitaip – pardavėjo profilis."""
    country = (getattr(order, "country_code", "") or "").upper()
    details = {"beneficiary": "", "iban": "", "bic": "", "bank": "",
               "purpose": "", "instructions": "",
               "amount": order.total_gross if amount is None else amount,
               "currency": order.currency}
    try:
        from django.db.models import Q

        from payments.models import PaymentMethod

        pm = (PaymentMethod.objects.filter(is_active=True, code="bank_transfer")
              .filter(Q(country_code="") | Q(country_code=country))
              .order_by("-country_code").first())
    except Exception:
        pm = None
    if pm is not None:
        details.update(
            beneficiary=pm.bank_account_beneficiary.strip(),
            iban=pm.bank_account_iban.strip(),
            bic=pm.bank_account_bic.strip(),
            bank=pm.bank_account_bank_name.strip(),
            purpose=pm.bank_account_purpose_template.replace(
                "{order_id}", str(order.id)).strip(),
            instructions=(pm.instructions or "").strip(),
        )
    if not details["iban"]:
        try:
            from billing.models import ShopBillingProfile

            bp = ShopBillingProfile.objects.filter(shop_id=order.shop_id).first()
        except Exception:
            bp = None
        if bp is not None and bp.iban:
            details.update(beneficiary=details["beneficiary"] or bp.legal_name,
                           iban=bp.iban, bic=bp.swift, bank=bp.bank_name)
    return details
