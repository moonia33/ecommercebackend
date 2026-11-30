"""Senų URL (PrestaShop) peradresavimų importas iš CSV.

CSV stulpeliai: old_path, language_code, legacy_kind, legacy_id, target_type, target
  target pagal target_type:
    product  -> prekės SKU arba `id:<pk>`
    category -> `import:<PS id_category>`, `id:<pk>` arba slug
    brand    -> slug arba `id:<pk>`
    cms      -> CMS puslapio slug
    path     -> FE kelias (pvz. /naujienos)

Numatytai pakeičia visus to paties --source (ir --shop) įrašus vienoje transakcijoje.
"""

from __future__ import annotations

import csv

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.models import Shop
from catalog.legacy_redirects import normalize_path, split_language
from catalog.models import Brand, Category, LegacyRedirect, Product

T = LegacyRedirect.TargetType


def _by_ref(model, ref: str, *, slug_field: str | None = "slug", code_field: str | None = None):
    if ref.startswith("id:") and ref[3:].isdigit():
        return model.objects.filter(pk=int(ref[3:])).values_list("pk", flat=True).first()
    if code_field and ref.startswith("import:"):
        return model.objects.filter(**{code_field: ref[7:]}).values_list("pk", flat=True).first()
    if slug_field:
        return model.objects.filter(**{slug_field: ref}).values_list("pk", flat=True).first()
    return None


class Command(BaseCommand):
    help = "Importuoja senų URL peradresavimus (LegacyRedirect) iš CSV."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument("--shop", default="", help="Shop code (tuščia = visiems shop'ams).")
        parser.add_argument("--source", default="prestashop")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--unresolved", default="", help="CSV failas nerastiems taikiniams.")

    def handle(self, *args, **opts):
        shop = None
        if opts["shop"]:
            shop = Shop.objects.filter(code=opts["shop"]).first()
            if shop is None:
                raise CommandError(f"Shop '{opts['shop']}' nerastas")

        products = dict(Product.objects.values_list("sku", "pk"))
        objs: dict[str, LegacyRedirect] = {}
        unresolved: list[dict] = []
        with open(opts["csv_path"], newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                raw_path = row.get("old_path", "") or ""
                kind = (row.get("legacy_kind") or "").strip()
                legacy_id = (row.get("legacy_id") or "").strip()
                lang = (row.get("language_code") or "").strip().lower()
                if not lang:
                    lang = split_language(normalize_path(raw_path.split("?", 1)[0]))[0]
                if "?" in raw_path:
                    # Query URL (index.php?id_product=…) randamas pagal legacy_kind/legacy_id;
                    # kelias – tik sintetinis unikalus raktas (tikras kelias niekada neturi „?“).
                    if not (kind and legacy_id):
                        unresolved.append({**row, "reason": "query_path"})
                        continue
                    old_path = f"?{kind}={legacy_id}" + (f"&lang={lang}" if lang else "")
                else:
                    old_path = normalize_path(raw_path)
                target_type = (row.get("target_type") or "").strip()
                ref = (row.get("target") or "").strip()
                if old_path == "/" or target_type not in T.values or not ref:
                    unresolved.append({**row, "reason": "invalid"})
                    continue
                obj = LegacyRedirect(
                    shop=shop,
                    source=opts["source"],
                    old_path=old_path,
                    language_code=lang,
                    legacy_kind=kind,
                    legacy_id=legacy_id,
                    target_type=target_type,
                )
                if target_type == T.PRODUCT:
                    obj.product_id = products.get(ref) or _by_ref(Product, ref, slug_field=None)
                    ok = obj.product_id is not None
                elif target_type == T.CATEGORY:
                    obj.category_id = _by_ref(Category, ref, code_field="import_code")
                    ok = obj.category_id is not None
                elif target_type == T.BRAND:
                    obj.brand_id = _by_ref(Brand, ref)
                    ok = obj.brand_id is not None
                elif target_type == T.CMS:
                    obj.target_slug = ref
                    ok = True
                else:
                    obj.target_path = ref if ref.startswith("/") else f"/{ref}"
                    ok = True
                if not ok:
                    unresolved.append({**row, "reason": "target_not_found"})
                    continue
                objs[old_path] = obj  # paskutinė eilutė laimi (dublikatai)

        if opts["unresolved"] and unresolved:
            with open(opts["unresolved"], "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=list(unresolved[0].keys()))
                w.writeheader()
                w.writerows(unresolved)

        by_type: dict[str, int] = {}
        for o in objs.values():
            by_type[o.target_type] = by_type.get(o.target_type, 0) + 1
        self.stdout.write(f"Importuojama: {len(objs)} {by_type}; nerasta/klaidingi: {len(unresolved)}")
        if opts["dry_run"]:
            self.stdout.write("Dry-run: DB nekeista.")
            return
        with transaction.atomic():
            deleted, _ = LegacyRedirect.objects.filter(source=opts["source"], shop=shop).delete()
            LegacyRedirect.objects.bulk_create(objs.values(), batch_size=2000)
        self.stdout.write(self.style.SUCCESS(f"Pašalinta {deleted}, sukurta {len(objs)}."))
