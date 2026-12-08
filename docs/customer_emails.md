# Klientų laiškai (email-as-code)

Transakciniai parduotuvės laiškai (OTP, užsakymas, siuntos, sąskaitos, grąžinimai)
laikomi kode ir versijuojami per PR. Siunčiami per Stalwart (Django SMTP, Celery
`send_email_task`). Marketingas ir automatizacijos – **ne čia**, o Plunk (SES).

## Struktūra

| Kas | Kur |
|---|---|
| Laiškų katalogas (blokai + pavyzdiniai duomenys) | `notifications/emails/catalog.py` |
| Vertimai LT/LV/PL/EN | `notifications/emails/locale/<kalba>.json` |
| Bendras HTML maketas (600 px, inline CSS, tamsus režimas) | `notifications/templates/notifications/email/base.html` |
| Blokai (`heading`, `paragraph`, `button`, `code`, `details`, `items`, `notice`, `address`) ir tekstinė versija | `notifications/emails/blocks.py` |
| Sumos/datos pagal kalbą | `notifications/emails/formatting.py` |
| Nuorodos: kalbos domenas + lokalizuotas kelias | `notifications/emails/urls.py` |
| Parduotuvės tapatybė (logotipas, rekvizitai, kontaktai) | `notifications/emails/brand.py` |
| Užsakymo santrauka, pavedimo rekvizitai | `notifications/emails/order.py` |

Kiekvienas laiškas = blokų sąrašas. Iš to paties sąrašo generuojama HTML ir tekstinė
versija, todėl jos visada sutampa. Vertimų eilutės – Django šablono sintaksė
(`{{ order_id }}`, `{% if %}`); HTML versijoje kintamieji escape'inami.

## Siuntimas

`notifications.services.send_templated_email(template_key=..., to_email=..., context=..., language_code=..., shop=...)`
– ta pati sąsaja kaip anksčiau.

- Raktas yra `EMAILS` kataloge → laiškas renderinamas iš kodo.
- Kalba: LT/LV/PL/EN – ta kalba; kita kalba (pvz. `de`) → EN; nenurodyta → parduotuvės kalba → LT.
- Kalba, kurios kodas neturi (pvz. `et`), bet DB yra aktyvus `EmailTemplate` tam raktui ir
  kalbai → naudojamas DB šablonas. Raktai be kodo šablono – kaip anksčiau iš DB.
- Kontekste galima perduoti `order` (užsakymo santrauka ir `order_url` sudaromi automatiškai)
  ir `product` (lokalizuotas pavadinimas ir nuoroda).
- `OutboundEmail.language_code` – kokia kalba laiškas realiai išėjo.
- Laiško klaida niekada neblokuoja užsakymo/mokėjimo (FAILED eilutė `OutboundEmail`).

## Užsakymo, mokėjimo ir grąžinimo eiga

Siunčia `checkout/customer_emails.py` (po sėkmingos transakcijos, vieną kartą).

| Raktas | Kada | Vienkartinumas |
|---|---|---|
| `order_paid` | apmokėta kortele/banklink arba gautas pavedimas | `Order.paid_confirmation_sent_at` |
| `order_received` | iš karto po užsakymo, kai mokama pavedimu (su rekvizitais ir likusia suma) arba atsiimant | vienas checkout |
| `payment_reminder` | pavedimas neapmokėtas po `BANK_TRANSFER_REMINDER_HOURS` (48 val.), Celery beat kas valandą 8–20 val. | `Order.payment_reminder_sent_at` |
| `order_cancelled` | rezervacija baigėsi (tik pavedimai, po `INVENTORY_RESERVATION_TTL_HOURS_BANK_TRANSFER`, 72 val.), ops refund, admin atšaukimas | `Order.cancelled_email_sent_at` |
| `refund_issued` | `Surcharge` (REFUND) tapo PAID/RESOLVED: ops, Montonio webhook | `Surcharge.refund_emailed_at` |
| `return_instructions` | grąžinimas patvirtintas | ops veiksmas |
| `return_received` / `return_rejected` | visos prekės gautos / atmesta | būsenos perėjimas |

Neužbaigtas kortelės/banklink mokėjimas (30 min. rezervacija) atšaukiamas tyliai.

## Peržiūra ir bandomasis siuntimas (admin „Laiškai“)

Tik staff. Pavyzdiniai duomenys – `EmailSpec.sample`.

- `GET /api/v1/ops/emails` – katalogas.
- `GET /api/v1/ops/emails/{key}/preview?language_code=lv` – `subject`, `body_html`, `body_text`.
- `POST /api/v1/ops/emails/{key}/test` `{language_code, to_email?}` – tema su `[TEST] `,
  `OutboundEmail.template_key = test-<key>`; be `to_email` siunčiama prisijungusiam staff.

## Nustatymai (env)

| Kintamasis | Paskirtis |
|---|---|
| `DEFAULT_FROM_EMAIL` | Siuntėjas (Stalwart dėžutė arba jos alias) |
| `EMAIL_REPLY_TO` | Kur keliauja kliento atsakymai (pvz. `pagalba@…` → Chatwoot) |
| `EMAIL_SUPPORT_ADDRESS` | Kontaktas poraštėje (numatytai Reply-To / pardavėjo el. paštas) |
| `STOREFRONT_URLS` | Kalbos domenai: `lt=https://baltijoszvynas.lt,lv=https://….lv,pl=…,en=…` |
| `STOREFRONT_URL` | Numatytasis domenas, kai kalbos domeno nėra |
| `EMAIL_LOGO_URL` | Logotipas (numatytai `ShopConfig.logo`, tik `https://`) |
| `BANK_TRANSFER_REMINDER_HOURS` | Priminimas apmokėti po N val. (0 = išjungta) |
| `SITE_NAME` | Pavadinimas, jei `ShopConfig.site_name` tuščias |

Nuorodos: LT domene keliai lietuviški (`/paskyra/uzsakymai/5`), kitų kalbų domenuose –
FE `ROUTE_ALIASES` (`/account/uzsakymai/5`). Pakeitus FE aliasus, atnaujinti
`notifications/emails/urls.py`.

Visi laiškai turi `Reply-To` (jei nustatytas), `Auto-Submitted: auto-generated` ir
`X-Auto-Response-Suppress` (kad autoatsakikliai neatsakinėtų).

## Naujas laiškas

1. `catalog.py`: `@email("raktas", title=..., sample=...)` funkcija, grąžinanti blokus.
2. Tekstai visuose `locale/*.json` (sekcija `raktas`: bent `subject`, `preheader`, `title`).
3. Iškvietimas: `send_templated_email(template_key="raktas", ...)`.
4. `python manage.py test notifications` – testai tikrina, kad visos kalbos turi visus raktus
   ir tuos pačius kintamuosius, ir kad kiekvienas laiškas renderinasi visomis kalbomis.

Peržiūra lokaliai: `python manage.py render_email_samples --out /tmp/emails`
(HTML + tekstas kiekvienam laiškui ir kalbai).

## Tonas

Santūrus: „Linkėjimai, Baltijos Žvyno komanda“. Jokio „Gero kibimo“, jokių reklamų
transakciniuose laiškuose (kitaip jie tampa marketingu pagal BDAR).
