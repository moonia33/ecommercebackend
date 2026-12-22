"""GPSR (ES) 2023/988 duomenys prekės puslapiui ir saugos tekstų vertimas.

Saugos tekstai (`Product.additional_info`: gpsr, ingredients) ateina iš tiekėjų
angliškai. Verčiama pagal šaltinio teksto sha256 į aktyvių parduotuvių kalbas;
trūkstant vertimo rodomas originalas (geriau angliškas įspėjimas nei jokio).
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field

from django.conf import settings

logger = logging.getLogger(__name__)

SAFETY_TEXT_KINDS = ("gpsr", "ingredients")
SOURCE_LANGUAGE = "en"

EU_COUNTRIES = frozenset({
    "AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR", "GR", "HR",
    "HU", "IE", "IT", "LT", "LU", "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK",
})

LANGUAGE_NAMES = {
    "lt": "Lithuanian",
    "pl": "Polish",
    "lv": "Latvian",
    "et": "Estonian",
    "de": "German",
    "en": "English",
}


def source_hash(text: str) -> str:
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()


def safety_source_texts(additional_info) -> list[tuple[str, str]]:
    info = additional_info if isinstance(additional_info, dict) else {}
    out = []
    for kind in SAFETY_TEXT_KINDS:
        text = str(info.get(kind) or "").strip()
        if text:
            out.append((kind, text))
    return out


def localized_safety_notices(additional_info, language_code: str | None) -> list[dict]:
    from catalog.models import SafetyTextTranslation

    sources = safety_source_texts(additional_info)
    if not sources:
        return []
    lang = (language_code or "").strip().lower()
    translated: dict[str, str] = {}
    if lang and lang != SOURCE_LANGUAGE:
        translated = dict(
            SafetyTextTranslation.objects.filter(
                language_code=lang,
                source_hash__in=[source_hash(t) for _k, t in sources],
            ).values_list("source_hash", "text")
        )
    return [
        {"kind": kind, "text": translated.get(source_hash(text)) or text}
        for kind, text in sources
    ]


def _operator(name: str, address: str, country: str, email: str, phone: str, url: str) -> dict | None:
    if not any((address, email, url)):
        return None
    return {
        "name": name,
        "address": address,
        "country_code": country,
        "email": email,
        "phone": phone,
        "url": url,
    }


def manufacturer_out(brand) -> dict | None:
    if brand is None:
        return None
    return _operator(
        (brand.manufacturer_name or brand.name or "").strip(),
        (brand.manufacturer_address or "").strip(),
        brand.manufacturer_country or "",
        brand.manufacturer_email or "",
        "",
        brand.manufacturer_url or "",
    )


def responsible_person_out(person) -> dict | None:
    if person is None:
        return None
    return _operator(
        person.name, (person.address or "").strip(), person.country_code or "",
        person.email or "", person.phone or "", person.website or "",
    )


def product_safety_payload(product, language_code: str | None) -> dict | None:
    brand = product.brand if product.brand_id else None
    person = None
    if getattr(product, "responsible_person_id", None):
        person = product.responsible_person
    elif brand is not None and brand.responsible_person_id:
        person = brand.responsible_person
    payload = {
        "manufacturer": manufacturer_out(brand),
        "responsible_person": responsible_person_out(person),
        "notices": localized_safety_notices(product.additional_info, language_code),
    }
    if not any(payload.values()):
        return None
    return payload


def brand_missing(brand, *, has_person: bool) -> list[str]:
    """Ko trūksta GPSR prekės puslapiui (admin sąrašui)."""
    missing = []
    if not (brand.manufacturer_address or "").strip():
        missing.append("address")
    if not (brand.manufacturer_email or brand.manufacturer_url):
        missing.append("contact")
    if not brand.manufacturer_country:
        missing.append("country")
    elif brand.manufacturer_country not in EU_COUNTRIES and not has_person:
        missing.append("responsible_person")
    return missing


# --- Vertimas ----------------------------------------------------------------


class SafetyTranslationError(Exception):
    pass


@dataclass
class SafetyTranslateResult:
    translated: int = 0
    failed: list[str] = field(default_factory=list)


def target_languages() -> list[str]:
    """Aktyvių parduotuvių kalbos, išskyrus šaltinio (en)."""
    from api.models import ShopLanguage

    codes = (
        ShopLanguage.objects.filter(is_active=True, shop__is_active=True)
        .values_list("language_code", flat=True)
        .distinct()
    )
    return sorted({c.lower() for c in codes if c and c.lower() != SOURCE_LANGUAGE and c.lower() in LANGUAGE_NAMES})


def collect_source_texts(*, active_only: bool = True) -> dict[str, str]:
    from catalog.models import Product

    qs = Product.objects.exclude(additional_info={})
    if active_only:
        qs = qs.filter(is_active=True)
    out: dict[str, str] = {}
    for info in qs.values_list("additional_info", flat=True).iterator():
        for _kind, text in safety_source_texts(info):
            out.setdefault(source_hash(text), text)
    return out


def _translate_one(text: str, lang: str, *, api_key: str, model: str) -> str:
    from catalog.services.translation import TranslationError, _call_openai

    system_prompt = (
        "You translate product safety warnings, hazard statements and ingredient lists "
        "required by the EU General Product Safety Regulation for an online fishing and "
        f"outdoor gear store. Translate the English text into {LANGUAGE_NAMES[lang]} ({lang}).\n"
        "Rules:\n"
        '1. Return ONLY a JSON object {"text": "..."}.\n'
        "2. Translate completely and literally in meaning; do not shorten, soften, add or omit warnings.\n"
        "3. Keep numbers, units, chemical names, CAS/EC numbers, product codes and brand names unchanged.\n"
        "4. Use the official EU CLP wording in the target language for standard hazard phrases.\n"
        "5. Keep line breaks and list structure."
    )
    try:
        parsed = _call_openai(system_prompt, json.dumps({"text": text}, ensure_ascii=False),
                              api_key=api_key, model=model, timeout=120)
    except TranslationError as exc:
        raise SafetyTranslationError(str(exc)) from exc
    out = str(parsed.get("text") or "").strip()
    if not out or not (0.4 <= len(out) / max(len(text), 1) <= 2.5):
        raise SafetyTranslationError(f"netinkamas vertimas ({len(out)} simb. iš {len(text)})")
    return out


def translate_missing_safety_texts(
    *,
    languages: list[str] | None = None,
    model: str | None = None,
    limit: int = 0,
    dry_run: bool = False,
) -> SafetyTranslateResult:
    from catalog.models import SafetyTextTranslation

    langs = [l for l in (languages if languages is not None else target_languages())
             if l in LANGUAGE_NAMES and l != SOURCE_LANGUAGE]
    sources = collect_source_texts()
    existing = set(
        SafetyTextTranslation.objects.filter(source_hash__in=list(sources), language_code__in=langs)
        .values_list("source_hash", "language_code")
    )
    todo = [(h, l) for h in sorted(sources) for l in langs if (h, l) not in existing]
    if limit:
        todo = todo[:limit]
    result = SafetyTranslateResult()
    if dry_run or not todo:
        result.translated = len(todo) if dry_run else 0
        return result

    key = getattr(settings, "OPENAI_API_KEY", "") or ""
    if not key:
        raise SafetyTranslationError("OPENAI_API_KEY nenustatytas aplinkoje.")
    chosen = (model or getattr(settings, "OPENAI_SAFETY_TRANSLATE_MODEL", "") or "gpt-4.1").strip()

    for h, lang in todo:
        try:
            text = _translate_one(sources[h], lang, api_key=key, model=chosen)
        except SafetyTranslationError as exc:
            logger.warning("safety text %s/%s: %s", h[:10], lang, exc)
            result.failed.append(f"{h[:10]}:{lang}")
            continue
        SafetyTextTranslation.objects.update_or_create(
            source_hash=h, language_code=lang,
            defaults={"text": text, "is_manual": False},
        )
        result.translated += 1
    return result
