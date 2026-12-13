from django.db import migrations

SIGN_OFF = {
    "lt": "Linkėjimai,\nBaltijos Žvyno komanda",
    "en": "Best regards,\nBaltijos Žvynas team",
    "pl": "Pozdrawiamy,\nZespół Baltijos Žvynas",
    "lv": "Ar cieņu,\nBaltijos Žvynas komanda",
    "et": "Lugupidamisega,\nBaltijos Žvynas meeskond",
}

TEMPLATES = {
    "lt": {
        "subject": "Dovanų kortelių priėmimo–perdavimo aktas {{ act_number }}",
        "body": (
            "Sveiki,\n\n"
            "Prie laiško pridedame užsakymo #{{ order_id }} dovanų kortelių "
            "priėmimo–perdavimo aktą {{ act_number }} ({{ issue_date }}): "
            "kortelių {{ cards_count }}, suma {{ total }} {{ currency }}.\n\n"
            "Dovanų kortelė yra mokėjimo priemonė, todėl sąskaita faktūra "
            "už ją neišrašoma.\n\n"
        ),
    },
    "en": {
        "subject": "Gift card handover certificate {{ act_number }}",
        "body": (
            "Hello,\n\n"
            "Attached is the gift card handover certificate {{ act_number }} "
            "({{ issue_date }}) for order #{{ order_id }}: "
            "{{ cards_count }} card(s), total {{ total }} {{ currency }}.\n\n"
            "A gift card is a means of payment, so no invoice is issued "
            "for it.\n\n"
        ),
    },
    "pl": {
        "subject": "Protokół przekazania kart podarunkowych {{ act_number }}",
        "body": (
            "Dzień dobry,\n\n"
            "W załączeniu protokół przekazania kart podarunkowych "
            "{{ act_number }} ({{ issue_date }}) do zamówienia "
            "#{{ order_id }}: kart {{ cards_count }}, kwota {{ total }} "
            "{{ currency }}.\n\n"
            "Karta podarunkowa jest środkiem płatniczym, dlatego faktura "
            "nie jest dla niej wystawiana.\n\n"
        ),
    },
    "lv": {
        "subject": "Dāvanu karšu pieņemšanas–nodošanas akts {{ act_number }}",
        "body": (
            "Labdien!\n\n"
            "Pielikumā pasūtījuma #{{ order_id }} dāvanu karšu "
            "pieņemšanas–nodošanas akts {{ act_number }} ({{ issue_date }}): "
            "kartes {{ cards_count }}, summa {{ total }} {{ currency }}.\n\n"
            "Dāvanu karte ir maksāšanas līdzeklis, tāpēc rēķins par to "
            "netiek izrakstīts.\n\n"
        ),
    },
    "et": {
        "subject": "Kinkekaartide üleandmis-vastuvõtmisakt {{ act_number }}",
        "body": (
            "Tere!\n\n"
            "Manuses on tellimuse #{{ order_id }} kinkekaartide "
            "üleandmis-vastuvõtmisakt {{ act_number }} ({{ issue_date }}): "
            "kaarte {{ cards_count }}, summa {{ total }} {{ currency }}.\n\n"
            "Kinkekaart on maksevahend, mistõttu selle eest arvet ei "
            "väljastata.\n\n"
        ),
    },
}


def seed(apps, schema_editor):
    EmailTemplate = apps.get_model("notifications", "EmailTemplate")
    for lang, tpl in TEMPLATES.items():
        EmailTemplate.objects.update_or_create(
            key="gift_card_act_issued",
            language_code=lang,
            defaults={
                "name": "Gift card handover act (with PDF attachment)",
                "subject": tpl["subject"],
                "body_text": tpl["body"] + SIGN_OFF[lang],
                "body_html": "",
                "is_active": True,
            },
        )


def unseed(apps, schema_editor):
    EmailTemplate = apps.get_model("notifications", "EmailTemplate")
    EmailTemplate.objects.filter(key="gift_card_act_issued").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0007_gift_card_act"),
        ("notifications", "0007_seed_en_pl_templates"),
    ]

    operations = [migrations.RunPython(seed, unseed)]
