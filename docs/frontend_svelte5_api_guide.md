# Svelte 5 Frontend API instrukcija

## Paskirtis

Šis dokumentas yra pilnas Svelte 5 storefront integracijos kontraktas su Django API.

## 1. Bazinis API kontraktas

- Bazinis prefiksas: `/api/v1`
- Dokumentacija:
  - Swagger: `/api/v1/docs`
  - OpenAPI: `/api/v1/openapi.json`
- Locale URL segmente nenaudojamas:
  - nenaudoti `/api/v1/lt/...`
  - naudoti `/api/v1/...` + `Accept-Language` arba `?lang=lt`
- Ops (vadybininkų) API kontraktas aprašytas atskirai: `docs/ops_admin_api.md`

### Palaikomų kalbų politika

- Numatyta kalbų bazė: `lt`, `pl`, `en`.
- Papildomos kalbos (pvz. `de`) gali būti įjungiamos backend konfigūracijoje (`SUPPORTED_LANGUAGE_CODES`).
- Kiekvienas shop gali turėti savo aktyvių kalbų sąrašą (`ShopLanguage`), todėl FE turi remtis realiu domeno atsaku.
- `ShopLanguage` yra vienintelis šaltinis shop kalboms; `Shop.default_language_code` yra išvestinis default indikatorius.
- Keičiant `SUPPORTED_LANGUAGE_CODES`, backend migracija pašalina nebeleidžiamus kodus (`lv/et` ir pan.), todėl FE neturi hardcodinti kalbų sąrašo.
- `slug` laukai gali būti lokalizuoti, todėl perjungus kalbą URL gali pasikeisti.

## 2. Techniniai Svelte 5 nustatymai

### Request helper

Visiems request naudoti vieną wrapper su:

- `credentials: 'include'`
- `headers.Accept: 'application/json'`
- `headers.Accept-Language: currentLocale`

Privaloma:

- nenaudoti mix tarp `localhost` ir `127.0.0.1`, nes cookies gali nesidalinti.

## 3. Auth kontraktas

### Pagrindiniai endpointai

- `POST /api/v1/auth/register`
- `POST /api/v1/auth/login`
- `POST /api/v1/auth/refresh`
- `POST /api/v1/auth/logout`
- `GET /api/v1/auth/me`
- `PATCH /api/v1/auth/me`

### OTP srautas

- `POST /api/v1/auth/otp/request`
- `POST /api/v1/auth/otp/verify`

### Frontend taisyklės

- tokenų nelaikyti localStorage;
- remtis HttpOnly cookies;
- `401` atveju vieną kartą bandyti `refresh`, po nesėkmės logout + redirect į login.

## 4. Katalogas

### Endpointai

- `GET /api/v1/catalog/categories`
- `GET /api/v1/catalog/brands`
- `GET /api/v1/catalog/products`
- `GET /api/v1/catalog/products/{slug}`
- `GET /api/v1/catalog/recently-viewed`

### `products` query parametrai

- `country_code` (privalomas, pvz. `LT`)
- `channel` (`normal` arba `outlet`)
- `q`
- `category_slug`
- `brand_slug`
- `page`
- `page_size`

Pastaba:

- `category_slug` ir `brand_slug` priima tiek bazinius, tiek lokalizuotus slug.

### `q` paieška (Typesense)

Kai `TYPESENSE_API_KEY` sukonfigūruota, `q` eina per Typesense:

- typo tolerance (`num_typos=2`), `infix` fallback (SKU/modelio kodo fragmentai, pvz. `5500` → `SLA-5500`)
- LT diakritikų tolerancija (`locale=lt` + normalizuotas `search_text` — `meskere` randa `meškerė`)
- svoriniai laukai: `name` > `sku` > `search_text` (brand/kategorija/feature'ai/aprašymas)
- `sort` mapping: `price`/`-price`/`created`/`-created` sortinami engine'e; kiti sort'ai — ORM'e ant hit'ų
- jei Typesense nepasiekiamas — automatinis fallback į `icontains` (tas pats kontraktas)
- index'as atnaujinamas realiu laiku per Celery signals'us; `manage.py reindex_products` — pilnas rebuild'as

Admin valdoma (sync į Typesense automatiškai + nightly 04:45):

- **Search synonyms** — žodžių grupės (`meškerė, spiningas`) arba one-way (`root`)
- **Search overrides** — pin'uotos/paslėptos prekės per užklausą (`query` + `exact`/`contains`, `*` = visoms); `starts_at`/`ends_at` — akcijų langai (akcijos prekė "iškelta" tik galiojimo metu)

### Kainų interpretacija

- kainos gaunamos kaip `Money` breakdown (`net`, `vat`, `gross`);
- UI turi rodyti `gross` galutiniam vartotojui;
- jei yra nuolaida:
  - rodyti `price` kaip aktyvią,
  - `compare_at_price` kaip perbrauktą.

### Variantų nuotraukos

`ProductDetailOut.images[]` yra **bendra galerija** (`ProductImage.variants` tuščias).
`variants[].images[]` — nuotraukos priskirtos konkrečiam variantui (kai jos skiriasi, pvz. skirtingos spalvos).

Atvaizdavimo taisyklė:

- variantas **nepasirinktas** arba variantas neturi savų nuotraukų → rodyti `images[]`;
- variantas **pasirinktas ir turi `images[]`** → rodyti jo nuotraukas (gali būti kelios);
- varianto `images[]` yra papildomos prie bendrų — jei dizainas nori visų nuotraukų, naudok `variant.images + product.images` su `sort_order`.

### Produkto video

`ProductDetailOut.videos[]` — išorinės video nuorodos (pvz. YouTube):

- `url` — embed'uojama nuoroda;
- `video_type` — `product` | `instructional` | `tutorial`;
- `language_code` — video kalba ("" = universali visoms kalboms);
- `sort_order` — rūšiavimas.

Backend jau filtruoja: `videos[]` grąžina tik `language_code == ""` arba sutampančią su request kalba — FE papildomo filtravimo nereikia. Rodoma PDP galerijos/modal zonoje, paprastai kaip tab'as šalia nuotraukų.

### Gamintojas ir saugos informacija (GPSR)

`ProductDetailOut.safety` (`null`, jei duomenų nėra): `manufacturer`, `responsible_person`
(`name`, `address`, `country_code`, `email`, `phone`, `url`; bet kuris gali būti `null`) ir
`notices[]` (`kind`: `gpsr` | `ingredients`, `text` – vertimas į request kalbą, jo nesant
originalas). Plačiau: `docs/gpsr.md`.

### Rekomendacijos

Visi endpoint'ai grąžina `ProductListOut[]` — tą pačią produkto kortelę kaip katalogas.

- `GET /api/v1/recommendations/products/{slug}?kind=cross_sell` — PDP blokai:
  - `kind=cross_sell` — „pirkėjai taip pat pirko" (rankinės reliacijos → co-purchase → feature/kategorija fallback)
  - `kind=similar` — „panašios prekės" (tas pats produkto group + bendri feature'ai)
  - `kind=accessory` — priedai
  - `kind=upsell` — brangesnės alternatyvos
- `GET /api/v1/recommendations/cart?kind=cross_sell` — krepšelio cross-sell; krepšelyje esančios prekės automatiškai išmetamos. Tuščiam krepšeliui grąžina populiariausias.
- `GET /api/v1/recommendations/for-you` — „Rekomenduojama Jums"; naudoja user/visitor peržiūrėtas ir pirktas prekes (auth cookie arba `vid` visitor cookie; anonimui be istorijos — populiariausios).
- `GET /api/v1/recommendations/post-purchase/{order_id}?kind=accessory` — order confirmation ir post-purchase email; reikalauja orderio savininko auth (`401`/`404`).

Bendri parametrai: `country_code` (default `LT`), `channel` (`normal`/`outlet`), `limit` (max 24). Visos rekomendacijos rodo tik in-stock prekes dabartiniame shop kontekste.

#### Rekomendacijų tracking'as (impressions/clicks)

`POST /api/v1/analytics/rec-events` — siunčia rekomendacijų rodymų ir paspaudimų įvykius (reikalingas `analytics` cookie consent). Batch'as — iki 10 event'ų per request'ą:

```json
{"events": [
  {"name": "recommendation_impression", "kind": "cross_sell",
   "placement": "pdp", "seed": "slug-prekes", "nonce": "unik-1",
   "items": [{"product_id": 11, "position": 0}, {"product_id": 12, "position": 1}]},
  {"name": "recommendation_click", "kind": "cross_sell",
   "placement": "pdp", "product_id": 12, "position": 1, "nonce": "unik-2"}
]}
```

- `impression` — **vienas event'as per sąrašą** su `items` (max 24) — siųsti kai blokas realiai matomas (IntersectionObserver), ne vieną kartą per prekę.
- `click` — per paspaudimą, su `product_id` ir `position`.
- `nonce` — kliento generuojamas unikalus ID per įvykį: deduplikuoja FE double-fire (StrictMode, remount). Tas pats nonce → įrašomas vieną kartą.
- `placement` — laisvas tekstas iki 32 simbolių (`pdp`, `cart`, `home`, `order-confirm`...), `kind` — rekomendacijų tipas, `seed` — PDP slug arba tuščia.
- Rate limit: 240 request'ų/IP/val.; viršijus — `429`.

## 5. Checkout srautas (privalomas)

### Cart

- `GET /api/v1/checkout/cart?country_code=LT`
- `POST /api/v1/checkout/cart/items?country_code=LT`
- `PATCH /api/v1/checkout/cart/items/{item_id}?country_code=LT`
- `DELETE /api/v1/checkout/cart/items/{item_id}?country_code=LT`

`offer_id`:

- jei pateikiamas, backend deda konkretų offer;
- jei nepateikiamas, backend parenka geriausią prieinamą.

### Shipping / payment pasirinkimai

- `GET /api/v1/shipping/countries`
- `GET /api/v1/checkout/shipping-methods?country_code=LT`
- `GET /api/v1/checkout/payment-methods?country_code=LT&shipping_method=<code>`
- `GET /api/v1/checkout/payment-options?country_code=LT&shipping_method=<code>`

`shipping_method` param filtruoja mokėjimo būdus, kurie priklauso nuo
pristatymo būdo (pvz. `cod` — mokėjimas atsiimant — rodomas tik LT
kurjeriui ir `store_pickup`, paštomatams paslėptas). FE turėtų kviesti
payment-options **dar kartą** pasikeitus shipping metodui.

`checkout/shipping-methods` grąžina tik būdus, į kuriuos telpa krepšelis:
`ShippingMethod.max_weight_g` (visas krepšelis) ir `max_length_cm`/`max_width_cm`/`max_height_cm`
(kiekviena prekė bet kuria kryptimi + bendras tūris); 0 = neribojama. Prekės su nežinomu
svoriu/matmenimis leidžiamos, jei `allow_unknown_size`. `checkout/preview` netelpančiam būdui
grąžina 400 su priežastimi. `dpd_locker` numatytai – 30 kg.

Nemokamas pristatymas – `ShopShippingMethodPolicy.free_over_gross` (prekių suma su PVM po
nuolaidų, parduotuvės valiuta), atskirai kiekvienam būdui. Atsakyme `free_over_gross`
(`null` – nėra), pasiekus slenkstį `price` = 0; `checkout/preview` – `free_shipping: true`.

### Checkout preview/confirm

- `POST /api/v1/checkout/checkout/preview`
- `POST /api/v1/checkout/checkout/confirm`

Jei shipping metodas reikalauja pickup:

- `pickup_point_id` privalomas.

Idempotency:

- `checkout/confirm` siųsti su `Idempotency-Key` header.

### Siuntimas kartu / atskirai (BZ-43)

Fizinės prekės skirstomos į grupes pagal sandėlį: `local` (savas / centrinis
sandėlis) ir `remote` (tiekėjų sandėliai). Dovanų kortelės į grupes nepatenka.

- `GET /checkout/cart` ir `POST /checkout/preview` grąžina
  `shipping_groups: [{key, item_ids, delivery_window, shipping}]` ir
  `split_available`. Grupės terminas – vėliausias jos prekių terminas.
- `split_available=true`, kai yra abi grupės ir nuotolinės prekės atvyks
  vėliau. Tada checkout'e rodyti pasirinkimą:
  - `together` (numatytasis) – viena siunta, terminas = vėliausias
    (`delivery_window`), viena pristatymo kaina;
  - `split` – kiekviena grupė atskira siunta su savo terminu ir pilna
    pristatymo kaina (`shipping_groups[].shipping`).
- `shipping_preference` siųsti į `preview` ir `confirm` (tą pačią reikšmę).
  Jei split negalimas, BE grąžina `shipping_preference="together"`.
- Nemokamo pristatymo riba (`ShippingRate.free_over_gross_eur`, prekių suma
  su PVM, prieš kuponą): `together` – siunta nemokama; `split` – viena siunta
  nemokama (pirmoji, `local`), kita mokama.
- `split` atveju COD nesiūlomas: `payment-options` / `payment-methods`
  kviesti su `&shipping_preference=split`; `confirm` su `cod` → 400.
- Preview taip pat grąžina `shipments_count` ir `charged_parcels`.
- Užsakymo detalė (`GET /checkout/orders/{id}`): `shipping_preference`,
  `shipping_groups: [{key, line_ids, delivery_window, shipping}]`.

### Online mokėjimas (Montonio)

`payment_method` reikšmės `checkout/confirm` payload'e:

- `bank_transfer` — pavedimas ranka; `payment_instructions` laukai grąžinami;
- `montonio` — Montonio Stargate redirect flow (kai sukonfigūruota backend'e);
- `cod` — mokėjimas atsiimant (LT kurjeris / `store_pickup`). Intent lieka
  `pending` — klientas moka pristatymo metu; `payment_instructions`
  grąžinami. COD užsakymas **niekada nebaigia** rezervacijos galiojimo;
- `inbank` — Inbank lizingas (e-POS redirect, LT). Reikalauja
  `INBANK_*` env konfigūracijos; atsakyme `redirect_url` → e-POS.
  Būsenas gauna `payment_status` webhook'e (server-to-server callback).

### Inbank lizingo skaičiuoklė

`GET /api/v1/payments/inbank/calculation?amount=<gross>[&period=<mėn>]`

**Vieša** (be prisijungimo) – naudojama PDP („nuo X €/mėn“) ir checkout'e.
Atsakymai cache'inami 6 h pagal (suma, terminas), limitas 120 užklausų / 10 min
vienam IP (429). `period` neprivalomas: numatytas – produkto `default_period`
(24); netinkamas terminas pritraukiamas prie artimiausio leidžiamo.
Suma už Inbank ribų (dabar 100–10 000 €) → **422** – FE tada bloko nerodo.

Atsakymas: `monthly_payment`, `period`, `interest_rate_annual`,
`credit_cost_rate_annual`, `total_cost`, `total_cost_of_credit`,
`down_payment_minimum_amount`, `min_amount`, `max_amount`, `allowed_periods`,
`representative_example` { `amount`, `period`, `interest_rate_annual_pct`,
`apr_pct` (BVKKMN), `contract_fee`, `admin_fee_monthly`, `admin_fee_pct`,
`total_repayable`, `monthly_payment`, `currency` } – reprezentatyvus pavyzdys
vartojimo kredito reklamai (procentai jau ×100).

`payment-options` inbank opcijoje: `payload.calculator_url`,
`inbank_product_code`, `min_amount`, `max_amount`, `allowed_periods`,
`min_period`, `max_period`, `default_period`.

Montonio flow'as:

1. `checkout/confirm` su `payment_method="montonio"` → atsakymo `redirect_url` yra Montonio `paymentUrl` (`payment_provider="montonio"`, `payment_status="redirected"`).
2. FE daro `window.location.href = redirect_url` — klientas apmoka Montonio gateway'je (bank link / card).
3. Klientas grįžta į `MONTONIO_RETURN_URL` (FE route) su `?order-token=...` — **netikėti** šio statuso kaip galutinio (patikimą rezultatą rodo `GET /checkout/orders/{id}` — `payment_status`).
4. Backend'as gauna webhook'ą → `order.status="paid"`, `payment_status="succeeded"`.
5. FE success puslapyje pollinti `GET /checkout/orders/{order_id}` kol `status === "paid"` (webhook'as gali užtrukti sekundes).

Inbank flow'as (identiškas struktūrai):

1. `checkout/confirm` su `payment_method="inbank"` → `redirect_url` yra Inbank e-POS nuoroda (`payment_provider="inbank"`, `payment_status="redirected"`).
2. FE redirect'ina klientą — jis užpildo lizingo paraišką Inbank aplinkoje.
3. Inbank grąžina klientą į BE `INBANK_RETURN_URL` = `/api/v1/payments/inbank/return` (atšaukus – `/inbank/cancel`). BE patikrina HMAC ir 302 nukreipia į `INBANK_STOREFRONT_RETURN_URL?session_uuid=<uuid>` (atšaukus `&cancelled=1`); FE užsakymą randa per `GET /checkout/orders/lookup?session_uuid=` — **netikėti** naršyklės rezultato.
4. Backend'as gauna server-to-server callback'ą (`INBANK_CALLBACK_URL` → `/api/v1/payments/inbank/callback`, HMAC-SHA512 patvirtintas). Prieš `completed` BE dar kartą nuskaito sesiją iš Inbank (būsena ir suma turi sutapti) ir išsaugo `credit_contract_uuid`. `completed` → `status="paid"`; `declined`/`failed`/`expired` → `failed`; `cancelled` → `cancelled`. Ops grąžinimas (`POST /ops/payments/{id}/refund`) Inbank mokėjimui pirmiausia atšaukia kredito sutartį (`contracts/{uuid}/cancel`); nepavykus – 502, užsakymas nekeičiamas.
5. FE poll'ina `GET /checkout/orders/{order_id}` kol `status === "paid"` — kreditavimas gali užtrukti ilgiau nei Montonio.

## 6. Užsakymai

- `GET /api/v1/checkout/orders`
- `GET /api/v1/checkout/orders/{order_id}`
- `GET /api/v1/checkout/statuses` — visų būsenų enum'ai su lokalizuotais labeliais (filter'iams/status badge'iams)

UI laukams svarbu:

- `payment_status` + `payment_status_label`, `payment_provider` + `payment_provider_label`
- `status` + `status_label` (užsakymo)
- `delivery_status` + `delivery_status_label`, `carrier_code`, `tracking_number`
- `payment_instructions` (bank transfer atvejis)

Būsenų atvaizdavimas:

- `*_label` laukai jau **lokalizuoti** pagal request kalbą (`?lang=` / `Accept-Language` / shop default) — FE juos gali rodyti tiesiogiai, nereikia savų vertimų.
- `*_status`/`*_mode` laukai yra stabilūs mašininiai kodai — juos naudokite logikai (pvz. `delivery_status === 'in_transit'`), ne UI tekstui.
- `GET /checkout/statuses` grąžina `{domain: [{code, label}]}` visoms domenams: `order_status`, `delivery_status`, `fulfillment_mode`, `supplier_reservation_status`, `payment_status`, `payment_provider` — naudinga filtrų dropdown'ams.
- Šaltinis tiesai: `checkout/statuses.py` — naujoms būsenoms label'iai pridedami ten.

`delivery_status` kodai (vieningi visiems vežėjams — DPD/Unisend raw statusai map'inami backend'e):

| Kodas | LT label'as | Pastabos |
|---|---|---|
| `pending` | Ruošiama | pradinis |
| `awaiting_stock` | Laukiama prekės iš nuotolinio sandėlio | dropship/supplier line'ai |
| `packing` | Perduota pakavimui | |
| `packed` | Supakuota, laukiama paėmimo | nustatomas ir sugeneravus lipduką |
| `picked_up` | Siunta paimta | vežėjas paėmė siuntą |
| `in_transit` | Siunta kelyje | terminalai, line-haul, kurjerio skenai |
| `at_pickup_point` | Pristatyta į paštomatą | galima atsiimti |
| `delivered` | Pristatyta | kurjeris; paštomatams label'as tampa „Atsiimta iš paštomato“ |
| `returning` | Grąžinama siuntėjui | return-to-sender srautas |
| `returned` | Siunta grąžinta siuntėjui | |
| `cancelled` / `error` | Atšaukta / Klaida | |

- `Order.delivered_at` (ISO datetime) nustatomas kai `delivery_status → delivered` — klientas realiai atsiėmė (kurjeris, paštomato atsiėmimas, parduotuvė). Return window ir sąskaita skaičiuojami nuo šio momento.
- Paštomato užsakymams (`shipping_method` su `pickup`/`locker`) `delivered` label'as API'e automatiškai rodomas kaip „Atsiimta iš paštomato“ — machine kodas lieka `delivered`.

### Kliento užsakymo sekimas (BZ-37)

`OrderOut` (sąraše ir detalėje) turi klientui skirtus laukus. Tiekėjų pavadinimai nerodomi.

- `customer_stage` + `customer_stage_label`: `accepted` → `paid` → `preparing` /
  `ordered_from_partner` → `in_warehouse` → `partially_shipped` / `shipped` →
  `at_pickup_point` → `delivered` (`cancelled`). Etapų label'iai – `checkout/statuses.py` domenas `customer_stage`.
- `progress`: `items_total`, `items_ready` (jau mūsų sandėlyje arba išsiųsta), `items_shipped`.
- `timeline`: `[{code, label, done, at}]` – laiko juosta; `ordered_from_partner` ir `in_warehouse`
  žingsniai būna tik kai yra prekių iš partnerio.
- `shipments`: `[{id, status, status_label, source, source_label, carrier, tracking_number,
  pickup_point_name, dispatched_at, items: [{name, qty}]}]` – tik supakuotos / išvykusios siuntos.
  `source`: `own` („Iš mūsų sandėlio“) arba `partner` („Iš partnerio sandėlio“).
- `delayed` + `eta_date`: vėluojant – nauja numatoma data (gali būti tuščia).

Laiškai klientui (DB šablonai, `checkout 0050` seed'ina lt/en/pl/lv/et):

| Raktas | Kada | Kontekstas |
|---|---|---|
| `order_shipped` | siunta pirmą kartą išvyksta (kiekvienai siuntai) | `tracking_number`, `carrier`, `items`, `is_partial`, `order_url` |
| `order_arrived` | siunta paštomate (`at_pickup_point = true`) arba pristatyta kurjeriu | `tracking_number`, `pickup_point_name` |
| `order_delayed` | vieną kartą: partnerio data + `CUSTOMER_DELAY_SHIPPING_DAYS` (2) vėlesnė nei pažadėta arba pažadėta data artėja, o prekių nėra (kasdien 9:00) | `eta_date` |

Kiekvienas laiškas siunčiamas vieną kartą (`Shipment.dispatched_at` / `arrived_at`,
`Order.delay_notified_at`) ir įrašomas į užsakymo įvykius (`customer_email`).

## Sąskaitos faktūros

Pereitus `delivery_status → delivered` backend'as automatiškai išrašo sąskaitą (serija per shop'ą: `SF-<metai>-NNNN`), sugeneruoja PDF ir išsiunčia el. paštu. Kredito sąskaitos (`KRF-*`) — grąžinimams.

- `OrderOut.delivered_at` — pristatymo/atsiėmimo timestamp.
- `OrderOut.invoice_number` — išrašytos sąskaitos numeris (`""` kol neišrašyta).
- `OrderOut.invoices: [{id, number, issue_date, shipment_id}]` — visos išrašytos
  pardavimo sąskaitos. Siunčiant atskirai (`shipping_preference=split`) sąskaita
  išrašoma kiekvienai siuntai, kai ji įteikiama (`shipment_id`), todėl jų gali
  būti kelios; grąžinimo terminas skaičiuojamas nuo tos siuntos įteikimo.
- `GET /checkout/orders/{id}/invoice?invoice_id=` — PDF atsisiuntimas (autentifikuota, tik savo užsakymas). Be `invoice_id` – naujausia. Rodyti po mygtuką kiekvienai `invoices` sąskaitai.
- Dovanų kortelės sąskaitoje nerodomos (tai mokėjimo priemonė). Užsakymas vien iš dovanų kortelių sąskaitos negauna. Vietoj jos po apmokėjimo išrašomas **dovanų kortelių priėmimo–perdavimo aktas** (`PPA-<metai>-NNNN`), jis išsiunčiamas pirkėjui ir buhalterijai.
- `OrderOut.gift_card_act_number` — akto numeris (`""` kol neišrašytas arba užsakyme nėra kortelių).
- `GET /checkout/orders/{id}/gift-card-act` — akto PDF (autentifikuota, tik savo užsakymas). Rodyti mygtuką, kai `gift_card_act_number` netuščias.

## 7. DPD / Unisend pickup sąrašai

- DPD: `GET /api/v1/dpd/lockers?...`
- Unisend: `GET /api/v1/unisend/terminals?...`

UI rekomendacija:

- pickup component turi būti atskiras nuo checkout form,
- selected `pickup_point_id` laikyti checkout state.

## 8. Klaidos ir jų tvarkymas

Bendros taisyklės:

- `400` - validacijos klaida, rodyti field-level jei įmanoma;
- `401` - auth sesija pasibaigusi, bandyti refresh;
- `403` - nėra teisių;
- `404` - objektas nerastas arba blogas route;
- `409` - konfliktas (pvz. pasenę consent duomenys).

## 9. Vertimų laukų naudojimo taisyklės FE pusėje

Katalogo objektuose laikykite skirtį tarp:

- **stabilių identifikatorių**: `id`, `code`, canonical `value`
- **lokalizuotų atvaizdavimo laukų**: `name`, `label`, `value_label`, lokalizuotas `slug`

Praktika:

- filtrų request'ams naudokite stabilius kodus/reikšmes;
- UI rodykite lokalizuotus tekstinius laukus.

## 10. Svelte 5 architektūrinės rekomendacijos

- turėti atskirus sluoksnius:
  - `lib/api/client.ts` - HTTP klientas;
  - `lib/api/services/*.ts` - endpoint funkcijos;
  - `lib/stores/*.svelte.ts` - state modelis;
  - `routes/*` - tik UI kompozicija.
- idempotency, retry ir toast logika laikyti service sluoksnyje, ne komponentuose.

## 11. Go-live checklist frontend komandai

- visi request su `credentials: 'include'`;
- nėra locale URL segmente;
- checkout confirm siunčia `Idempotency-Key`;
- pickup privalomumas įgyvendintas;
- klaidų žemėlapis (`400/401/403/404/409`) apdorotas;
- e2e testai: guest cart, login cart merge, confirm, payment callback, order detail.
