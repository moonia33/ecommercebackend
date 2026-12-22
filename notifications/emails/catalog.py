"""Klientų laiškų katalogas: kiekvienas laiškas = blokų sąrašas + pavyzdiniai duomenys.

Tekstai – locale/<kalba>.json (sekcija pagal raktą), duomenų blokai – čia.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from . import blocks as b
from .formatting import fdate, fdatetime, money
from .i18n import Translator


class EmailBuild:
    """Ką mato laiško aprašas: kontekstas `c`, vertėjas `t`, formatavimas."""

    def __init__(self, context: dict, t: Translator, lang: str):
        self.c = context
        self.t = t
        self.lang = lang

    def money(self, amount, currency: str | None = None) -> str:
        return money(amount, currency or self.c.get("currency") or "EUR", self.lang)

    def date(self, value) -> str:
        return fdate(value, self.lang)

    def view_order(self, label: str = "view_order") -> dict | None:
        return b.button(self.t(label), self.c.get("order_url"))

    def order_summary(self) -> list[dict | None]:
        s = self.c.get("summary")
        if not s:
            return []
        cur = s.get("currency")
        totals = [(self.t("subtotal"), self.money(s.get("items_gross"), cur), False)]
        totals += [(f["name"], self.money(f["gross"], cur), False) for f in s.get("fees", [])]
        totals += [(d["name"] or self.t("discount"), self.money(-Decimal(str(d["gross"])), cur), False)
                   for d in s.get("discounts", []) if d.get("gross")]
        if s.get("shipping_gross") is not None:
            shipping = Decimal(str(s["shipping_gross"]))
            totals.append((self.t("shipping"),
                           self.money(shipping, cur) if shipping else self.t("free"), False))
        totals.append((self.t("total"), self.money(s.get("total_gross"), cur), True))
        lines = [{"name": ln["name"], "qty": ln["qty"],
                  "amount": self.money(ln.get("total_gross"), cur)} for ln in s.get("lines", [])]
        return [
            b.items(lines, totals),
            b.address(self.t("pickup_point" if s.get("is_pickup") else "delivery_address"),
                      s.get("address") or []),
        ]

    def bank_details(self, details: dict | None) -> dict | None:
        if not details:
            return None
        amount = self.money(details.get("amount"), details.get("currency"))
        purpose = details.get("purpose") or self.t("bank_purpose_default")
        if not details.get("iban"):
            return b.notice(self.t("bank_title"), [(self.t("bank_amount"), amount)],
                            details.get("instructions") or "")
        return b.notice(self.t("bank_title"), [
            (self.t("bank_beneficiary"), details.get("beneficiary")),
            (self.t("bank_iban"), details.get("iban")),
            (self.t("bank_bic"), details.get("bic")),
            (self.t("bank_name"), details.get("bank")),
            (self.t("bank_purpose"), purpose),
            (self.t("bank_amount"), amount),
        ], details.get("instructions") or "")


@dataclass(frozen=True)
class EmailSpec:
    key: str
    title: str
    build: Callable[[EmailBuild], list]
    sample: Callable[[], dict]


EMAILS: dict[str, EmailSpec] = {}


def email(key: str, *, title: str, sample: Callable[[], dict]):
    def register(fn):
        EMAILS[key] = EmailSpec(key=key, title=title, build=lambda e: b.compact(fn(e)),
                                sample=sample)
        return fn
    return register


# ------------------------------------------------------------ pavyzdžiai

def _sample_summary() -> dict:
    return {
        "currency": "EUR",
        "lines": [
            {"name": "Spiningas Shimano Catana EX 2,70 m", "qty": 1, "total_gross": Decimal("89.90")},
            {"name": "Valas Daiwa J-Braid 0,10 mm", "qty": 2, "total_gross": Decimal("31.80")},
        ],
        "items_gross": Decimal("121.70"),
        "fees": [],
        "discounts": [{"name": "", "gross": Decimal("10.00")}],
        "shipping_gross": Decimal("2.99"),
        "total_gross": Decimal("114.69"),
        "address": ["Unisend paštomatas, Savanorių pr. 1, Kaunas"],
        "is_pickup": True,
        "payment_method": "bank_transfer",
    }


def _sample_bank() -> dict:
    return {"beneficiary": "MB Žvejuba", "iban": "LT12 3456 7890 1234 5678", "bic": "EVIULT2VXXX",
            "bank": "Paysera", "purpose": "", "instructions": "",
            "amount": Decimal("114.69"), "currency": "EUR"}


def _order(**extra) -> Callable[[], dict]:
    return lambda: {"order_id": 10234, "currency": "EUR", "summary": _sample_summary(), **extra}


# ------------------------------------------------------------ paskyra

@email("auth_otp_code", title="Prisijungimo kodas",
       sample=lambda: {"code": "482913", "ttl_minutes": 10})
def auth_otp_code(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.code(e.c.get("code")),
        b.paragraph(e.t("ttl")),
        b.paragraph(e.t("ignore"), muted=True),
    ]


# ------------------------------------------------------------ užsakymas

@email("order_paid", title="Užsakymas apmokėtas",
       sample=_order(is_digital=False, gift_recipient_email=""))
def order_paid(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.paragraph(e.t("next_digital" if e.c.get("is_digital") else "next_physical")),
        *e.order_summary(),
        e.view_order(),
    ]


@email("order_shipped", title="Užsakymas išsiųstas",
       sample=_order(is_partial=False, tracking_number="LT123456789", carrier="Unisend",
                     pickup_point_name="Savanorių pr. 1, Kaunas",
                     shipment_items=[{"name": "Spiningas Shimano Catana EX 2,70 m", "qty": 1}]))
def order_shipped(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.details([
            (e.t("carrier"), e.c.get("carrier")),
            (e.t("tracking_number"), e.c.get("tracking_number")),
            (e.t("pickup_point"), e.c.get("pickup_point_name")),
        ]),
        b.items([{"name": x["name"], "qty": x["qty"]} for x in e.c.get("shipment_items") or []]),
        e.view_order("track_order"),
    ]


@email("order_arrived", title="Siunta pristatyta / laukia paštomate",
       sample=_order(at_pickup_point=True, tracking_number="LT123456789",
                     pickup_point_name="Savanorių pr. 1, Kaunas"))
def order_arrived(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.details([(e.t("tracking_number"), e.c.get("tracking_number"))]),
        e.view_order(),
    ]


@email("order_delayed", title="Užsakymas vėluoja", sample=_order(eta_date="2026-12-18"))
def order_delayed(e: EmailBuild):
    eta = e.date(e.c.get("eta_date")) if e.c.get("eta_date") else ""
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.paragraph(e.t("eta", eta=eta)) if eta else None,
        b.paragraph(e.t("next")),
        e.view_order("track_order"),
    ]


@email("order_surcharge", title="Papildomas mokėjimas",
       sample=_order(amount_gross=Decimal("12.50"), reason="Pasikeitė pristatymo būdas.",
                     payment_url="https://pay.example.com/s/abc", bank=None))
def order_surcharge(e: EmailBuild):
    amount = e.money(e.c.get("amount_gross"))
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro", amount=amount)),
        b.paragraph(e.t("reason")) if e.c.get("reason") else None,
        b.button(e.t("pay"), e.c.get("payment_url")),
        e.bank_details(e.c.get("bank")),
        e.view_order(),
    ]


# ------------------------------------------------------------ grąžinimai, sąskaitos

@email("return_instructions", title="Grąžinimas patvirtintas",
       sample=_order(return_number="GR-0042", tracking_number="",
                     return_lines=[{"name": "Valas Daiwa J-Braid 0,10 mm", "qty": 1}]))
def return_instructions(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.items(e.c.get("return_lines") or []),
        b.details([(e.t("return_tracking"), e.c.get("tracking_number"))]),
        b.paragraph(e.t("steps")),
    ]


@email("invoice_issued", title="Sąskaita faktūra",
       sample=_order(invoice_number="BZ0042", issue_date="2026-12-08",
                     total_gross=Decimal("114.69"), is_credit=False))
def invoice_issued(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.details([
            (e.t("number"), e.c.get("invoice_number")),
            (e.t("date"), e.date(e.c.get("issue_date"))),
            (e.t("total"), e.money(e.c.get("total_gross"))),
        ]),
        e.view_order(),
    ]


@email("gift_card_issued", title="Dovanų kortelė",
       sample=lambda: {"card_code": "BZGC-7K2M-Q9XA", "amount_gross": Decimal("50.00"),
                       "currency": "EUR", "expires_at": "2027-12-08", "is_gift": False,
                       "order_id": 10234})
def gift_card_issued(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro_gift" if e.c.get("is_gift") else "intro")),
        b.code(e.c.get("card_code")),
        b.details([
            (e.t("amount"), e.money(e.c.get("amount_gross"))),
            (e.t("expires"), e.date(e.c.get("expires_at")) if e.c.get("expires_at") else ""),
        ]),
        b.paragraph(e.t("how")),
        b.button(e.t("shop"), e.c.get("shop_url")),
    ]


# ------------------------------------------------------------ katalogas

@email("catalog_back_in_stock", title="Prekė vėl prekyboje",
       sample=lambda: {"product_name": "Spiningas Shimano Catana EX 2,70 m",
                       "product_url": "https://baltijoszvynas.lt/p/spiningas-shimano-catana-ex"})
def catalog_back_in_stock(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.paragraph(e.t("note"), muted=True),
        b.button(e.t("view_product"), e.c.get("product_url")),
    ]


# ------------------------------------------------------------ mokėjimas, atšaukimas, grąžinimai

@email("order_received", title="Užsakymas gautas (pavedimas / atsiskaitymas atsiimant)",
       sample=_order(is_cod=False, pay_hours=72, bank=_sample_bank()))
def order_received(e: EmailBuild):
    cod = e.c.get("is_cod")
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.paragraph(e.t("next_cod" if cod else "next_bank")),
        None if cod else e.bank_details(e.c.get("bank")),
        *e.order_summary(),
        e.view_order(),
    ]


@email("payment_reminder", title="Priminimas apmokėti",
       sample=_order(deadline="2026-12-11", bank=_sample_bank()))
def payment_reminder(e: EmailBuild):
    deadline = fdatetime(e.c.get("deadline"), e.lang) if e.c.get("deadline") else ""
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.paragraph(e.t("deadline", deadline=deadline)) if deadline else None,
        e.bank_details(e.c.get("bank")),
        b.paragraph(e.t("already_paid"), muted=True),
        e.view_order(),
    ]


@email("order_cancelled", title="Užsakymas atšauktas", sample=_order(reason="unpaid"))
def order_cancelled(e: EmailBuild):
    reason = e.c.get("reason") if e.c.get("reason") in ("unpaid", "refunded") else "other"
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t(f"intro_{reason}")),
        *e.order_summary(),
        b.paragraph(e.t("next")),
    ]


@email("refund_issued", title="Pinigai grąžinti", sample=_order(amount_gross=Decimal("31.80")))
def refund_issued(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro", amount=e.money(e.c.get("amount_gross")))),
        b.paragraph(e.t("timing")),
        e.view_order(),
    ]


def _return_sample() -> dict:
    return _order(return_number="GR-0042",
                  return_lines=[{"name": "Valas Daiwa J-Braid 0,10 mm", "qty": 1}])()


@email("return_received", title="Grąžinamos prekės gautos", sample=_return_sample)
def return_received(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.items(e.c.get("return_lines") or []),
        b.paragraph(e.t("next")),
    ]


@email("return_rejected", title="Grąžinimas nepatvirtintas", sample=_return_sample)
def return_rejected(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        b.items(e.c.get("return_lines") or []),
        b.paragraph(e.t("next")),
    ]


# ------------------------------------------------------------ nuoma

def _rental_sample(**extra) -> Callable[[], dict]:
    return _order(booking_id=57, item_name="Boatman Actor Pro MK4", unit_label="#1",
                  pickup="2027-05-14 10:00", **{"return": "2027-05-16 10:00"}, days=2,
                  address="Radvilėnų pl. 1E, Kaunas", price_gross=Decimal("70.00"),
                  paid_gross=Decimal("40.00"), balance_gross=Decimal("30.00"),
                  deposit_gross=Decimal("300.00"), customer_name="Jonas Jonaitis",
                  customer_phone="+37060000000", customer_email="jonas@example.com", **extra)


def _rental_details(e: EmailBuild) -> dict | None:
    c = e.c
    return b.details([
        (e.t("rental_item"), c.get("item_name")),
        (e.t("rental_pickup"), c.get("pickup")),
        (e.t("rental_return"), c.get("return")),
        (e.t("rental_days"), str(c.get("days") or "")),
        (e.t("rental_address"), c.get("address")),
    ])


def _rental_money(e: EmailBuild) -> dict | None:
    c = e.c
    balance = Decimal(str(c.get("balance_gross") or 0))
    return b.notice(e.t("rental_payment"), [
        (e.t("rental_paid"), e.money(c.get("paid_gross") or 0)),
        (e.t("rental_balance"), e.money(balance) if balance > 0 else ""),
        (e.t("rental_deposit"), e.money(c.get("deposit_gross")) if c.get("deposit_gross") else ""),
    ])


@email("rental_confirmed", title="Nuomos rezervacija patvirtinta", sample=_rental_sample())
def rental_confirmed(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        _rental_details(e),
        _rental_money(e),
        b.paragraph(e.t("bring")),
        b.paragraph(e.t("no_cancel"), muted=True),
        e.view_order(),
    ]


@email("rental_pickup_reminder", title="Nuoma: priminimas atsiimti", sample=_rental_sample())
def rental_pickup_reminder(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        _rental_details(e),
        _rental_money(e),
        b.paragraph(e.t("bring")),
    ]


@email("rental_return_reminder", title="Nuoma: priminimas grąžinti", sample=_rental_sample())
def rental_return_reminder(e: EmailBuild):
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        _rental_details(e),
        b.paragraph(e.t("late")),
    ]


@email("rental_staff_alert", title="Nuoma: pranešimas darbuotojams",
       sample=_rental_sample(alert="new"))
def rental_staff_alert(e: EmailBuild):
    c = e.c
    return [
        b.heading(e.t("title")),
        b.paragraph(e.t("intro")),
        _rental_details(e),
        b.details([
            (e.t("rental_unit"), c.get("unit_label")),
            (e.t("rental_customer"), c.get("customer_name")),
            (e.t("rental_phone"), c.get("customer_phone")),
            (e.t("rental_email"), c.get("customer_email")),
        ]),
        _rental_money(e),
    ]
