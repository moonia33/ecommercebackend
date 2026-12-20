from __future__ import annotations

# Localized labels for order/payment/fulfillment status codes.
# Single source of truth — keep in sync with model TextChoices.

STATUS_LABELS: dict[str, dict[str, dict[str, str]]] = {
    "order_status": {
        "pending": {
            "lt": "Laukiama apmokėjimo",
            "en": "Awaiting payment",
            "pl": "Oczekuje na płatność",
            "lv": "Gaida apmaksu",
        },
        "processing": {
            "lt": "Vykdomas",
            "en": "Processing",
            "pl": "W realizacji",
            "lv": "Apstrādē",
        },
        "completed": {
            "lt": "Įvykdytas",
            "en": "Completed",
            "pl": "Zrealizowane",
            "lv": "Izpildīts",
        },
        "cancelled": {
            "lt": "Atšaukta",
            "en": "Cancelled",
            "pl": "Anulowane",
            "lv": "Atcelts",
        },
    },
    "delivery_status": {
        "pending": {
            "lt": "Ruošiama",
            "en": "Pending",
            "pl": "W przygotowaniu",
            "lv": "Tiek sagatavots",
        },
        "awaiting_stock": {
            "lt": "Laukiama prekės iš nuotolinio sandėlio",
            "en": "Waiting for stock from remote warehouse",
            "pl": "Oczekiwanie na towar ze zdalnego magazynu",
            "lv": "Gaida preci no attālās noliktavas",
        },
        "packing": {
            "lt": "Perduota pakavimui",
            "en": "Handed to packing",
            "pl": "Przekazano do pakowania",
            "lv": "Nodots iepakošanai",
        },
        "packed": {
            "lt": "Supakuota, laukiama paėmimo",
            "en": "Packed, awaiting carrier pickup",
            "pl": "Spakowano, oczekuje na odbiór kuriera",
            "lv": "Iepakots, gaida kurjera paņemšanu",
        },
        "picked_up": {
            "lt": "Siunta paimta",
            "en": "Parcel picked up",
            "pl": "Przesyłka odebrana",
            "lv": "Sūtījums paņemts",
        },
        "in_transit": {
            "lt": "Siunta kelyje",
            "en": "Parcel in transit",
            "pl": "Przesyłka w drodze",
            "lv": "Sūtījums ceļā",
        },
        "at_pickup_point": {
            "lt": "Pristatyta į paštomatą",
            "en": "Delivered to pickup point",
            "pl": "Dostarczono do paczkomatu",
            "lv": "Piegādāts pakomātā",
        },
        "delivered": {
            "lt": "Pristatyta",
            "en": "Delivered",
            "pl": "Dostarczono",
            "lv": "Piegādāts",
        },
        "delivered_pickup": {
            "lt": "Atsiimta iš paštomato",
            "en": "Picked up from locker",
            "pl": "Odebrano z paczkomatu",
            "lv": "Izņemts no pakomāta",
        },
        "returning": {
            "lt": "Grąžinama siuntėjui",
            "en": "Returning to sender",
            "pl": "Zwrot do nadawcy",
            "lv": "Atgriežas sūtītājam",
        },
        "returned": {
            "lt": "Siunta grąžinta siuntėjui",
            "en": "Returned to sender",
            "pl": "Przesyłka zwrócona do nadawcy",
            "lv": "Sūtījums atgriezts sūtītājam",
        },
        "cancelled": {
            "lt": "Atšaukta",
            "en": "Cancelled",
            "pl": "Anulowano",
            "lv": "Atcelts",
        },
        "error": {
            "lt": "Klaida",
            "en": "Error",
            "pl": "Błąd",
            "lv": "Kļūda",
        },
    },
    "fulfillment_mode": {
        "stock": {
            "lt": "Iš sandėlio",
            "en": "From stock",
            "pl": "Z magazynu",
            "lv": "No noliktavas",
        },
        "dropship": {
            "lt": "Tiesiogiai iš tiekėjo",
            "en": "Dropship",
            "pl": "Bezpośrednio od dostawcy",
            "lv": "Tieši no piegādātāja",
        },
        "remote": {
            "lt": "Iš nuotolinio sandėlio",
            "en": "From remote warehouse",
            "pl": "Ze zdalnego magazynu",
            "lv": "No attālās noliktavas",
        },
        "mixed": {
            "lt": "Mišrus",
            "en": "Mixed",
            "pl": "Mieszany",
            "lv": "Jaukts",
        },
    },
    "supplier_reservation_status": {
        "not_needed": {
            "lt": "Nereikalinga",
            "en": "Not needed",
            "pl": "Niepotrzebna",
        },
        "pending": {
            "lt": "Rezervuojama",
            "en": "Pending",
            "pl": "Oczekuje",
        },
        "reserved": {
            "lt": "Rezervuota",
            "en": "Reserved",
            "pl": "Zarezerwowano",
        },
        "failed": {
            "lt": "Rezervacija nepavyko",
            "en": "Failed",
            "pl": "Nie powiodło się",
        },
        "cancelled": {
            "lt": "Atšaukta",
            "en": "Cancelled",
            "pl": "Anulowano",
        },
    },
    "fulfillment_status": {
        "to_order": {
            "lt": "Reikia užsakyti",
            "en": "To order from supplier",
            "pl": "Do zamówienia u dostawcy",
        },
        "awaiting_supplier": {
            "lt": "Laukiama iš tiekėjo",
            "en": "Awaiting supplier",
            "pl": "Oczekuje na dostawcę",
        },
        "ready": {
            "lt": "Visos prekės paruoštos",
            "en": "All goods available",
            "pl": "Wszystkie towary dostępne",
        },
        "problem": {
            "lt": "Problema",
            "en": "Problem",
            "pl": "Problem",
        },
    },
    "fulfillment_part_status": {
        "to_order": {
            "lt": "Reikia užsakyti",
            "en": "To order",
            "pl": "Do zamówienia",
        },
        "ordered": {
            "lt": "Užsakyta, laukiama",
            "en": "Ordered, awaiting",
            "pl": "Zamówiono, oczekuje",
        },
        "partially_received": {
            "lt": "Gauta dalis",
            "en": "Partially received",
            "pl": "Częściowo przyjęto",
        },
        "in_warehouse": {
            "lt": "Mūsų sandėlyje",
            "en": "In our warehouse",
            "pl": "W naszym magazynie",
        },
        "shipped": {
            "lt": "Išsiuntė tiekėjas",
            "en": "Shipped by supplier",
            "pl": "Wysłane przez dostawcę",
        },
        "problem": {
            "lt": "Problema",
            "en": "Problem",
            "pl": "Problem",
        },
        "cancelled": {
            "lt": "Atšaukta",
            "en": "Cancelled",
            "pl": "Anulowano",
        },
    },
    "purchase_order_status": {
        "draft": {"lt": "Juodraštis", "en": "Draft", "pl": "Szkic"},
        "ordered": {"lt": "Užsakyta, laukiama", "en": "Ordered", "pl": "Zamówiono"},
        "partially_received": {"lt": "Gauta dalis", "en": "Partially received",
                               "pl": "Częściowo przyjęto"},
        "received": {"lt": "Gauta", "en": "Received", "pl": "Przyjęto"},
        "cancelled": {"lt": "Atšaukta", "en": "Cancelled", "pl": "Anulowano"},
    },
    "fulfillment_route": {
        "own_stock": {
            "lt": "Iš mūsų sandėlio",
            "en": "From our warehouse",
            "pl": "Z naszego magazynu",
        },
        "via_local": {
            "lt": "Per mūsų sandėlį (tiekėjas atveža)",
            "en": "Via our warehouse",
            "pl": "Przez nasz magazyn",
        },
        "supplier_our_label": {
            "lt": "Tiekėjas siunčia su mūsų etikete",
            "en": "Supplier ships with our label",
            "pl": "Dostawca wysyła z naszą etykietą",
        },
        "supplier_own_carrier": {
            "lt": "Tiekėjas siunčia savo kurjeriu",
            "en": "Supplier ships with own carrier",
            "pl": "Dostawca wysyła własnym kurierem",
        },
    },
    "payment_status": {
        "unpaid": {
            "lt": "Neapmokėta",
            "en": "Unpaid",
            "pl": "Nieopłacone",
            "lv": "Neapmaksāts",
        },
        "cod": {
            "lt": "Mokės atsiimdamas",
            "en": "Pay on delivery",
            "pl": "Płatność przy odbiorze",
            "lv": "Apmaksa saņemot",
        },
        "paid": {
            "lt": "Apmokėta",
            "en": "Paid",
            "pl": "Opłacone",
            "lv": "Apmaksāts",
        },
        "partially_refunded": {
            "lt": "Dalinai grąžinta",
            "en": "Partially refunded",
            "pl": "Częściowo zwrócone",
            "lv": "Daļēji atmaksāts",
        },
        "refunded": {
            "lt": "Grąžinta",
            "en": "Refunded",
            "pl": "Zwrócone",
            "lv": "Atmaksāts",
        },
    },
    "payment_intent_status": {
        "pending": {
            "lt": "Laukiama",
            "en": "Pending",
            "pl": "Oczekuje",
            "lv": "Gaida",
        },
        "redirected": {
            "lt": "Nukreipta į banką",
            "en": "Redirected",
            "pl": "Przekierowano",
            "lv": "Novirzīts uz banku",
        },
        "succeeded": {
            "lt": "Apmokėta",
            "en": "Succeeded",
            "pl": "Opłacono",
            "lv": "Apmaksāts",
        },
        "failed": {
            "lt": "Nepavyko",
            "en": "Failed",
            "pl": "Nie powiodło się",
            "lv": "Neizdevās",
        },
        "cancelled": {
            "lt": "Atšaukta",
            "en": "Cancelled",
            "pl": "Anulowano",
            "lv": "Atcelts",
        },
    },
    "return_status": {
        "pending": {
            "lt": "Laukiama patvirtinimo",
            "en": "Pending approval",
            "pl": "Oczekuje na akceptację",
            "lv": "Gaida apstiprinājumu",
        },
        "approved": {
            "lt": "Patvirtinta, laukiama prekių",
            "en": "Approved, awaiting goods",
            "pl": "Zatwierdzone, oczekiwanie na towar",
            "lv": "Apstiprināts, gaida preces",
        },
        "rejected": {
            "lt": "Atmesta",
            "en": "Rejected",
            "pl": "Odrzucone",
            "lv": "Noraidīts",
        },
        "received": {
            "lt": "Prekės gautos",
            "en": "Goods received",
            "pl": "Towar odebrany",
            "lv": "Preces saņemtas",
        },
        "completed": {
            "lt": "Užbaigta (kreditas išrašytas)",
            "en": "Completed (credit issued)",
            "pl": "Zakończone (wystawiono kredyt)",
            "lv": "Pabeigts (kredītrēķins izrakstīts)",
        },
        "cancelled": {
            "lt": "Atšaukta",
            "en": "Cancelled",
            "pl": "Anulowane",
            "lv": "Atcelts",
        },
    },
    # Kliento matomas užsakymo etapas (customer_tracking.customer_stage).
    "customer_stage": {
        "accepted": {"lt": "Priimtas", "en": "Received", "pl": "Przyjęte",
                     "lv": "Pieņemts", "et": "Vastu võetud"},
        "paid": {"lt": "Apmokėtas", "en": "Paid", "pl": "Opłacone",
                 "lv": "Apmaksāts", "et": "Makstud"},
        "preparing": {"lt": "Ruošiamas", "en": "Being prepared", "pl": "W przygotowaniu",
                      "lv": "Tiek sagatavots", "et": "Valmistamisel"},
        "ordered_from_partner": {"lt": "Užsakytas iš partnerio", "en": "Ordered from partner",
                                 "pl": "Zamówione u partnera", "lv": "Pasūtīts no partnera",
                                 "et": "Partnerilt tellitud"},
        "in_warehouse": {"lt": "Gautas mūsų sandėlyje", "en": "Arrived at our warehouse",
                         "pl": "Dotarło do naszego magazynu", "lv": "Saņemts mūsu noliktavā",
                         "et": "Saabus meie lattu"},
        "partially_shipped": {"lt": "Išsiųsta dalis", "en": "Partially shipped",
                              "pl": "Wysłano częściowo", "lv": "Daļēji nosūtīts",
                              "et": "Osaliselt saadetud"},
        "shipped": {"lt": "Išsiųstas", "en": "Shipped", "pl": "Wysłane",
                    "lv": "Nosūtīts", "et": "Saadetud"},
        "at_pickup_point": {"lt": "Laukia paštomate", "en": "Waiting at pickup point",
                            "pl": "Czeka w punkcie odbioru", "lv": "Gaida pakomātā",
                            "et": "Ootab pakiautomaadis"},
        "delivered": {"lt": "Pristatytas", "en": "Delivered", "pl": "Dostarczone",
                      "lv": "Piegādāts", "et": "Kohale toimetatud"},
        "cancelled": {"lt": "Atšauktas", "en": "Cancelled", "pl": "Anulowane",
                      "lv": "Atcelts", "et": "Tühistatud"},
    },
    "shipment_source": {
        "own": {"lt": "Iš mūsų sandėlio", "en": "From our warehouse", "pl": "Z naszego magazynu",
                "lv": "No mūsu noliktavas", "et": "Meie laost"},
        "partner": {"lt": "Iš partnerio sandėlio", "en": "From partner warehouse",
                    "pl": "Z magazynu partnera", "lv": "No partnera noliktavas",
                    "et": "Partneri laost"},
    },
    "payment_provider": {
        "bank_transfer": {
            "lt": "Bankinis pavedimas",
            "en": "Bank transfer",
            "pl": "Przelew bankowy",
            "lv": "Bankas pārskaitījums",
        },
        "montonio": {
            "lt": "Montonio",
            "en": "Montonio",
            "pl": "Montonio",
            "lv": "Montonio",
        },
        "cod": {
            "lt": "Mokėjimas atsiimant",
            "en": "Pay on delivery / pickup",
            "pl": "Płatność przy odbiorze",
            "lv": "Apmaksa saņemot",
        },
        "inbank": {
            "lt": "Inbank — mokėjimas dalimis",
            "en": "Inbank hire purchase",
            "pl": "Inbank — ratalnie",
            "lv": "Inbank — nomaksa",
        },
    },
}


def get_status_label(domain: str, code: str, language_code: str = "") -> str:
    labels = STATUS_LABELS.get(domain, {}).get(code)
    if not labels:
        return code or ""
    lang = (language_code or "").split("-")[0].strip().lower()
    return labels.get(lang) or labels.get("en") or code


# Label-only keys that are not real status codes (display variants),
# excluded from the statuses endpoint so FE sees only real enum values.
_DISPLAY_ONLY_CODES = {
    "delivery_status": {"delivered_pickup"},
}


def get_status_options(domain: str, language_code: str = "") -> list[dict[str, str]]:
    skip = _DISPLAY_ONLY_CODES.get(domain, set())
    return [
        {"code": code, "label": get_status_label(domain, code, language_code)}
        for code in STATUS_LABELS.get(domain, {})
        if code not in skip
    ]
