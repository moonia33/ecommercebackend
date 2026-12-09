"""Sumos ir datos pagal laiško kalbą (12,50 € LT/LV/PL, €12.50 EN)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.utils import timezone

CURRENCY_SYMBOLS = {"EUR": "€", "PLN": "zł", "USD": "$", "GBP": "£"}
NBSP = "\u00a0"
_EN_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def money(amount, currency: str = "EUR", lang: str = "lt") -> str:
    if amount is None or amount == "":
        return ""
    try:
        value = Decimal(str(amount)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return str(amount)
    code = (currency or "EUR").upper()
    symbol = CURRENCY_SYMBOLS.get(code, code)
    sign = "-" if value < 0 else ""
    whole, frac = f"{abs(value):.2f}".split(".")
    if lang == "en":
        grouped = f"{int(whole):,}"
        if len(symbol) == 1:
            return f"{sign}{symbol}{grouped}.{frac}"
        return f"{sign}{grouped}.{frac}{NBSP}{symbol}"
    grouped = f"{int(whole):,}".replace(",", NBSP)
    return f"{sign}{grouped},{frac}{NBSP}{symbol}"


def _as_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value.date()
    if isinstance(value, date):
        return value
    try:
        text = str(value)
        return (datetime.fromisoformat(text).date() if "T" in text or " " in text
                else date.fromisoformat(text[:10]))
    except ValueError:
        return None


def fdatetime(value, lang: str = "lt") -> str:
    """Data ir laikas (vietos laiku), kai reikšmė – datetime; kitaip tik data."""
    if isinstance(value, datetime):
        local = timezone.localtime(value) if timezone.is_aware(value) else value
        return f"{fdate(local, lang)} {local:%H:%M}"
    return fdate(value, lang)


def fdate(value, lang: str = "lt") -> str:
    d = _as_date(value)
    if d is None:
        return str(value or "")
    if lang == "lv":
        return f"{d.day:02d}.{d.month:02d}.{d.year}."
    if lang == "pl":
        return f"{d.day:02d}.{d.month:02d}.{d.year}"
    if lang == "en":
        return f"{d.day} {_EN_MONTHS[d.month - 1]} {d.year}"
    return d.isoformat()
