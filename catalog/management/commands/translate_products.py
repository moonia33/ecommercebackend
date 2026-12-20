"""Masinis prekių vertimas iš bazinės LT kalbos per OpenAI (pvz. senoms PrestaShop prekėms).

Pavyzdžiai:
  python manage.py translate_products --lang pl --source prestashop --dry-run
  python manage.py translate_products --lang pl --source prestashop --workers 6
  python manage.py translate_products --lang en --active-only --limit 50
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from catalog.models import Product, ProductTranslation
from catalog.services.translation import (
    SUPPORTED_TRANSLATE_LANGUAGES,
    TranslationConfigError,
    translate_product_to_languages,
)


class Command(BaseCommand):
    help = "Išverčia prekes iš LT į nurodytą kalbą (pl/en/lv/et/de) per OpenAI."

    def add_arguments(self, parser):
        parser.add_argument(
            "--lang",
            required=True,
            choices=sorted(SUPPORTED_TRANSLATE_LANGUAGES.keys()),
            help="Tikslinė kalba (pl, en, lv, et, de)",
        )
        parser.add_argument(
            "--source",
            default="",
            help="Filtruoti pagal Product.import_source (pvz. prestashop, normalyzer)",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help="Įtraukti ir neaktyvias prekes (numatytai tik is_active=True)",
        )
        parser.add_argument(
            "--overwrite",
            action="store_true",
            help="Perrašyti jau egzistuojančius vertimus",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Maksimalus verčiamų prekių skaičius (0 = be limito)",
        )
        parser.add_argument(
            "--workers",
            type=int,
            default=4,
            help="Lygiagrečių gijų skaičius (default: 4)",
        )
        parser.add_argument(
            "--model",
            default="",
            help="OpenAI modelis (default: settings.OPENAI_TRANSLATE_MODEL)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Tik parodyti kiekį ir pavyzdžius, nieko neversti",
        )

    def handle(self, *args, **opts):
        lang: str = opts["lang"]
        source: str = (opts["source"] or "").strip()
        overwrite: bool = bool(opts["overwrite"])
        limit: int = int(opts["limit"] or 0)
        workers: int = max(1, min(int(opts["workers"] or 4), 16))
        model: str = (opts["model"] or "").strip() or None
        dry_run: bool = bool(opts["dry_run"])

        qs = Product.objects.select_related("brand", "category").exclude(name="")
        if not opts["all"]:
            qs = qs.filter(is_active=True)
        if source:
            qs = qs.filter(import_source=source)
        if not overwrite:
            translated_ids = ProductTranslation.objects.filter(language_code=lang).exclude(name="").values_list(
                "product_id", flat=True
            )
            qs = qs.exclude(id__in=translated_ids)

        qs = qs.order_by("id")
        total = qs.count()
        if limit > 0:
            product_ids = list(qs.values_list("id", flat=True)[:limit])
        else:
            product_ids = list(qs.values_list("id", flat=True))

        self.stdout.write(
            f"Tikslas: lang={lang}, source={source or '*'}, overwrite={overwrite}, "
            f"rasta={total}, bus apdorota={len(product_ids)}"
        )
        if dry_run:
            for p in Product.objects.filter(id__in=product_ids[:10]).order_by("id"):
                self.stdout.write(f"  [dry-run] #{p.id} ({p.import_source}) {p.name[:90]}")
            return

        if not product_ids:
            self.stdout.write(self.style.SUCCESS("Nėra ką versti."))
            return

        ok = 0
        skipped = 0
        failed = 0

        def _work(pid: int) -> tuple[int, str, str]:
            close_old_connections()
            try:
                p = Product.objects.select_related("brand", "category").get(pk=pid)
                res = translate_product_to_languages(p, [lang], overwrite=overwrite, model=model)
                if res.translated:
                    return (pid, "ok", "")
                return (pid, "skip", "")
            except TranslationConfigError:
                raise
            except Exception as exc:
                return (pid, "err", str(exc))
            finally:
                close_old_connections()

        try:
            if workers == 1:
                for idx, pid in enumerate(product_ids, start=1):
                    p = Product.objects.select_related("brand", "category").get(pk=pid)
                    try:
                        res = translate_product_to_languages(p, [lang], overwrite=overwrite, model=model)
                        if res.translated:
                            ok += 1
                        else:
                            skipped += 1
                    except TranslationConfigError:
                        raise
                    except Exception as exc:
                        failed += 1
                        self.stderr.write(f"  Klaida #{pid}: {exc}")
                    if idx % 50 == 0 or idx == len(product_ids):
                        self.stdout.write(
                            f"Progresas: {idx}/{len(product_ids)} (ok={ok}, skip={skipped}, err={failed})"
                        )
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(_work, pid) for pid in product_ids]
                    for idx, fut in enumerate(as_completed(futures), start=1):
                        pid, status, err = fut.result()
                        if status == "ok":
                            ok += 1
                        elif status == "skip":
                            skipped += 1
                        else:
                            failed += 1
                            self.stderr.write(f"  Klaida #{pid}: {err}")
                        if idx % 50 == 0 or idx == len(product_ids):
                            self.stdout.write(
                                f"Progresas: {idx}/{len(product_ids)} (ok={ok}, skip={skipped}, err={failed})"
                            )
        except TranslationConfigError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(self.style.SUCCESS(f"Baigta: ok={ok}, skip={skipped}, err={failed}"))
