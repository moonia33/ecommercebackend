"""Laiškų vertimai: notifications/emails/locale/<kalba>.json.

Sekcija `common` – bendri tekstai, kitos – pagal laiško raktą. Tekstai yra
Django šablono eilutės ({{ order_id }}, {% if %}), HTML režimu kintamieji
escape'inami.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from django.template import Context, Engine
from django.utils.safestring import mark_safe

from api.i18n import normalize_language_code

EMAIL_LANGUAGES = ("lt", "lv", "pl", "en")
FALLBACK_LANGUAGE = "en"
LOCALE_DIR = Path(__file__).resolve().parent / "locale"


@lru_cache(maxsize=None)
def load_catalog(lang: str) -> dict:
    path = LOCALE_DIR / f"{lang}.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=512)
def _compile(source: str):
    return Engine.get_default().from_string(source)


def resolve_language(requested: str | None, shop=None) -> str:
    """Prašoma kalba, jei turime vertimą; kita žinoma kalba → EN;
    nenurodyta → parduotuvės kalba → LT."""
    code = normalize_language_code(requested)
    if code in EMAIL_LANGUAGES:
        return code
    if code:
        return FALLBACK_LANGUAGE
    shop_lang = normalize_language_code(getattr(shop, "default_language_code", ""))
    return shop_lang if shop_lang in EMAIL_LANGUAGES else "lt"


class Translator:
    def __init__(self, key: str, lang: str, context: dict, *, html: bool):
        self.key = key
        self.lang = lang
        self.context = context
        self.html = html

    def source(self, name: str) -> str:
        for lang in dict.fromkeys((self.lang, FALLBACK_LANGUAGE, "lt")):
            cat = load_catalog(lang)
            for section in (self.key, "common"):
                value = (cat.get(section) or {}).get(name)
                if value is not None:
                    return value
        raise KeyError(f"{self.key}.{name}")

    def __call__(self, name: str, **extra) -> str:
        ctx = Context({**self.context, **extra}, autoescape=self.html)
        out = _compile(self.source(name)).render(ctx).strip()
        return mark_safe(out) if self.html else out
