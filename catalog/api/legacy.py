from __future__ import annotations

from ninja import Schema
from ninja.errors import HttpError

from ..legacy_redirects import resolve_legacy_url
from .shared import _shop_or_404_when_strict, router


class LegacyRedirectOut(Schema):
    location: str
    external: bool
    target_type: str


@router.get("/legacy-redirect", response=LegacyRedirectOut)
def legacy_redirect(request, path: str, query: str = ""):
    """Seno (PrestaShop) URL taikinys; FE kviečia tik 404 atveju ir daro 301."""
    shop = _shop_or_404_when_strict(request)
    target = resolve_legacy_url(path, query, shop)
    if target is None:
        raise HttpError(404, "No legacy redirect")
    return {"location": target.location, "external": target.external, "target_type": target.target_type}
