"""Ops API (ecommerceadmin): GPSR – gamintojų rekvizitai, atsakingi asmenys ES, saugos tekstų vertimai."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.db import transaction
from django.db.models import Count, Q
from ninja import Schema
from ninja.errors import HttpError

from api.i18n import get_supported_language_codes
from catalog.services.safety import (
    EU_COUNTRIES,
    LANGUAGE_NAMES,
    SOURCE_LANGUAGE,
    brand_missing,
    safety_source_texts,
    source_hash,
)
from checkout.ops.shared import _auth, router
from cms.ops import _guard


def _email(raw: str | None) -> str:
    value = (raw or "").strip()
    if value:
        try:
            validate_email(value)
        except ValidationError:
            raise HttpError(400, f"Netinkamas el. paštas: {value}")
    return value


def _web(raw: str | None) -> str:
    value = (raw or "").strip()
    if value:
        if not value.startswith(("http://", "https://")):
            value = f"https://{value}"
        try:
            URLValidator(schemes=["http", "https"])(value)
        except ValidationError:
            raise HttpError(400, f"Netinkamas adresas: {value}")
    return value


def _country(raw: str | None, *, required: bool = False) -> str:
    value = (raw or "").strip().upper()
    if value and (len(value) != 2 or not value.isalpha()):
        raise HttpError(400, "Šalies kodas – 2 raidės (ISO 3166-1), pvz. LT")
    if required and not value:
        raise HttpError(400, "Šalis privaloma")
    return value


def _person_or_400(person_id: int | None):
    from catalog.models import ResponsiblePerson

    if person_id is None:
        return None
    person = ResponsiblePerson.objects.filter(id=person_id).first()
    if person is None:
        raise HttpError(400, "Atsakingas asmuo nerastas")
    return person


# --- Atsakingi asmenys ES ----------------------------------------------------


class OpsResponsiblePersonIn(Schema):
    name: str
    address: str
    country_code: str
    email: str = ""
    phone: str = ""
    website: str = ""


class OpsResponsiblePersonOut(OpsResponsiblePersonIn):
    id: int
    brands_count: int = 0
    products_count: int = 0


def _person_out(p) -> dict:
    return {
        "id": p.id, "name": p.name, "address": p.address, "country_code": p.country_code,
        "email": p.email, "phone": p.phone, "website": p.website,
        "brands_count": getattr(p, "brands_count", 0) or 0,
        "products_count": getattr(p, "products_count", 0) or 0,
    }


def _save_person(person, payload: OpsResponsiblePersonIn):
    from catalog.models import ResponsiblePerson

    name = (payload.name or "").strip()
    address = (payload.address or "").strip()
    if not name or not address:
        raise HttpError(400, "Pavadinimas ir adresas privalomi")
    email, website = _email(payload.email), _web(payload.website)
    if not (email or website):
        raise HttpError(400, "Reikia el. pašto arba svetainės")
    person = person or ResponsiblePerson()
    person.name = name[:255]
    person.address = address
    person.country_code = _country(payload.country_code, required=True)
    if person.country_code not in EU_COUNTRIES:
        raise HttpError(400, "Atsakingas asmuo turi būti įsisteigęs ES")
    person.email = email
    person.phone = (payload.phone or "").strip()[:50]
    person.website = website
    person.save()
    return person


@router.get("/catalog/responsible-persons", response=list[OpsResponsiblePersonOut], auth=_auth)
def ops_responsible_persons(request):
    from catalog.models import ResponsiblePerson

    _guard(request)
    qs = ResponsiblePerson.objects.annotate(
        brands_count=Count("brands", distinct=True),
        products_count=Count("products", distinct=True),
    ).order_by("name")
    return [_person_out(p) for p in qs]


@router.post("/catalog/responsible-persons", response=OpsResponsiblePersonOut, auth=_auth)
def ops_create_responsible_person(request, payload: OpsResponsiblePersonIn):
    _guard(request)
    return _person_out(_save_person(None, payload))


@router.patch("/catalog/responsible-persons/{person_id}", response=OpsResponsiblePersonOut, auth=_auth)
def ops_update_responsible_person(request, person_id: int, payload: OpsResponsiblePersonIn):
    _guard(request)
    person = _person_or_400(person_id)
    return _person_out(_save_person(person, payload))


@router.delete("/catalog/responsible-persons/{person_id}", auth=_auth)
def ops_delete_responsible_person(request, person_id: int):
    from catalog.models import ResponsiblePerson

    _guard(request)
    deleted, _ = ResponsiblePerson.objects.filter(id=person_id).delete()
    if not deleted:
        raise HttpError(404, "Atsakingas asmuo nerastas")
    return {"ok": True}


# --- Gamintojai --------------------------------------------------------------


class OpsManufacturerRow(Schema):
    id: int
    name: str
    slug: str
    is_active: bool
    products_count: int
    manufacturer_name: str = ""
    manufacturer_address: str = ""
    manufacturer_country: str = ""
    manufacturer_email: str = ""
    manufacturer_url: str = ""
    responsible_person_id: int | None = None
    responsible_person_name: str = ""
    # address | contact | country | responsible_person
    missing: list[str] = []


class OpsManufacturerIn(Schema):
    manufacturer_name: str | None = None
    manufacturer_address: str | None = None
    manufacturer_country: str | None = None
    manufacturer_email: str | None = None
    manufacturer_url: str | None = None
    responsible_person_id: int | None = None


def _manufacturer_row(b) -> dict:
    person = b.responsible_person if b.responsible_person_id else None
    return {
        "id": b.id, "name": b.name, "slug": b.slug, "is_active": b.is_active,
        "products_count": getattr(b, "products_count", 0) or 0,
        "manufacturer_name": b.manufacturer_name, "manufacturer_address": b.manufacturer_address,
        "manufacturer_country": b.manufacturer_country, "manufacturer_email": b.manufacturer_email,
        "manufacturer_url": b.manufacturer_url,
        "responsible_person_id": b.responsible_person_id,
        "responsible_person_name": person.name if person else "",
        "missing": brand_missing(b, has_person=person is not None),
    }


def _manufacturers_qs():
    from catalog.models import Brand

    return Brand.objects.select_related("responsible_person").annotate(
        products_count=Count("products", filter=Q(products__is_active=True)),
    )


@router.get("/catalog/manufacturers", response=list[OpsManufacturerRow], auth=_auth)
def ops_manufacturers(request, q: str = "", missing: bool = False, with_products: bool = True):
    """Gamintojai pagal aktyvių prekių skaičių; `missing=true` – tik su trūkstamais GPSR duomenimis."""
    _guard(request)
    qs = _manufacturers_qs()
    if with_products:
        qs = qs.filter(products_count__gt=0)
    if q.strip():
        qs = qs.filter(Q(name__icontains=q.strip()) | Q(manufacturer_name__icontains=q.strip()))
    rows = [_manufacturer_row(b) for b in qs.order_by("-products_count", "name")]
    if missing:
        rows = [r for r in rows if r["missing"]]
    return rows


@router.patch("/catalog/manufacturers/{brand_id}", response=OpsManufacturerRow, auth=_auth)
def ops_update_manufacturer(request, brand_id: int, payload: OpsManufacturerIn):
    _guard(request)
    brand = _manufacturers_qs().filter(id=brand_id).first()
    if brand is None:
        raise HttpError(404, "Gamintojas nerastas")
    sent = payload.model_fields_set
    if "manufacturer_name" in sent:
        brand.manufacturer_name = (payload.manufacturer_name or "").strip()[:255]
    if "manufacturer_address" in sent:
        brand.manufacturer_address = (payload.manufacturer_address or "").strip()
    if "manufacturer_country" in sent:
        brand.manufacturer_country = _country(payload.manufacturer_country)
    if "manufacturer_email" in sent:
        brand.manufacturer_email = _email(payload.manufacturer_email)
    if "manufacturer_url" in sent:
        brand.manufacturer_url = _web(payload.manufacturer_url)
    if "responsible_person_id" in sent:
        person = _person_or_400(payload.responsible_person_id)
        brand.responsible_person = person
    brand.save()
    return _manufacturer_row(brand)


# --- Saugos tekstai ----------------------------------------------------------


class OpsSafetyTranslation(Schema):
    language_code: str
    text: str
    is_manual: bool = False


class OpsSafetyTextOut(Schema):
    source_hash: str
    # gpsr | ingredients
    kind: str
    text: str
    products_count: int
    translations: list[OpsSafetyTranslation] = []
    missing_languages: list[str] = []


class OpsSafetyTextIn(Schema):
    translations: list[OpsSafetyTranslation]


class OpsSafetyTranslateIn(Schema):
    languages: list[str] | None = None


def _safety_texts() -> dict[str, dict]:
    from catalog.models import Product

    out: dict[str, dict] = {}
    rows = Product.objects.filter(is_active=True).exclude(additional_info={})
    for info in rows.values_list("additional_info", flat=True).iterator():
        for kind, text in safety_source_texts(info):
            h = source_hash(text)
            entry = out.setdefault(h, {"source_hash": h, "kind": kind, "text": text, "products_count": 0})
            entry["products_count"] += 1
    return out


def _target_langs() -> list[str]:
    from catalog.services.safety import target_languages

    return target_languages()


@router.get("/catalog/safety-texts", response=list[OpsSafetyTextOut], auth=_auth)
def ops_safety_texts(request, missing: bool = False):
    """Unikalūs tiekėjų saugos tekstai (en) ir jų vertimai į aktyvių parduotuvių kalbas."""
    from catalog.models import SafetyTextTranslation

    _guard(request)
    texts = _safety_texts()
    langs = _target_langs()
    by_hash: dict[str, list[dict]] = {}
    for t in SafetyTextTranslation.objects.filter(source_hash__in=list(texts)).order_by("language_code"):
        by_hash.setdefault(t.source_hash, []).append(
            {"language_code": t.language_code, "text": t.text, "is_manual": t.is_manual})
    rows = []
    for h, entry in texts.items():
        trs = by_hash.get(h, [])
        have = {t["language_code"] for t in trs}
        miss = [l for l in langs if l not in have]
        if missing and not miss:
            continue
        rows.append({**entry, "translations": trs, "missing_languages": miss})
    rows.sort(key=lambda r: (-r["products_count"], r["source_hash"]))
    return rows


@router.patch("/catalog/safety-texts/{source_hash_value}", response=OpsSafetyTextOut, auth=_auth)
def ops_update_safety_text(request, source_hash_value: str, payload: OpsSafetyTextIn):
    """Ranka pataisytas vertimas (is_manual) – automatinis vertimas jo neperrašo.
    Tuščias tekstas ištrina vertimą (bus rodomas originalas / išverstas iš naujo)."""
    from catalog.models import SafetyTextTranslation

    _guard(request)
    texts = _safety_texts()
    entry = texts.get(source_hash_value)
    if entry is None:
        raise HttpError(404, "Saugos tekstas nerastas")
    with transaction.atomic():
        for item in payload.translations:
            lang = (item.language_code or "").strip().lower()
            if lang not in get_supported_language_codes() or lang not in LANGUAGE_NAMES or lang == SOURCE_LANGUAGE:
                raise HttpError(400, f"Nepalaikoma kalba: {item.language_code}")
            text = (item.text or "").strip()
            if not text:
                SafetyTextTranslation.objects.filter(source_hash=source_hash_value, language_code=lang).delete()
                continue
            SafetyTextTranslation.objects.update_or_create(
                source_hash=source_hash_value, language_code=lang,
                defaults={"text": text, "is_manual": True},
            )
    trs = [
        {"language_code": t.language_code, "text": t.text, "is_manual": t.is_manual}
        for t in SafetyTextTranslation.objects.filter(source_hash=source_hash_value).order_by("language_code")
    ]
    have = {t["language_code"] for t in trs}
    return {**entry, "translations": trs, "missing_languages": [l for l in _target_langs() if l not in have]}


@router.post("/catalog/safety-texts/translate", auth=_auth)
def ops_translate_safety_texts(request):
    """Paleidžia trūkstamų vertimų darbą fone (Celery)."""
    from catalog.tasks import translate_safety_texts_task
    from config.celery import safe_delay

    _guard(request)
    queued = safe_delay(translate_safety_texts_task) is not None
    if not queued:
        raise HttpError(503, "Užduočių eilė nepasiekiama")
    return {"queued": True}
