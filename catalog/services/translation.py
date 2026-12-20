"""Prekių vertimo servisas per OpenAI Chat Completions API (LT -> PL/EN/LV/ET/DE).

Naudojamas:
- ops API endpoint'o (`POST /api/v1/ops/catalog/products/{id}/translate`) rankiniam
  vertimui iš administravimo panelės;
- CLI komandos (`manage.py translate_products`) vienkartiniam ar pakartotiniam
  masiniam prekių vertimui.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

import requests
from django.conf import settings
from django.db import transaction

from catalog.models import Product, ProductTranslation
from catalog.services.slugs import assign_translation_slug

logger = logging.getLogger(__name__)

CHAT_COMPLETIONS_URL = "https://api.openai.com/v1/chat/completions"

SUPPORTED_TRANSLATE_LANGUAGES: dict[str, str] = {
    "pl": "Polish",
    "en": "English",
    "lv": "Latvian",
    "et": "Estonian",
    "de": "German",
}


class TranslationConfigError(Exception):
    """Raised when OPENAI_API_KEY is missing or configuration is invalid."""


class TranslationError(Exception):
    """Raised when the translation API call fails or returns invalid data."""


@dataclass
class TranslateResult:
    translated: list[str]
    skipped: list[str]
    translations: list[ProductTranslation]


def capitalize_first(text: str) -> str:
    """Ensure product title starts with an uppercase letter (preserving leading whitespace cleanup)."""
    s = (text or "").strip()
    if not s:
        return ""
    if s[0].islower():
        return s[0].upper() + s[1:]
    return s


def _build_prompt(product: Product, target_lang_code: str) -> tuple[str, str]:
    lang_name = SUPPORTED_TRANSLATE_LANGUAGES[target_lang_code]
    system_prompt = (
        f"You are a professional e-commerce translator specializing in fishing tackle, "
        f"boating, and outdoor camping equipment. Translate the provided Lithuanian product "
        f"fields into natural, accurate {lang_name} ({target_lang_code}).\n"
        "Rules:\n"
        "1. Return ONLY a JSON object with keys: name, description, seo_title, seo_description, seo_keywords.\n"
        "2. Product `name` MUST start with a capital letter.\n"
        "3. Keep brand names, model names, SKUs, color codes, and technical units (mm, cm, m, g, kg, lb, oz, ft) intact.\n"
        "4. Preserve any Markdown or HTML tags in `description` verbatim; translate only human-readable text.\n"
        "5. If an input field is empty, return an empty string for that field — do NOT invent text.\n"
        "6. Use authentic local fishing terminology (e.g. Polish: kołowrotek, wędka, plecionka, żyłka, przynęta, haczyk)."
    )
    payload = {
        "brand": product.brand.name if product.brand_id and product.brand else "",
        "category": product.category.name if product.category_id and product.category else "",
        "name": (product.name or "").strip(),
        "description": (product.description or "").strip(),
        "seo_title": (product.seo_title or "").strip(),
        "seo_description": (product.seo_description or "").strip(),
        "seo_keywords": (product.seo_keywords or "").strip(),
    }
    return system_prompt, json.dumps(payload, ensure_ascii=False)


def _call_openai(system_prompt: str, user_content: str, *, api_key: str, model: str, timeout: int = 60) -> dict:
    try:
        resp = requests.post(
            CHAT_COMPLETIONS_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise TranslationError(f"OpenAI ryšio klaida: {exc}") from exc

    if resp.status_code >= 400:
        detail = ""
        try:
            detail = (resp.json().get("error") or {}).get("message") or ""
        except ValueError:
            detail = resp.text[:200]
        raise TranslationError(f"OpenAI API klaida ({resp.status_code}): {detail}")

    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise TranslationError(f"Neteisingas OpenAI atsakymo formatas: {exc}") from exc

    if not isinstance(parsed, dict):
        raise TranslationError("OpenAI atsakymas nėra JSON objektas")
    return parsed


def translate_product_to_languages(
    product: Product,
    target_languages: list[str],
    *,
    overwrite: bool = False,
    model: str | None = None,
    api_key: str | None = None,
) -> TranslateResult:
    """Translate `product` from base LT fields into each requested target language."""
    key = (api_key if api_key is not None else getattr(settings, "OPENAI_API_KEY", "")) or ""
    if not key:
        raise TranslationConfigError("OPENAI_API_KEY nenustatytas aplinkoje.")

    chosen_model = (model or getattr(settings, "OPENAI_TRANSLATE_MODEL", "") or "gpt-4o-mini").strip()

    langs: list[str] = []
    for raw in target_languages:
        code = (raw or "").strip().lower()
        if not code or code == "lt":
            continue
        if code not in SUPPORTED_TRANSLATE_LANGUAGES:
            raise ValueError(
                f"Nepalaikoma vertimo kalba „{code}“. Galimos: {', '.join(sorted(SUPPORTED_TRANSLATE_LANGUAGES))}"
            )
        if code not in langs:
            langs.append(code)

    if not langs:
        raise ValueError("Nurodykite bent vieną tikslinę kalbą (pvz. pl, en, lv).")

    if not (product.name or "").strip():
        raise ValueError("Prekė neturi bazinio (LT) pavadinimo, kurį būtų galima išversti.")

    existing = {
        (t.language_code or "").lower(): t
        for t in ProductTranslation.objects.filter(product=product, language_code__in=langs)
    }

    translated: list[str] = []
    skipped: list[str] = []
    pending: list[tuple[str, str, str, str, str, str]] = []

    for code in langs:
        cur = existing.get(code)
        if not overwrite and cur is not None and (cur.name or "").strip():
            skipped.append(code)
            continue

        system_prompt, user_content = _build_prompt(product, code)
        parsed = _call_openai(system_prompt, user_content, api_key=key, model=chosen_model)

        tr_name = capitalize_first(str(parsed.get("name") or ""))
        if not tr_name:
            raise TranslationError(f"OpenAI grąžino tuščią pavadinimą kalbai „{code}“.")

        tr_desc = str(parsed.get("description") or "").strip() if (product.description or "").strip() else ""
        tr_seo_title = str(parsed.get("seo_title") or "").strip() if (product.seo_title or "").strip() else ""
        tr_seo_desc = str(parsed.get("seo_description") or "").strip() if (product.seo_description or "").strip() else ""
        tr_seo_kw = str(parsed.get("seo_keywords") or "").strip() if (product.seo_keywords or "").strip() else ""
        pending.append((code, tr_name, tr_desc, tr_seo_title, tr_seo_desc, tr_seo_kw))

    if pending:
        with transaction.atomic():
            for code, tr_name, tr_desc, tr_seo_title, tr_seo_desc, tr_seo_kw in pending:
                obj, _created = ProductTranslation.objects.get_or_create(
                    product=product, language_code=code
                )
                if not overwrite and (obj.name or "").strip():
                    skipped.append(code)
                    continue
                obj.name = tr_name[:255]
                if overwrite or not (obj.description or "").strip():
                    obj.description = tr_desc
                if overwrite or not (obj.seo_title or "").strip():
                    obj.seo_title = tr_seo_title[:255]
                if overwrite or not (obj.seo_description or "").strip():
                    obj.seo_description = tr_seo_desc[:320]
                if overwrite or not (obj.seo_keywords or "").strip():
                    obj.seo_keywords = tr_seo_kw[:255]
                if not (obj.slug or "").strip() or overwrite:
                    assign_translation_slug(obj, obj.name)
                obj.save()
                translated.append(code)

    all_trs = list(ProductTranslation.objects.filter(product=product).order_by("language_code"))
    return TranslateResult(translated=translated, skipped=skipped, translations=all_trs)
