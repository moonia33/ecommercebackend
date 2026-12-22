from django.db import migrations


def forwards(apps, schema_editor):
    """Promo juosta iš meniu „promo“ → PromoMessage; senas meniu išjungiamas."""
    Menu = apps.get_model("cms", "Menu")
    PromoMessage = apps.get_model("cms", "PromoMessage")
    PromoMessageTranslation = apps.get_model("cms", "PromoMessageTranslation")
    for menu in Menu.objects.filter(code="promo"):
        roots = menu.items.filter(parent__isnull=True).order_by("tree_id", "lft")
        for position, item in enumerate(roots):
            texts = [
                (t.language_code.lower(), " ".join(t.title.split())[:255])
                for t in item.translations.all() if t.title.strip()
            ]
            if not texts:
                continue
            msg = PromoMessage.objects.create(
                shop_id=menu.shop_id,
                link_url=item.link_url if item.kind == "link" else "",
                open_new_tab=item.open_new_tab,
                sort_order=position,
                is_active=menu.is_active and item.is_active,
            )
            for code, text in texts:
                PromoMessageTranslation.objects.create(message=msg, language_code=code, text=text)
        menu.is_active = False
        menu.save(update_fields=["is_active"])


def backwards(apps, schema_editor):
    apps.get_model("cms", "Menu").objects.filter(code="promo").update(is_active=True)
    apps.get_model("cms", "PromoMessage").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("cms", "0016_promo_message")]

    operations = [migrations.RunPython(forwards, backwards)]
