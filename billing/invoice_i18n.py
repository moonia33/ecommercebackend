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
