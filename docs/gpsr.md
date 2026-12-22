# GPSR – gamintojas, atsakingas asmuo ES, saugos informacija

Reglamentas (ES) 2023/988 (GPSR) 19 str.: parduodant internetu prekės puslapyje turi būti
gamintojo pavadinimas, pašto ir elektroninis adresas; jei gamintojas ne ES – atsakingo asmens ES
(importuotojo / įgaliotojo atstovo) duomenys; įspėjimai ir saugos informacija pirkėjo kalba.

## Modeliai (`catalog`)

| Kur | Laukai |
|---|---|
| `Brand` | `manufacturer_name` (tuščias → `name`), `manufacturer_address`, `manufacturer_country` (ISO2), `manufacturer_email`, `manufacturer_url`, `responsible_person` |
| `ResponsiblePerson` | `name`, `address`, `country_code` (tik ES), `email`, `phone`, `website`. Vienas asmuo – keli gamintojai |
| `Product.responsible_person` | Kitas atsakingas asmuo nei gamintojo (pvz. kitas importuotojas) |
| `Product.additional_info` | `{"gpsr": "...", "ingredients": "..."}` iš normalyzer'io, tiekėjo originalas (dažniausiai EN) |
| `SafetyTextTranslation` | `source_hash` (sha256 šaltinio teksto), `language_code`, `text`, `is_manual` |

Saugos tekstai tiekėjų kartojasi (1 115 prekių → 39 tekstai), todėl verčiama pagal teksto hash'ą,
ne pagal prekę. Pasikeitus tiekėjo tekstui, keičiasi hash'as ir tekstas verčiamas iš naujo.

## API: `GET /api/v1/catalog/products/{slug}` → `safety`

```json
"safety": {
  "manufacturer": {"name": "Fox International Group Ltd", "address": "...", "country_code": "GB",
                   "email": "", "phone": "", "url": "https://www.foxint.com"},
  "responsible_person": {"name": "...", "address": "...", "country_code": "LT", "email": "...", "phone": "", "url": ""},
  "notices": [{"kind": "gpsr", "text": "..."}, {"kind": "ingredients", "text": "..."}]
}
```

- `manufacturer` / `responsible_person` – `null`, jei nėra nei adreso, nei kontakto.
- Atsakingas asmuo: prekės, jei nėra – gamintojo.
- `notices[].text` – vertimas į `language_code`; jo nesant – originalas (EN): saugos įspėjimas
  svarbiau už kalbą.
- Visas `safety` – `null`, jei duomenų nėra.

## Vertimas

- Kalbos – aktyvių parduotuvių `ShopLanguage` be `en` (šaltinis). Įjungus naują kalbą, ji verčiama
  automatiškai.
- Po kiekvieno katalogo importo (ne dry-run) paleidžiamas `translate_safety_texts_task` – verčia tik
  trūkstamus. Modelis: `OPENAI_SAFETY_TRANSLATE_MODEL` (numatyta `gpt-4.1`).
- Rankiniu būdu: `manage.py translate_safety_texts [--lang lv] [--limit N] [--dry-run]`.
- Ranka pataisytas vertimas (`is_manual`) automatiškai neperrašomas.

## Ops API (ecommerceadmin)

| Endpoint | Paskirtis |
|---|---|
| `GET /ops/catalog/manufacturers?missing=true&q=` | Gamintojai pagal aktyvių prekių skaičių; `missing`: `address`, `contact`, `country`, `responsible_person` |
| `PATCH /ops/catalog/manufacturers/{id}` | Rekvizitai ir `responsible_person_id` |
| `GET/POST /ops/catalog/responsible-persons`, `PATCH/DELETE .../{id}` | Atsakingi asmenys ES |
| `GET /ops/catalog/safety-texts?missing=true` | Unikalūs saugos tekstai, prekių skaičius, vertimai, trūkstamos kalbos |
| `PATCH /ops/catalog/safety-texts/{source_hash}` | Rankinis vertimas (`is_manual`); tuščias tekstas ištrina |
| `POST /ops/catalog/safety-texts/translate` | Trūkstamų vertimų darbas fone |
| `PATCH /ops/catalog/products/{id}` `responsible_person_id` | Prekės atsakingas asmuo (null – gamintojo) |

Django admin: „Brand“ skiltis „Gamintojas (GPSR)“, „Atsakingi asmenys ES“, „Saugos tekstų vertimai“.
