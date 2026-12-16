# Įvykiai į Plunk (marketingo automatizacijos)

Marketingo laiškai ir automatizacijos siunčiami per Plunk (Amazon SES, domenas
`info.baltijoszvynas.lt`), ne per Stalwart. Backend tik siunčia įvykius
(`POST /v1/track`); workflow'ai, šablonai ir laikai konfigūruojami Plunk'e.
Įvykių vardai ir `data` laukai sutampa su `prestashop-plunk` moduliu, todėl tie
patys workflow'ai veikia abiem parduotuvėms (skiriasi `shopCode`).

## Veikimas

- Kodas: `notifications/plunk.py`, outbox modelis `PlunkEvent` (Django admine
  „Plunk events“).
- Pirkėjo užklausa tik įrašo `PlunkEvent` po sėkmingo commit'o. Klaida niekada
  neperduodama pirkėjui.
- `notifications.flush_plunk_events` (django-celery-beat, kas minutę) siunčia iki
  100 įvykių su `Idempotency-Key` = įvykio UUID.
- 2xx/409 → `sent`; tinklo klaida, 429, 5xx → pakartojama (2, 4, 8 … iki 360 min.,
  12 kartų); kitos 4xx → `failed`.
- `dedupe_key`: užsakymo įvykis vieną kartą (`order:<id>:paid`), registracija
  (`customer:<id>:registered`).
- `collapse_key`: laukiantis krepšelio įvykis perrašomas naujausiu (`cart:<id>`).

## Įvykiai

| Įvykis | Kada | `subscribed` |
|---|---|---|
| `newsletter.subscribed` | prenumerata (be DOI) | `true` |
| `newsletter.signup_requested` | prenumerata, kai įjungtas DOI (`double_optin`) | `false`* |
| `newsletter.unsubscribed` | atsisakymas (`/newsletter/unsubscribe`, paskyroje) | `false` |
| `customer.registered` | registracija arba pirmas OTP prisijungimas | – |
| `cart.updated` | prisijungęs pirkėjas keičia krepšelį | – |
| `order.placed` | užsakymas sukurtas (`cartItemsCount=0`) | – |
| `order.paid` | apmokėta | – |
| `order.shipped` | pirma siunta išsiųsta | – |
| `order.delivered` | siunta pristatyta | – |
| `order.cancelled` | atšaukta | – |
| `order.refunded` | grąžinti visi pinigai | – |

\* Jei kontaktas Plunk'e jau prenumeruoja, `subscribed` nesiunčiamas, kad
pakartotinė registracija neatšauktų patvirtintos prenumeratos (reikia
projekto `secret_key`).

Svečio krepšelis nesiunčiamas, nes el. pašto adresas nežinomas.

### Duomenys

Visi įvykiai: `locale` (`lt`/`lv`/`pl`/`en`), `shopCode`; jei žinomas pirkėjas –
`customerId`, `firstName`, `lastName`.

- Krepšelis: `cartItemsCount`, `cartTotal`, `cartUpdatedAt` ir nepersistentinis
  `cart` (`items[]` su `sku`, `name`, `image`, `price`, `quantity`, `url`;
  `restoreUrl`).
- Užsakymas: kontakto agregatai (`ordersCount`, `totalSpent`, `aov`,
  `firstOrderAt`, `lastOrderAt`, `lastOrderValue`, `lastOrderStatus`,
  `isCustomer`, `purchasedCategories`, `purchasedBrands`) ir nepersistentinis
  `order` (`id`, `total`, `items[]`, `couponCode`, `payment`, `isFirstOrder`,
  `url`, `trackingNumber`).

Nuorodos sudaromos pagal užsakymo/užklausos kalbos domeną (`STOREFRONT_URLS`).

## Konfigūracija

Kiekviena parduotuvė (kalba/domenas: `lt`, `pl`, `lv`, `en`) turi atskirą Plunk
projektą: savo kontaktus, siuntėją, nuorodų domeną, workflow'us ir šablonus.
Projektas nustatomas admine **Shop → Plunk config** (`ShopPlunkConfig`):

| Laukas | Pvz. | Paskirtis |
|---|---|---|
| `is_active` | ✓ | išjungus parduotuvės įvykiai nesiunčiami |
| `api_url` | `https://api.mk.tvparkas.lt` | tuščias – `PLUNK_API_URL` |
| `public_key` | `pk_…` | `/v1/track` |
| `secret_key` | `sk_…` | tik DOI apsaugai |
| `double_optin` | ✓ | prenumeratai reikia patvirtinimo |
| `consent_source` | `website_signup` | sutikimo šaltinis |

Įvykis įrašomas su parduotuve (`PlunkEvent.shop`): užsakymo įvykiai – pagal
užsakymo parduotuvę, kiti – pagal užklausos parduotuvę. Siunčiant naudojamas tos
parduotuvės projektas; jei jis išjungtas, įvykis pažymimas `failed`.

Parduotuvė be `ShopPlunkConfig` naudoja bendrus Coolify env nustatymus (tuščias
`PLUNK_PUBLIC_KEY` – išjungta). Kai parduotuvės turi atskirus projektus, bendrą
`PLUNK_PUBLIC_KEY` ir `PLUNK_SHOP_CODE` palikti tuščius, kad `shopCode` būtų
parduotuvės kodas (`baltijos_zvynas_lt`, `ifisher_pl`).

| Kintamasis | Pvz. | Paskirtis |
|---|---|---|
| `PLUNK_API_URL` | `https://api.mk.tvparkas.lt` | Plunk API (numatytasis visoms parduotuvėms) |
| `PLUNK_PUBLIC_KEY` | `pk_…` | parduotuvėms be `ShopPlunkConfig`; tuščias = išjungta |
| `PLUNK_SECRET_KEY` | `sk_…` | tik DOI apsaugai |
| `PLUNK_SHOP_CODE` | – | perrašo `shopCode` visoms parduotuvėms; su atskirais projektais – tuščias |
| `PLUNK_DOUBLE_OPTIN` | `True` | prenumeratai reikia patvirtinimo |
| `PLUNK_CONSENT_SOURCE` | `website_signup` | sutikimo šaltinis |

## Rekomenduojami Plunk workflow'ai

| Workflow | Paleidimas | Eiga | Išėjimas |
|---|---|---|---|
| DOI ir pasveikinimas | `newsletter.signup_requested` | patvirtinimo laiškas → po patvirtinimo pasveikinimas | atsisakė |
| Paliktas krepšelis | `cart.updated`, `cartItemsCount > 0` | laukti 1 val. → laiškas; 24 val. → antras | `order.placed` arba `cartItemsCount = 0` |
| Atsiliepimo prašymas | `order.delivered` | laukti 10 d. → prašymas | `order.refunded` |
| Win-back | `order.placed` | laukti 90 d. → laiškas, jei nėra naujo užsakymo | `order.placed` |

Visi marketingo laiškai siunčiami tik `subscribed` kontaktams, iš
`info.baltijoszvynas.lt`, su atsisakymo nuoroda. Tonas santūrus, pasirašoma
„Linkėjimai, Baltijos Žvyno komanda“.
