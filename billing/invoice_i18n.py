"""Sąskaitos PDF etiketės. LT sąskaita – tik LT; kitomis kalbomis – dvikalbė „LT / XX“
(LT pardavėjo dokumentas lieka suprantamas VMI ir pirkėjui)."""

LABELS: dict[str, dict[str, str]] = {
    "lt": {
        "invoice": "SĄSKAITA FAKTŪRA", "credit": "KREDITINĖ SĄSKAITA FAKTŪRA",
        "issued": "Išrašyta", "related": "Susijusi sąskaita", "order": "Užsakymas",
        "company_code": "Įmonės kodas", "vat_code": "PVM kodas", "phone": "Tel.",
        "buyer": "Pirkėjas", "name": "Pavadinimas", "sku": "Kodas", "qty": "Kiekis",
        "price": "Kaina", "vat_rate": "PVM %", "amount": "Suma", "net": "Suma be PVM",
        "vat": "PVM", "total": "Iš viso", "payment": "Mokėjimas",
    },
    "en": {
        "invoice": "INVOICE", "credit": "CREDIT NOTE",
        "issued": "Issued", "related": "Related invoice", "order": "Order",
        "company_code": "Company code", "vat_code": "VAT number", "phone": "Tel.",
        "buyer": "Buyer", "name": "Item", "sku": "Code", "qty": "Qty",
        "price": "Price", "vat_rate": "VAT %", "amount": "Amount", "net": "Net",
        "vat": "VAT", "total": "Total", "payment": "Payment",
    },
    "pl": {
        "invoice": "FAKTURA", "credit": "FAKTURA KORYGUJĄCA",
        "issued": "Wystawiono", "related": "Faktura powiązana", "order": "Zamówienie",
        "company_code": "Kod firmy", "vat_code": "NIP UE", "phone": "Tel.",
        "buyer": "Nabywca", "name": "Nazwa", "sku": "Kod", "qty": "Ilość",
        "price": "Cena", "vat_rate": "VAT %", "amount": "Kwota", "net": "Netto",
        "vat": "VAT", "total": "Razem", "payment": "Płatność",
    },
    "de": {
        "invoice": "RECHNUNG", "credit": "GUTSCHRIFT",
        "issued": "Ausgestellt", "related": "Bezugsrechnung", "order": "Bestellung",
        "company_code": "Firmennummer", "vat_code": "USt-IdNr.", "phone": "Tel.",
        "buyer": "Käufer", "name": "Bezeichnung", "sku": "Code", "qty": "Menge",
        "price": "Preis", "vat_rate": "USt. %", "amount": "Betrag", "net": "Netto",
        "vat": "USt.", "total": "Gesamt", "payment": "Zahlung",
    },
    "lv": {
        "invoice": "RĒĶINS", "credit": "KREDĪTRĒĶINS",
        "issued": "Izrakstīts", "related": "Saistītais rēķins", "order": "Pasūtījums",
        "company_code": "Reģ. nr.", "vat_code": "PVN nr.", "phone": "Tālr.",
        "buyer": "Pircējs", "name": "Nosaukums", "sku": "Kods", "qty": "Daudzums",
        "price": "Cena", "vat_rate": "PVN %", "amount": "Summa", "net": "Bez PVN",
        "vat": "PVN", "total": "Kopā", "payment": "Maksājums",
    },
    "et": {
        "invoice": "ARVE", "credit": "KREEDITARVE",
        "issued": "Väljastatud", "related": "Seotud arve", "order": "Tellimus",
        "company_code": "Registrikood", "vat_code": "KMKR nr", "phone": "Tel.",
        "buyer": "Ostja", "name": "Nimetus", "sku": "Kood", "qty": "Kogus",
        "price": "Hind", "vat_rate": "KM %", "amount": "Summa", "net": "Neto",
        "vat": "KM", "total": "Kokku", "payment": "Makse",
    },
}


def invoice_labels(language_code: str | None) -> dict[str, str]:
    lang = (language_code or "lt").split("-")[0].lower()
    lt = LABELS["lt"]
    other = LABELS.get(lang)
    if not other or lang == "lt":
        return dict(lt)
    return {k: v if v == other[k] else f"{v} / {other[k]}" for k, v in lt.items()}


GIFT_CARD_ACT_LABELS: dict[str, dict[str, str]] = {
    "lt": {
        "title": "DOVANŲ KORTELIŲ PRIĖMIMO–PERDAVIMO AKTAS",
        "issued": "Data", "order": "Užsakymas", "seller": "Perdavė",
        "buyer": "Priėmė", "company_code": "Įmonės kodas",
        "vat_code": "PVM kodas", "phone": "Tel.",
        "recipient": "Kortelės gavėjo el. paštas",
        "card": "Dovanų kortelė", "code": "Kodas", "value": "Nominali vertė",
        "expires": "Galioja iki", "total": "Iš viso",
        "statement": (
            "Pardavėjas perdavė, o pirkėjas priėmė toliau nurodytas "
            "elektronines dovanų korteles. Dovanų kortelė yra mokėjimo "
            "priemonė, todėl PVM sąskaita faktūra už ją neišrašoma; "
            "PVM sąskaita faktūra išrašoma už prekes, kurias perkant "
            "kortele atsiskaitoma."
        ),
        "delivery": "Kortelės perduotos elektroniniu paštu po apmokėjimo.",
    },
    "en": {
        "title": "GIFT CARD HANDOVER CERTIFICATE",
        "issued": "Date", "order": "Order", "seller": "Handed over by",
        "buyer": "Received by", "company_code": "Company code",
        "vat_code": "VAT number", "phone": "Tel.",
        "recipient": "Card recipient email",
        "card": "Gift card", "code": "Code", "value": "Face value",
        "expires": "Valid until", "total": "Total",
        "statement": (
            "The seller handed over and the buyer received the electronic "
            "gift cards listed below. A gift card is a means of payment, so "
            "no VAT invoice is issued for it; the VAT invoice is issued for "
            "the goods paid for with the card."
        ),
        "delivery": "Cards were delivered by email after payment.",
    },
    "pl": {
        "title": "PROTOKÓŁ PRZEKAZANIA KART PODARUNKOWYCH",
        "issued": "Data", "order": "Zamówienie", "seller": "Przekazał",
        "buyer": "Przyjął", "company_code": "Kod firmy",
        "vat_code": "NIP UE", "phone": "Tel.",
        "recipient": "E-mail odbiorcy karty",
        "card": "Karta podarunkowa", "code": "Kod", "value": "Wartość nominalna",
        "expires": "Ważna do", "total": "Razem",
        "statement": (
            "Sprzedawca przekazał, a kupujący przyjął wymienione poniżej "
            "elektroniczne karty podarunkowe. Karta podarunkowa jest środkiem "
            "płatniczym, dlatego faktura VAT nie jest dla niej wystawiana; "
            "faktura VAT jest wystawiana za towary opłacone kartą."
        ),
        "delivery": "Karty przekazano e-mailem po opłaceniu.",
    },
    "lv": {
        "title": "DĀVANU KARŠU PIEŅEMŠANAS–NODOŠANAS AKTS",
        "issued": "Datums", "order": "Pasūtījums", "seller": "Nodeva",
        "buyer": "Pieņēma", "company_code": "Reģ. nr.",
        "vat_code": "PVN nr.", "phone": "Tālr.",
        "recipient": "Kartes saņēmēja e-pasts",
        "card": "Dāvanu karte", "code": "Kods", "value": "Nominālvērtība",
        "expires": "Derīga līdz", "total": "Kopā",
        "statement": (
            "Pārdevējs nodeva un pircējs pieņēma tālāk norādītās elektroniskās "
            "dāvanu kartes. Dāvanu karte ir maksāšanas līdzeklis, tāpēc PVN "
            "rēķins par to netiek izrakstīts; PVN rēķins tiek izrakstīts par "
            "precēm, kas apmaksātas ar karti."
        ),
        "delivery": "Kartes nosūtītas pa e-pastu pēc apmaksas.",
    },
    "et": {
        "title": "KINKEKAARTIDE ÜLEANDMIS-VASTUVÕTMISAKT",
        "issued": "Kuupäev", "order": "Tellimus", "seller": "Üle andis",
        "buyer": "Vastu võttis", "company_code": "Registrikood",
        "vat_code": "KMKR nr", "phone": "Tel.",
        "recipient": "Kaardi saaja e-post",
        "card": "Kinkekaart", "code": "Kood", "value": "Nimiväärtus",
        "expires": "Kehtib kuni", "total": "Kokku",
        "statement": (
            "Müüja andis üle ja ostja võttis vastu allpool loetletud "
            "elektroonilised kinkekaardid. Kinkekaart on maksevahend, mistõttu "
            "selle eest käibemaksuarvet ei väljastata; arve väljastatakse "
            "kaardiga tasutud kaupade eest."
        ),
        "delivery": "Kaardid saadeti e-postiga pärast tasumist.",
    },
}


def gift_card_act_labels(language_code: str | None) -> dict[str, str]:
    """LT aktas – tik LT; kitomis kalbomis antraštės dvikalbės „LT / XX“,
    paaiškinimas – LT ir vertimas atskiroje eilutėje."""
    lang = (language_code or "lt").split("-")[0].lower()
    lt = GIFT_CARD_ACT_LABELS["lt"]
    other = GIFT_CARD_ACT_LABELS.get(lang)
    if not other or lang == "lt":
        return dict(lt)
    out = {}
    for k, v in lt.items():
        if k in ("statement", "delivery"):
            out[k] = v
            out[f"{k}_tr"] = other[k]
        else:
            out[k] = v if v == other[k] else f"{v} / {other[k]}"
    return out
