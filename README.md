# Django Ecommerce Platform

Ilgalaikei plėtrai paruošta e-commerce platforma su multi-shop, daugiašaliu tiekimu, B2B/B2C kainodara ir API-first integracija su Svelte 5 frontend/admin UI.

## Dokumentacijos žemėlapis

- Projekto architektūra: `docs/project_overview.md`
- Frontend (Svelte 5) API instrukcija: `docs/frontend_svelte5_api_guide.md`
- Admin UI (Svelte 5) instrukcija: `docs/svelte5_admin_ui_guide.md`
- Ops Admin MVP specifikacija (vadybininkų panelė): `docs/ops_admin_mvp_spec.md`
- Ops Admin API dokumentacija: `docs/ops_admin_api.md`
- Užsakymų vykdymas (vykdymo dalys, maršrutai, darbo eilės): `docs/order_fulfillment.md`
- Užsakymai tiekėjams (PO), „Reikia užsakyti“, priėmimas: `docs/purchase_orders.md`
- Middleware importų kontraktas: `docs/middleware/integration_spec.md`
- Middleware job lifecycle: `docs/middleware/import_job_lifecycle.md`
- FE API v2 trumpa santrauka: `docs/api_v2_frontend_guidelines.md`
- Normalizerio importo formatas (katalogas, likučiai, sandėlio sąlygos): `docs/normalizer_integration.md`
- Prekių badge'ai (admin, taisyklės, importas, API, Typesense): `docs/badges.md`
- Enrichment (tekstas → feature'ai): `docs/enrichment.md`
- Paieška (Typesense): `docs/search.md`
- CMS: blogas, Tiptap JSON turinys, ops CRUD API, storefront `/patarimai`: `docs/blog_cms.md`
- Klientų laiškai (email-as-code, LT/LV/PL/EN, maketas, nustatymai): `docs/customer_emails.md`

## GitHub naudojimas (komandai)

- Branch modelis:
  - `main` - stabili bazė.
  - feature šakos - konkretūs darbai (`feature/*`, `fix/*`, `docs/*`).
- Pull request standartas:
  - aiškus `Summary`, `Scope`, `Test plan`.
  - migracijos ir breaking change pažymėjimas PR aprašyme.
- Prieš PR:
  - paleisti migracijas lokaliai;
  - patikrinti `manage.py check`;
  - patikrinti API docs (`/api/v1/docs`) ar schema korektiška.

Rekomenduojamas PR šablonas:

- `## Summary`
- `## Why`
- `## DB/Migrations`
- `## API impact`
- `## Test plan`
- `## Rollback plan`

## Greitas startas (Windows / PowerShell)

1. Aplinka:

- `python -m venv .venv`
- `.venv/Scripts/activate`
- `pip install -r requirements.txt`

2. Konfigūracija:

- nukopijuoti `.env.example` į `.env`
- užpildyti bent `SECRET_KEY`, `DATABASE_URL`

3. DB:

- `.venv/Scripts/python.exe manage.py migrate`
- `.venv/Scripts/python.exe manage.py createsuperuser`

4. Paleidimas:

- Web: `.venv/Scripts/python.exe manage.py runserver` (būtinai `.venv` interpretatorius — globalus Python neturi `celery` ir kitų dependencijų)
- Worker: `.venv/Scripts/python.exe -m celery -A config worker -l info`
- Beat (periodiniai task'ai iš DB): `.venv/Scripts/python.exe -m celery -A config beat -l info --scheduler django_celery_beat.schedulers:DatabaseScheduler`

Patikra:

- Admin: `http://127.0.0.1:8000/admin/`
- Health: `http://127.0.0.1:8000/api/v1/health`
- API docs: `http://127.0.0.1:8000/api/v1/docs`

## Techninis branduolys

- Framework: Django 5 + Django Ninja
- DB: PostgreSQL
- Auth: HttpOnly cookie (`access_token`, `refresh_token`) + OTP flow
- Shop tenancy: domain-based (`Host` -> `request.shop`)
- Katalogas: `Product`/`Variant` + `InventoryItem` offer modelis
- Checkout: cart -> preview -> confirm -> order/payment intent
- Carrier integracijos: DPD, Unisend
- Mokėjimai: bank transfer (payment provider integracija bus pridedama)

## Multi-shop ir i18n bazė

- Shop kontekstas sprendžiamas pagal domeną (`ShopResolverMiddleware`).
- Kalbų politika pagal default:
  - `lt`, `pl`, `en`
  - papildomos kalbos (pvz. `de`) įjungiamos per `SUPPORTED_LANGUAGE_CODES` (`.env`).
- Per-shop kalbų valdymas:
  - `ShopLanguage` yra kanoninis šaltinis, kurios kalbos aktyvios konkrečiam domenui;
  - vienai parduotuvei gali būti pažymėta viena `is_default` kalba;
  - `Shop.default_language_code` yra sinchronizuojamas su `ShopLanguage.is_default` ir admin'e rodomas kaip read-only;
  - migracija `api.0003_shoplanguage_cleanup_supported_languages` pašalina nebeleidžiamas kalbas (pvz. `lv`, `et`), kad duomenys atitiktų `SUPPORTED_LANGUAGE_CODES`.
- Kalbos pasirinkimo fallback:
  1. `?lang=...`
  2. `Accept-Language`
  3. `Shop.default_language_code`
  4. global `LANGUAGE_CODE`
- Vertimų modeliai:
  - katalogas: `CategoryTranslation`, `BrandTranslation`, `ProductTranslation`,
    `FeatureTranslation`, `FeatureValueTranslation`, `OptionTypeTranslation`, `OptionValueTranslation`
  - CMS/home/shipping: visi `*Translation` modeliai naudoja tą pačią kalbų normalizavimo logiką ir fallback grandinę API lygyje.
- Feature flag:
  - `SHOP_CONTEXT_ENABLED=true` rekomenduojama visose ne-legacy aplinkose.
  - `SHOP_CONTEXT_STRICT=true` įjungia griežtą režimą: jei host neatitinka jokio shop domeno, API nebefallbackina į default shop.

## 3 etapų ilgalaikis planas (LTS)

### Etapas 1: kritinis multisite izolavimas

Tikslas: panaikinti cross-shop duomenų nutekėjimo riziką.

- `cms` ir `homebuilder` įvesti `shop` dimensiją ir filtravimą.
- `cart` padaryti shop-aware.
- `orders` skaitymą ir confirm idempotency filtruoti per shop.
- domain mapping griežtinimas (exact match, ne `icontains`).

Rezultatas: funkcinė multisite izoliacija pagal domeną.

### Etapas 2: bounded context refaktorizacija

Tikslas: mažinti `catalog` monolitą, didinti aiškumą.

- išskaidymas į aiškius modulius/apps:
  - `catalog_core`
  - `inventory`
  - `catalog_content`
  - `catalog_enrichment`
- API ir admin sluoksnių atskyrimas per use-case servisus.

Rezultatas: lengvesnis onbordingas, mažesnė regresijų rizika.

### Etapas 3: operacinis hardening ir scale

Tikslas: enterprise lygio stabilumas.

- observability: import/job/order/payment/shipping metrikos.
- aiškus policy režimas (`strict` vs `fallback`) mokėjimams/pristatymams.
- asinchroniniai ingest/sync job'ai (media, carrier statusai, bankai).

Rezultatas: nuspėjamas release ciklas ir mažesnė eksploatavimo kaina.

## Frontend ir admin UI nuorodos

- Svelte 5 storefront instrukcija: `docs/frontend_svelte5_api_guide.md`
- Svelte 5 admin panelės instrukcija: `docs/svelte5_admin_ui_guide.md`

## Katalogo importai

- `.venv\Scripts\python.exe manage.py import_catalog <failas.json> [--dry-run] [--no-apply]` — normalizuotas katalogas
- `.venv\Scripts\python.exe manage.py import_stock <failas.json> [--warehouse <code>] [--dry-run]` — likučiai
- Ops API: `POST /api/v1/ops/imports/catalog`, `POST /api/v1/ops/imports/stock`, `GET /api/v1/ops/imports/runs*`
- Formato spec normalizeriui: `docs/normalizer_integration.md`

## Middleware dokumentacija

- kontraktas: `docs/middleware/integration_spec.md`
- lifecycle: `docs/middleware/import_job_lifecycle.md`
