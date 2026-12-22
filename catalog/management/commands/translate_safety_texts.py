from django.core.management.base import BaseCommand, CommandError

from catalog.services.safety import (
    SafetyTranslationError,
    collect_source_texts,
    target_languages,
    translate_missing_safety_texts,
)


class Command(BaseCommand):
    help = "GPSR saugos tekstų (Product.additional_info) vertimas į aktyvių parduotuvių kalbas."

    def add_arguments(self, parser):
        parser.add_argument("--lang", action="append", dest="languages",
                            help="Kalba (galima kartoti). Numatyta – aktyvių parduotuvių kalbos be en.")
        parser.add_argument("--model", default=None)
        parser.add_argument("--limit", type=int, default=0, help="Daugiausia vertimų (testui).")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        langs = opts["languages"] or target_languages()
        self.stdout.write(f"Kalbos: {', '.join(langs) or '-'}; unikalių tekstų: {len(collect_source_texts())}")
        try:
            result = translate_missing_safety_texts(
                languages=langs, model=opts["model"], limit=opts["limit"], dry_run=opts["dry_run"],
            )
        except SafetyTranslationError as exc:
            raise CommandError(str(exc)) from exc
        verb = "Būtų išversta" if opts["dry_run"] else "Išversta"
        self.stdout.write(self.style.SUCCESS(f"{verb}: {result.translated}"))
        if result.failed:
            self.stdout.write(self.style.WARNING(f"Nepavyko ({len(result.failed)}): {', '.join(result.failed[:20])}"))
