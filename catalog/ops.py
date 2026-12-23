"""Ops API (ecommerceadmin): kategorijos ir veiklos (sritys → veiklos)."""

from __future__ import annotations

from django.db import transaction
from django.db.models import Count
from django.utils.text import slugify
from ninja import Schema
from ninja.errors import HttpError
from ninja.files import UploadedFile

from api.i18n import get_default_language_code
from checkout.ops.shared import _auth, router
from cms.ops import _doc, _guard, _lang, _slug, _validate_image

CATEGORY_IMAGES = {"hero": "hero_image", "card": "card_image", "menu_icon": "menu_icon"}


def _url(raw: str) -> str:
    value = (raw or "").strip()
    if value and not value.startswith(("http://", "https://")):
        raise HttpError(400, "Paveikslo URL turi prasidėti http(s)://")
    return value


def _set_text(obj, payload, sent: set[str], fields: tuple[str, ...]) -> None:
    for name in fields:
        if name in sent:
            limit = obj._meta.get_field(name).max_length
            value = (getattr(payload, name) or "").strip()
            setattr(obj, name, value[:limit] if limit else value)


def _tr_text(item, cur, field: str) -> str:
    """Neperduotas vertimo laukas paliekamas toks, koks išsaugotas."""
    if field in item.model_fields_set:
        return (getattr(item, field) or "").strip()
    return (getattr(cur, field, "") or "") if cur is not None else ""


def _file(f) -> str:
    return f.url if f else ""


# --- Kategorijos -------------------------------------------------------------

CATEGORY_TEXT = ("description", "seo_title", "seo_description", "seo_keywords",
                 "hero_image_alt", "card_image_alt", "menu_icon_alt")
CATEGORY_URLS = ("hero_image_url", "card_image_url", "menu_icon_url")


class OpsCategoryTranslation(Schema):
    language_code: str
    name: str = ""
    slug: str = ""
    description: str = ""
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""


class OpsCategoryIn(Schema):
    name: str
    slug: str = ""
    parent_id: int | None = None
    description: str = ""
    is_active: bool = True
    list_template: str = "grid"
    locker_excluded: bool = False
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    hero_image_url: str = ""
    hero_image_alt: str = ""
    card_image_url: str = ""
    card_image_alt: str = ""
    menu_icon_url: str = ""
    menu_icon_alt: str = ""
    remove_images: list[str] = []
    translations: list[OpsCategoryTranslation] = []


class OpsCategoryRow(Schema):
    id: int
    parent_id: int | None
    level: int
    name: str
    slug: str
    is_active: bool
    product_count: int
    thumbnail: str
    languages: list[str]


class OpsCategoryOut(Schema):
    id: int
    parent_id: int | None
    level: int
    name: str
    slug: str
    description: str
    is_active: bool
    list_template: str
    locker_excluded: bool = False
    seo_title: str
    seo_description: str
    seo_keywords: str
    hero_image: str
    hero_image_url: str
    hero_image_alt: str
    card_image: str
    card_image_url: str
    card_image_alt: str
    menu_icon: str
    menu_icon_url: str
    menu_icon_alt: str
    product_count: int
    translations: list[OpsCategoryTranslation]


def _category_out(c) -> dict:
    out = {f: getattr(c, f) or "" for f in (
        "name", "slug", "description", "list_template", "seo_title", "seo_description", "seo_keywords",
        *CATEGORY_URLS, "hero_image_alt", "card_image_alt", "menu_icon_alt")}
    out.update({
        "id": c.id, "parent_id": c.parent_id, "level": c.level, "is_active": c.is_active,
        "locker_excluded": bool(c.locker_excluded),
        "hero_image": _file(c.hero_image), "card_image": _file(c.card_image), "menu_icon": _file(c.menu_icon),
        "product_count": getattr(c, "product_count", 0) or 0,
        "translations": [
            {f: getattr(t, f) or "" for f in OpsCategoryTranslation.model_fields}
            for t in c.translations.all()
        ],
    })
    return out


def _get_category(category_id: int):
    from catalog.models import Category

    c = (Category.objects.prefetch_related("translations")
         .annotate(product_count=Count("products")).filter(id=category_id).first())
    if c is None:
        raise HttpError(404, "Kategorija nerasta")
    return c


def _save_category(c, payload: OpsCategoryIn):
    from catalog.models import Category, CategoryTranslation

    sent = payload.model_fields_set if c is not None else set(OpsCategoryIn.model_fields)
    name = payload.name.strip()
    if not name:
        raise HttpError(400, "Pavadinimas privalomas")
    slug = _slug(payload.slug, name) if (c is None or "slug" in sent) else c.slug
    clash = Category.objects.filter(slug=slug)
    if c is not None:
        clash = clash.exclude(id=c.id)
    if clash.exists():
        raise HttpError(400, f"Kategorija su adresu „{slug}“ jau yra")
    if c is None or slug != c.slug:
        taken = CategoryTranslation.objects.filter(slug=slug)
        if c is not None:
            taken = taken.exclude(category_id=c.id)
        if taken.exists():
            raise HttpError(400, f"Adresas „{slug}“ jau naudojamas kitos kategorijos vertime")
    if "list_template" in sent and payload.list_template not in Category.ListTemplate.values:
        raise HttpError(400, "Netinkamas sąrašo šablonas")
    parent = None
    if "parent_id" in sent and payload.parent_id:
        parent = Category.objects.filter(id=payload.parent_id).first()
        if parent is None:
            raise HttpError(400, "Tėvinė kategorija nerasta")
        if c is not None and (parent.id == c.id or parent.is_descendant_of(c)):
            raise HttpError(400, "Kategorija negali būti savo poskyrio dalis")
    urls = {f: _url(getattr(payload, f)) for f in CATEGORY_URLS if f in sent}
    lang_default = get_default_language_code()

    with transaction.atomic():
        old_parent_id = c.parent_id if c is not None else None
        if c is not None:
            # Lygiagretus paveikslo įkėlimas ar rendition'ų generavimas neturi būti perrašytas.
            keep = [*CATEGORY_IMAGES.values(), "image_renditions"]
            fresh = Category.objects.select_for_update().filter(id=c.id).values(*keep).first() or {}
            for f, v in fresh.items():
                setattr(c, f, v)
        c = c or Category()
        c.name = name[:200]
        c.slug = slug
        if "parent_id" in sent:
            c.parent = parent
        if "is_active" in sent:
            c.is_active = payload.is_active
        if "list_template" in sent:
            c.list_template = payload.list_template
        if "locker_excluded" in sent:
            c.locker_excluded = bool(payload.locker_excluded)
        _set_text(c, payload, sent, CATEGORY_TEXT)
        for f, v in urls.items():
            setattr(c, f, v)
        for kind in payload.remove_images:
            if kind in CATEGORY_IMAGES:
                setattr(c, CATEGORY_IMAGES[kind], None)
        c.save()
        if old_parent_id != c.parent_id and c.pk:
            # Paieškos dokumentai turi kategorijos protėvių ID.
            from catalog.badges import reindex_products
            from catalog.models import Product

            subtree = c.get_descendants(include_self=True)
            reindex_products(Product.objects.filter(category__in=subtree).values_list("id", flat=True))
        existing = {t.language_code: t for t in CategoryTranslation.objects.filter(category=c)}
        for item in (payload.translations if "translations" in sent else []):
            lang = _lang(item.language_code)
            if lang == lang_default:
                continue
            cur, given = existing.get(lang), item.model_fields_set
            texts = {f: _tr_text(item, cur, f) for f in
                     ("name", "description", "seo_title", "seo_description", "seo_keywords")}
            if not any(texts.values()):
                CategoryTranslation.objects.filter(category=c, language_code=lang).delete()
                existing.pop(lang, None)
                continue
            if "slug" in given or cur is None or not cur.slug:
                t_slug = _slug(item.slug if "slug" in given else "", texts["name"] or name)
            else:
                t_slug = cur.slug
            if cur is None or t_slug != cur.slug:
                if (CategoryTranslation.objects.filter(language_code=lang, slug=t_slug).exclude(category=c).exists()
                        or Category.objects.filter(slug=t_slug).exclude(id=c.id).exists()):
                    raise HttpError(400, f"{lang.upper()} adresas „{t_slug}“ jau naudojamas")
            existing[lang], _ = CategoryTranslation.objects.update_or_create(
                category=c, language_code=lang,
                defaults={**{f: v[:CategoryTranslation._meta.get_field(f).max_length or None]
                             for f, v in texts.items()}, "slug": t_slug},
            )
    return _get_category(c.id)


@router.get("/catalog/categories", response=list[OpsCategoryRow], auth=_auth)
def ops_categories(request):
    from catalog.models import Category

    _guard(request)
    qs = (Category.objects.prefetch_related("translations")
          .annotate(product_count=Count("products")).order_by("tree_id", "lft"))
    return [{
        "id": c.id, "parent_id": c.parent_id, "level": c.level, "name": c.name, "slug": c.slug,
        "is_active": c.is_active, "product_count": c.product_count,
        "thumbnail": _file(c.card_image) or c.card_image_url or _file(c.hero_image) or c.hero_image_url or "",
        "languages": sorted(t.language_code for t in c.translations.all()),
    } for c in qs]


@router.get("/catalog/categories/{category_id}", response=OpsCategoryOut, auth=_auth)
def ops_category(request, category_id: int):
    _guard(request)
    return _category_out(_get_category(category_id))


@router.post("/catalog/categories", response=OpsCategoryOut, auth=_auth)
def ops_create_category(request, payload: OpsCategoryIn):
    _guard(request)
    return _category_out(_save_category(None, payload))


@router.patch("/catalog/categories/{category_id}", response=OpsCategoryOut, auth=_auth)
def ops_update_category(request, category_id: int, payload: OpsCategoryIn):
    _guard(request)
    return _category_out(_save_category(_get_category(category_id), payload))


@router.post("/catalog/categories/{category_id}/image", response=OpsCategoryOut, auth=_auth)
def ops_category_image(request, category_id: int, file: UploadedFile, kind: str = "hero"):
    _guard(request)
    field = CATEGORY_IMAGES.get(kind)
    if field is None:
        raise HttpError(400, "Netinkamas paveikslo tipas")
    c = _get_category(category_id)
    _validate_image(file)
    setattr(c, field, file)
    c.save(update_fields=[field])
    return _category_out(_get_category(category_id))


# --- Veiklos (sritis = veikla be tėvo) ----------------------------------------

ACTIVITY_TEXT = ("short_description", "image_alt", "seo_title", "seo_description")


class OpsActivityTranslation(Schema):
    language_code: str
    name: str = ""
    slug: str = ""
    short_description: str = ""
    content_json: dict | None = None
    seo_title: str = ""
    seo_description: str = ""


class OpsActivityIn(Schema):
    code: str = ""
    name: str
    parent_id: int | None = None
    short_description: str = ""
    content_json: dict | None = None
    image_alt: str = ""
    seo_title: str = ""
    seo_description: str = ""
    sort_order: int = 0
    is_active: bool = True
    min_products: int = 20
    remove_image: bool = False
    translations: list[OpsActivityTranslation] = []


class OpsActivityOut(Schema):
    id: int
    code: str
    name: str
    parent_id: int | None
    short_description: str
    content_json: dict | None
    image: str
    image_alt: str
    seo_title: str
    seo_description: str
    sort_order: int
    is_active: bool
    min_products: int
    product_count: int
    languages: list[str]
    translations: list[OpsActivityTranslation]


def _activity_out(a, counts: dict[int, int]) -> dict:
    translations = list(a.translations.all())
    return {
        "id": a.id, "code": a.code, "name": a.name, "parent_id": a.parent_id,
        "short_description": a.short_description or "", "content_json": a.content_json,
        "image": _file(a.image), "image_alt": a.image_alt or "",
        "seo_title": a.seo_title or "", "seo_description": a.seo_description or "",
        "sort_order": a.sort_order, "is_active": a.is_active, "min_products": a.min_products,
        "product_count": counts.get(a.id, 0),
        "languages": sorted(t.language_code for t in translations),
        "translations": [{
            "language_code": t.language_code, "name": t.name or "", "slug": t.slug or "",
            "short_description": t.short_description or "", "content_json": t.content_json,
            "seo_title": t.seo_title or "", "seo_description": t.seo_description or "",
        } for t in translations],
    }


def _get_activity(activity_id: int):
    from catalog.models import Activity

    a = Activity.objects.prefetch_related("translations").filter(id=activity_id).first()
    if a is None:
        raise HttpError(404, "Veikla nerasta")
    return a


def _activity_detail(a) -> dict:
    from catalog.activities import activity_product_counts

    return _activity_out(a, activity_product_counts())


def _save_activity(a, payload: OpsActivityIn):
    from catalog.models import Activity, ActivityTranslation

    sent = payload.model_fields_set if a is not None else set(OpsActivityIn.model_fields)
    name = payload.name.strip()
    if not name:
        raise HttpError(400, "Pavadinimas privalomas")
    code = _slug(payload.code, name)[:64] if (a is None or "code" in sent) else a.code
    clash = Activity.objects.filter(code=code)
    if a is not None:
        clash = clash.exclude(id=a.id)
    if clash.exists():
        raise HttpError(400, f"Veikla „{code}“ jau yra")
    parent = None
    if "parent_id" in sent and payload.parent_id:
        parent = Activity.objects.filter(id=payload.parent_id).first()
        if parent is None:
            raise HttpError(400, "Sritis nerasta")
        if parent.parent_id:
            raise HttpError(400, "Leidžiami tik du lygiai: sritis → veikla")
        if a is not None and (parent.id == a.id or a.children.exists()):
            raise HttpError(400, "Sritis su veiklomis negali tapti veikla")
    if "min_products" in sent and payload.min_products < 0:
        raise HttpError(400, "Minimalus prekių skaičius negali būti neigiamas")
    content = _doc(payload.content_json) if "content_json" in sent else None
    lang_default = get_default_language_code()

    with transaction.atomic():
        if a is not None:
            fresh = Activity.objects.select_for_update().filter(id=a.id).values("image").first() or {}
            for f, v in fresh.items():
                setattr(a, f, v)
        a = a or Activity()
        a.code = code
        a.name = name[:128]
        if "parent_id" in sent:
            a.parent = parent
        for f in ("sort_order", "is_active", "min_products"):
            if f in sent:
                setattr(a, f, getattr(payload, f))
        if "content_json" in sent:
            a.content_json = content
        _set_text(a, payload, sent, ACTIVITY_TEXT)
        if payload.remove_image:
            a.image = ""
        a.save()
        existing: dict[str, ActivityTranslation] = {}
        for t in ActivityTranslation.objects.filter(activity=a):
            key = t.language_code.lower()
            if key not in existing or t.language_code == key:
                existing[key] = t
        for item in (payload.translations if "translations" in sent else []):
            lang = _lang(item.language_code)
            if lang == lang_default:
                continue
            cur = existing.get(lang)
            texts = {f: _tr_text(item, cur, f) for f in
                     ("name", "short_description", "seo_title", "seo_description")}
            if "slug" in item.model_fields_set:
                slug = slugify((item.slug or "").strip(), allow_unicode=False)[:128]
            else:
                slug = cur.slug if cur is not None else ""
            if "content_json" in item.model_fields_set:
                doc = _doc(item.content_json)
            else:
                doc = cur.content_json if cur is not None else None
            if not any(texts.values()) and not slug and not doc:
                ActivityTranslation.objects.filter(activity=a, language_code__iexact=lang).delete()
                existing.pop(lang, None)
                continue
            if slug:
                if Activity.objects.filter(code__iexact=slug).exclude(id=a.id).exists():
                    raise HttpError(400, f"Slug „{slug}“ jau naudojamas kaip kitos veiklos kodas")
                if (
                    ActivityTranslation.objects.filter(language_code__iexact=lang, slug__iexact=slug)
                    .exclude(activity=a)
                    .exists()
                ):
                    raise HttpError(400, f"Slug „{slug}“ ({lang}) jau užimtas")
            vals = {
                **{f: v[:ActivityTranslation._meta.get_field(f).max_length] for f, v in texts.items()},
                "slug": slug,
                "content_json": doc,
            }
            if cur is not None:
                ActivityTranslation.objects.filter(
                    activity=a, language_code__iexact=lang
                ).exclude(pk=cur.pk).delete()
                cur.language_code = lang
                for f, v in vals.items():
                    setattr(cur, f, v)
                cur.save()
                existing[lang] = cur
            else:
                existing[lang] = ActivityTranslation.objects.create(
                    activity=a, language_code=lang, **vals,
                )
    return _get_activity(a.id)


@router.get("/catalog/activities", response=list[OpsActivityOut], auth=_auth)
def ops_activities(request):
    from catalog.activities import activity_product_counts
    from catalog.models import Activity

    _guard(request)
    counts = activity_product_counts()
    qs = Activity.objects.prefetch_related("translations").order_by("sort_order", "name")
    return [_activity_out(a, counts) for a in qs]


@router.get("/catalog/activities/{activity_id}", response=OpsActivityOut, auth=_auth)
def ops_activity(request, activity_id: int):
    _guard(request)
    return _activity_detail(_get_activity(activity_id))


@router.post("/catalog/activities", response=OpsActivityOut, auth=_auth)
def ops_create_activity(request, payload: OpsActivityIn):
    _guard(request)
    return _activity_detail(_save_activity(None, payload))


@router.patch("/catalog/activities/{activity_id}", response=OpsActivityOut, auth=_auth)
def ops_update_activity(request, activity_id: int, payload: OpsActivityIn):
    _guard(request)
    return _activity_detail(_save_activity(_get_activity(activity_id), payload))


@router.post("/catalog/activities/{activity_id}/image", response=OpsActivityOut, auth=_auth)
def ops_activity_image(request, activity_id: int, file: UploadedFile):
    _guard(request)
    a = _get_activity(activity_id)
    _validate_image(file)
    a.image = file
    a.save(update_fields=["image"])
    return _activity_detail(_get_activity(activity_id))
