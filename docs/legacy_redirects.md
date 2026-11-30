# Senų URL (PrestaShop) 301 peradresavimai

Modelis `catalog.LegacyRedirect`: senas kelias → objektas (prekė, kategorija, gamintojas,
CMS puslapis) arba laisvas FE kelias. Kadangi saugomas objektas, pasikeitus slug'ui
nuoroda vis tiek veda tiesiai į galutinį adresą (vienas 301 hop'as).

## API

`GET /api/v1/catalog/legacy-redirect?path=/en/1605615/slug&query=id_product=1`
→ `{"location": "/p/<slug>", "external": false, "target_type": "product"}` arba 404.

Paieška:
1. Tikslus normalizuotas kelias (be query, mažosiomis, be galinio `/`).
2. PS ID iš kelio: `/{id}/{slug}`, `/{id}-{slug}.html`, `/{kat}/{id}-{slug}.html` (prekės),
   `/{id}-{slug}` (kategorijos; papildomai `Category.import_code` = PS `id_category`).
   Kalbos prefiksas `/en|pl|lv|et|ru|de/` nuimamas.
3. Query: `id_product`, `id_category`, `id_manufacturer`.

Kalba/domenas: jei yra aktyvus `Shop` su `default_language_code` = senos nuorodos kalba,
grąžinamas absoliutus URL į jo `primary_domain`; kitaip – dabartinio shop'o kalba ir
santykinis kelias. Išjungta prekė → jos (aktyvi) kategorija → `/`.

FE (`bz_sveltefront`, `src/hooks.server.ts`) šį endpoint'ą kviečia tik kai puslapis grąžina 404.

## Importas

```bash
python manage.py import_legacy_redirects redirects.csv --shop baltijoszvynas --dry-run --unresolved unresolved.csv
python manage.py import_legacy_redirects redirects.csv --shop baltijoszvynas
```

CSV: `old_path, language_code, legacy_kind, legacy_id, target_type, target`
(`product` → SKU arba `id:<pk>`; `category` → `import:<PS id>`, `id:<pk>` arba slug;
`brand` → slug; `cms` → slug; `path` → FE kelias). Importas pakeičia visus to paties
`--source`/`--shop` įrašus vienoje transakcijoje (idempotentiškas). Admine – `hits`, `last_hit_at`.
