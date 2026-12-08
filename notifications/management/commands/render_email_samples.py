from pathlib import Path

from django.core.management.base import BaseCommand

from notifications.emails import EMAIL_LANGUAGES, EMAILS, render_sample


class Command(BaseCommand):
    help = "Sugeneruoja visų laiškų pavyzdžius (HTML + tekstas) visomis kalbomis peržiūrai."

    def add_arguments(self, parser):
        parser.add_argument("--out", default="email_samples")
        parser.add_argument("--key", action="append", default=[])
        parser.add_argument("--lang", action="append", default=[])

    def handle(self, *args, **opts):
        out = Path(opts["out"])
        out.mkdir(parents=True, exist_ok=True)
        keys = opts["key"] or list(EMAILS)
        langs = opts["lang"] or list(EMAIL_LANGUAGES)
        for key in keys:
            for lang in langs:
                r = render_sample(key, language_code=lang)
                (out / f"{key}.{lang}.html").write_text(r.body_html, encoding="utf-8")
                (out / f"{key}.{lang}.txt").write_text(f"Subject: {r.subject}\n\n{r.body_text}",
                                                       encoding="utf-8")
        self.stdout.write(f"{len(keys) * len(langs)} pavyzdžių → {out}")
