from __future__ import annotations

from dataclasses import dataclass

from django.template.loader import render_to_string

from .blocks import render_text
from .brand import brand_context, default_shop
from .catalog import EMAILS, EmailBuild
from .i18n import Translator
from .order import order_summary
from .urls import storefront_url


@dataclass(frozen=True)
class RenderedEmail:
    subject: str
    body_text: str
    body_html: str
    language_code: str


def _enrich(ctx: dict, lang: str, shop, *, summary: bool = True) -> None:
    order = ctx.get("order")
    if order is not None:
        ctx.setdefault("order_id", order.id)
        ctx.setdefault("currency", order.currency)
        if summary and "summary" not in ctx:
            ctx["summary"] = order_summary(order, lang)
    if ctx.get("order_id") and not ctx.get("order_url"):
        ctx["order_url"] = storefront_url(f"/paskyra/uzsakymai/{ctx['order_id']}", lang, shop)
    product = ctx.get("product")
    if product is not None:
        from catalog.localization import localize_product

        loc = localize_product(product, language_code=lang)
        ctx.setdefault("product_name", loc.get("name") or product.name)
        ctx.setdefault("product_url", storefront_url(f"/p/{loc.get('slug') or product.slug}",
                                                     lang, shop))


def legacy_context(context: dict | None, lang: str, shop=None) -> dict:
    """DB šablonams: tie patys `order_id`/`order_url`/`product_*`/`shop_url` kaip kode."""
    ctx = dict(context or {})
    _enrich(ctx, lang, shop if shop is not None else default_shop(), summary=False)
    ctx.setdefault("shop_url", storefront_url("/", lang, shop if shop is not None else default_shop()))
    return ctx


def render_email(key: str, *, context: dict | None, language_code: str, shop=None) -> RenderedEmail:
    spec = EMAILS[key]
    lang = language_code
    if shop is None:
        shop = default_shop()
    ctx = {**brand_context(shop, lang), **(context or {})}
    _enrich(ctx, lang, shop)

    text_t = Translator(key, lang, ctx, html=False)
    html_t = Translator(key, lang, ctx, html=True)
    subject = " ".join(text_t("subject").split())

    footer_text = [text_t("signoff"), text_t("team")]
    body_text = "\n\n".join(x for x in (
        render_text(spec.build(EmailBuild(ctx, text_t, lang))),
        "\n".join(footer_text),
        text_t("questions"),
        "\n".join(ctx.get("legal_lines") or []),
    ) if x)

    body_html = render_to_string("notifications/email/base.html", {
        "lang": lang,
        "subject": subject,
        "preheader": html_t("preheader"),
        "blocks": spec.build(EmailBuild(ctx, html_t, lang)),
        "brand": ctx,
        "signoff": html_t("signoff"),
        "team": html_t("team"),
        "questions": html_t("questions"),
        "footer_note": html_t("footer_note"),
    })
    return RenderedEmail(subject=subject, body_text=body_text.strip() + "\n",
                         body_html=body_html, language_code=lang)


def render_sample(key: str, *, language_code: str, shop=None) -> RenderedEmail:
    return render_email(key, context=EMAILS[key].sample(), language_code=language_code, shop=shop)
