from django.db import migrations

# EN/PL šablonai užsakymo laiškams. Esamų (admin'e redaguotų) neperrašome.
T = {
    "auth_otp_code": {
        "en": ("Your login code", "Your login code: {{ code }}\nValid for {{ ttl_minutes }} min.\n"),
        "pl": ("Kod logowania", "Twój kod logowania: {{ code }}\nWażny przez {{ ttl_minutes }} min.\n"),
    },
    "catalog_back_in_stock": {
        "en": ("{{ product_name }} is back in stock",
               "Back in stock: {{ product_name }}\nSKU: {{ product_sku }}\n{{ product_slug }}\n"),
        "pl": ("{{ product_name }} znów dostępny",
               "Produkt znów dostępny: {{ product_name }}\nSKU: {{ product_sku }}\n{{ product_slug }}\n"),
    },
    "order_paid": {
        "en": ("Order #{{ order_id }} confirmed",
               "Thank you! We have received payment for order #{{ order_id }}: {{ total_gross }} {{ currency }}.\n"
               "{% if is_digital %}Gift cards will be sent to {{ gift_recipient_email }}.\n"
               "{% else %}We will let you know when your order is shipped.\n{% endif %}"
               "Order details: {{ order_url }}\n"),
        "pl": ("Zamówienie nr {{ order_id }} potwierdzone",
               "Dziękujemy! Otrzymaliśmy płatność za zamówienie nr {{ order_id }}: {{ total_gross }} {{ currency }}.\n"
               "{% if is_digital %}Karty podarunkowe zostaną wysłane na {{ gift_recipient_email }}.\n"
               "{% else %}Powiadomimy Cię, gdy zamówienie zostanie wysłane.\n{% endif %}"
               "Szczegóły zamówienia: {{ order_url }}\n"),
    },
    "order_surcharge": {
        "en": ("Additional payment for order #{{ order_id }}",
               "An additional payment of {{ amount }} is due for order #{{ order_id }}.\n"
               "{% if reason %}Reason: {{ reason }}\n{% endif %}"
               "{% if payment_url %}Pay here: {{ payment_url }}\n{% endif %}"
               "{% if bank_instructions %}{{ bank_instructions }}\n{% endif %}"),
        "pl": ("Dopłata do zamówienia nr {{ order_id }}",
               "Do zamówienia nr {{ order_id }} wymagana jest dopłata {{ amount }}.\n"
               "{% if reason %}Powód: {{ reason }}\n{% endif %}"
               "{% if payment_url %}Zapłać tutaj: {{ payment_url }}\n{% endif %}"
               "{% if bank_instructions %}{{ bank_instructions }}\n{% endif %}"),
    },
    "return_instructions": {
        "en": ("Return {{ return_number }} approved",
               "Your return {{ return_number }} for order #{{ order_id }} has been approved.\n"
               "Items:\n{{ lines }}\n"
               "{% if tracking_number %}Return shipment number: {{ tracking_number }}\n{% endif %}"
               "Please pack the items in their original packaging and send them back.\n"),
        "pl": ("Zwrot {{ return_number }} zatwierdzony",
               "Twój zwrot {{ return_number }} do zamówienia nr {{ order_id }} został zatwierdzony.\n"
               "Produkty:\n{{ lines }}\n"
               "{% if tracking_number %}Numer przesyłki zwrotnej: {{ tracking_number }}\n{% endif %}"
               "Zapakuj produkty w oryginalne opakowanie i odeślij je.\n"),
    },
    "gift_card_issued": {
        "en": ("Your gift card",
               "Gift card code: {{ card_code }}\nValue: {{ amount }}\n"
               "{% if expires_at %}Valid until: {{ expires_at }}\n{% endif %}{{ shop_url }}\n"),
        "pl": ("Twoja karta podarunkowa",
               "Kod karty podarunkowej: {{ card_code }}\nWartość: {{ amount }}\n"
               "{% if expires_at %}Ważna do: {{ expires_at }}\n{% endif %}{{ shop_url }}\n"),
    },
    "invoice_issued": {
        "en": ("Invoice {{ invoice_number }}",
               "Please find attached invoice {{ invoice_number }} ({{ issue_date }}) for order #{{ order_id }}: "
               "{{ total_gross }} {{ currency }}.\n"),
        "pl": ("Faktura {{ invoice_number }}",
               "W załączniku faktura {{ invoice_number }} ({{ issue_date }}) do zamówienia nr {{ order_id }}: "
               "{{ total_gross }} {{ currency }}.\n"),
    },
}


def seed(apps, schema_editor):
    EmailTemplate = apps.get_model("notifications", "EmailTemplate")
    for key, langs in T.items():
        for lang, (subject, body) in langs.items():
            EmailTemplate.objects.get_or_create(
                key=key, language_code=lang,
                defaults={"name": f"{key} ({lang})", "subject": subject,
                          "body_text": body, "body_html": "", "is_active": True},
            )


class Migration(migrations.Migration):
    dependencies = [("notifications", "0006_newslettersubscriber")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
