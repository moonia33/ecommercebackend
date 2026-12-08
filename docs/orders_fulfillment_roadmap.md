# Užsakymų / mokėjimų / fulfillment roadmap

Dabartinė būsena ir tolimesni darbai užsakymų srityje. Būsenų vertimai
(`checkout/statuses.py` + `GET /api/v1/checkout/statuses`) jau įgyvendinti.

---

## 1. Montonio integracija (payment provider) — ✅ ĮGYVENDINTA

**Stargate API** (`payments/montonio.py` + `payments/api.py`):

- `PaymentIntent.Provider.MONTONIO = "montonio"` (migracija `0025`).
- `checkout/confirm` su `payment_method="montonio"` → JWT order payload
  (`merchantReference=order.id`, billing/shipping snapshot, lineItems su
  shipping eilute) → `POST {MONTONIO_API_URL}/orders` → `redirect_url` =
  `paymentUrl`, intent'as `redirected`.
- `POST /api/v1/payments/montonio/webhook` (public, no auth) — verifikuoja
  `orderToken` JWT parašą Secret Key → `select_for_update` + viena
  transakcija: `pi.succeeded` + `order.paid` + `capture_inventory` +
  `redeem_coupon`. Idempotenta (dublis → 200 `already=succeeded`).
  `refundToken` ack'inamas — refund flow su RMA moduliu.
- Env: `MONTONIO_API_URL` (sandbox/prod), `MONTONIO_ACCESS_KEY`,
  `MONTONIO_SECRET_KEY`, `MONTONIO_RETURN_URL`, `MONTONIO_NOTIFICATION_URL`,
  `MONTONIO_LOCALE`.
- `payment-methods` yra DB-driven — admin'e sukurti `PaymentMethod`
  `code="montonio"`, `provider="montonio"`; jei `is_configured()` False →
  confirm atmeta 400.
- Cloudflare/WAF: whitelist Montonio webhook IP (`35.156.245.42`,
  `35.156.159.169`) — dokumentuota Montonio webhooks guide.

**Liko (ne blokuoja):** Montonio Refund API kvietimas `Refund.method=
original_payment` atveju (RMA modulio metu).

## 2. Sąskaitos (invoice / credit note)

**Modeliai (`checkout` app):**

```python
class Invoice(models.Model):
    class Kind(models.TextChoices):
        SALES = "sales"          # pardavimo sąskaita
        CREDIT = "credit"        # kreditinė sąskaita (grąžinimui)
    order = FK(Order, PROTECT, related_name="invoices")
    return_obj = FK("Return", null=True)   # tik credit kind
    kind = CharField(choices=Kind)
    number = CharField(max_length=32, unique=True)   # pvz. "INV-2026-000123"
    issued_at = DateTimeField()
    pdf = FileField(upload_to="invoices/%Y/%m/")
    # Denormalizuoti snapshot'ai (seller/buyer/totals) — sąskaita nesikeičia
    seller_snapshot = JSONField()
    buyer_snapshot = JSONField()
    totals = JSONField()  # net/vat/gross per tax rate
```

- **Numeracija:** per `Sequence` arba `Order.sequence` pattern — atskira
  sekvencija per metus + shop (`INV-2026-...`), transakcijoje.
- **PDF:** `weasyprint` arba `reportlab`; Celery task `generate_invoice_pdf_task`
  (lėtas operacija — ne request viduje).
- **Kada išrašoma:** konfigūruojama `SHOP_INVOICE_ON` — `paid` statusas arba
  `shipped` (pirkėjas turi teisę gauti sąskaitą iki prekių išsiuntimo).
- **Ops API:** `POST /ops/orders/{id}/invoice` (rankinė išrašymo),
  `GET` sąskaitų sąrašas per order, `download` endpoint.
- **Kreditinė:** kuriamas kartu su refund flow (žr. 3).

## 3. Grąžinimai / refund'ai

**Modeliai** (išplėsti gaps doc'o juodraštį):

```python
class Return(models.Model):
    class Status(models.TextChoices):
        REQUESTED, APPROVED, REJECTED, RECEIVED, COMPLETED, CANCELLED
    order = FK(Order, PROTECT)
    requested_by = FK(user)
    reason_code = CharField   # withdraw_14d / defective / wrong_item / other
    reason_text = TextField
    deadline_at = DateField   # skaičiuojama iš delivery_status → delivered
    status = CharField(choices=Status)

class ReturnLine(Return, FK OrderLine, qty, condition, inspected_at)

class Refund(models.Model):
    class Method(models.TextChoices):
        ORIGINAL_PAYMENT = "original_payment"   # Montonio refund API
        BANK_TRANSFER = "bank_transfer"         # rankinis pavedimas
        CREDIT_NOTE = "credit_note"             # tik kreditinė sąskaita
    return_obj = FK(Return)
    amount_gross = DecimalField
    method, status, provider_refund_id, invoice (credit note FK)
```

**Taisyklės pagal pristatymo būseną:**

- Return'as galimas tik jei `order.delivery_status in (delivered,)` **ir**
  `delivered_at <= today - 0` (reikia naujo lauko `Order.delivered_at`
  užfiksuoti iš carrier webhook/sync — dabar jo nėra!).
- `deadline_at = delivered_at + 14 d.` (ES atsisakymo teisė), konfigūruojama
  `RETURN_WINDOW_DAYS=14`.
- Kai bus `Shipment` modelis — `delivered_at`/window skaičiuojami **per eilutę**
  iš `ShipmentLine.shipment.delivered_at`, ne order'io lygmenyje.
- Jei `delivery_status != delivered` → API 409 "grąžinimas negalimas".
- Credit note variantas: jei pardavimo sąskaita jau išrašyta → credit invoice;
  jei dar neišrašyta (`Invoice` nėra) → paprastas pinigų grąžinimas be
  kreditinio dokumento. `Refund.method` pasirinkimas ops'ui.

### Per-prekės grąžinimo politika

Kai kurios prekės (elektronika, higienos, užsakomos) neturi 14d atsisakymo
teisės. `ReturnPolicy` modelis pagal `TaxClass` pattern'ą:

```python
class ReturnPolicy(models.Model):
    class Eligibility(models.TextChoices):
        STANDARD = "standard"          # 14d atsisakymo teisė
        DEFECTS_ONLY = "defects_only"  # tik garantija/brokas — ne withdrawal
        NON_RETURNABLE = "non_returnable"  # final sale
        EXTENDED = "extended"          # ilgesnis langas (marketing'ui)
    code = CharField(unique=True)        # "standard", "electronics"...
    eligibility, return_window_days, requires_approval
    description per kalbą (rodoma PDP ir checkout'e)

Product.return_policy = FK(ReturnPolicy, null=True)
```

**Resolution:** `product.return_policy` → `category.default_return_policy` →
shop default. Tas pats kaip `tax_class` šiandien.

**Kategorija yra tik default'as — priskyrimo mechanizmai (svarbu: kategorijoje
būna mišrių prekių). Return politika yra shop'o sprendimas — normalizeris
jos nesiunčia:**

1. **`EnrichmentRule` išplėtimas** — esamas masinis atributų mechanizmas:
   rule'as match'ina `name`/`description`/`sku` pattern'ą per
   brand/category/product_group scope + dry-run + per-product match audit
   (`EnrichmentMatch`). Pridėti `action` lauką (`set_feature` | `set_return_policy`)
   + `return_policy` FK — tada tas pats pipeline žymi ir features, ir
   return politiką (pvz. "viskam kur name contains 'baterija'/'elektroninis'
   kategorijoje X → defects_only").
2. **Ops bulk action** — esamas `POST /ops/catalog/bulk-actions`
   (activate/deactivate) išplečiamas `set_return_policy` action'u su
   `product_ids[]` + `policy_code` — pavienėms/parenkoms grupėms iš
   ops sąrašo UI.
3. **`ProductAdmin`** field + `list_editable` — individualios išimtys.

**Svarbiausia:** `Product.return_policy` visada laimi prieš kategoriją — tai
ir yra atsakas mišrioms kategorijoms. Kategorijų default'as tik sumažina
rankinį darbą (naujos prekės kategorijoje paveldi policy), o ne sprendžia.
Enrichment run'ai paleidžiami periodiškai per `catalog_import` sync — naujos
prekės iš normalizerio automatiškai peržiūrimos taisyklėmis.

**Snapshot:** `OrderLine.return_policy_code` + `returnable_until` snapshot'ai
užsakymo metu — politika gali keistis vėliau, bet pardavimo momentas fiksuotas.

### Du lygiai vietoj "admin'as tvirtina viską"

`ReturnLine` — tai **eilutės**, ne order'io, lygio. Eligibility skaičiuojama
per eilutę + `reason_code`:

| reason_code | standard | defects_only | non_returnable |
|---|---|---|---|
| `withdraw_14d` | ✓ auto | ✗ | ✗ |
| `defective` | ✓ auto | ✓ auto | ⚠ review |
| `wrong_item` / `damaged` | ✓ auto | ✓ auto | ⚠ review |

- `auto` — `Return.status → approved` iš karto (klientui siunčiamas return label)
- `review` — `requires_approval` → `requested` eilė ops'ui
- `✗` — API 409 "šios prekės negalima grąžinti" dar prieš sukuriant Return'ą;
  mixed order'yje FE rodo kiekio selektorių tik eligible eilutėms

**Defects/wrong_item neblokuojami net NON_RETURNABLE** — tai pardavėjo klaida /
atitikties garantija (legal requirement), ne atsisakymo teisė. Admin'ui lieka
tik flag'inti atvejai: neigiamai įvertintas `condition`, `non_returnable +
defective` claims (sukčiavimo kontrolė), didesnės sumos.

**Ops flow:** ops mato `returns` sąrašą → approve tik `requested` eilę →
klientas siunčia prekę → `received` → sandėlio inspekcija
(`ReturnLine.condition`) → `completed` + `Refund` + `CreditNote` jei reikia +
`InventoryItem` korekcija (qty +condition). Auto-approved return'ai praleidžia
pirmą žingsnį — ops'ui lieka inspekcija.

## 4. Split shipments — analizė

> **2026-12:** įgyvendintos vykdymo dalys (`FulfillmentPart`, maršrutai,
> `fulfillment_status`) – žr. `docs/order_fulfillment.md`. `ShipmentLine` ir
> dalinis išsiuntimas įgyvendinti (BZ-36) – žr. `docs/order_fulfillment.md`
> „Siuntos ir dalinis išsiuntimas“. Žemiau – pradinė analizė.

**Dabartinis modelis:** viena `Order` = viena siunta. `tracking_number`,
`carrier_shipment_id`, `shipping_label_pdf`, `delivery_status` — viskas
order'io lygmenyje. **Dalinio išsiuntimo šiandiena nepalaikoma.**

**Ko reikia:**

```python
class Shipment(models.Model):
    order = FK(Order, related_name="shipments")
    warehouse = FK(Warehouse)
    carrier_code, tracking_number, label_pdf, status (per-shipment delivery)
    shipped_at, delivered_at

class ShipmentLine(models.Model):
    shipment = FK(Shipment)
    order_line = FK(OrderLine)
    qty = PositiveSmallIntegerField()
```

- `Order.delivery_status` tampa **agregatu** iš `shipments[]` (partially_shipped
  / shipped / delivered naujos būsenos — pridėti į `statuses.py`).
- Ops API: `POST /ops/orders/{id}/shipments` (sukurti siuntą su
  `{lines: [{order_line_id, qty}]}`) → carrier label tik tai siuntai.
- Backward compatible: viena siunta = `Shipment` su visomis eilutėmis.
- ETA laukai lieka order'io lygmenyje (max iš shipment'ų).

**Pastaba:** `supplier_reservation_status` + `fulfillment_mode` jau skiria
stock/dropship/mixed — `Shipment` natūraliai susiejamas: siunta #1 iš
`local_wh` (stock dalis), siunta #2 kai `supplier_reservation → reserved`
(atvyko iš tiekėjo). Tai ir yra realus scenarijus, kurį aprašei.

## 5. SMS OTP (ateitis — Bulkgate)

- `accounts` OTP flow jau abstrahuotas (`EmailOTP` modelis + send).
- Pridėti `SMSOTP` arba generalizuoti `OTP.channel` (`email|sms`).
- `UserPhone` modelis jau yra — SMS OTP naudoja `phone` kaip identitetą.
- Bulkgate: HTTP API, `BULKGATE_API_TOKEN` env, siuntimas Celery.
- Reikia kliento sprendimo: SMS = kaina per siuntą, reikalinga jei dalis
  klientų neturi email'o arba retkarčiais email'ai krinta į spam'ą.

## Prioritetų siūlymas

| # | Darbas | Priklauso nuo | Blokuoja |
|---|---|---|---|
| 1 | Montonio | kliento acc/key'ai | mokėjimai online |
| 2 | `delivered_at` laukas + fiksavimas | carrier webhook'ai jau yra | returns |
| 3 | Invoice modelis + PDF | — | returns (credit note) |
| 4 | Return/Refund | #2, #3 | — |
| 5 | Split shipments (`Shipment` modelis) | ops flow'ų apsibrėžimas | dropship UX |
| 6 | SMS OTP | kliento sprendimas | — |

#5 yra struktūriškai didžiausias pakeitimas — jei dropship prekės ateis
vėliau nei sandėlio, be `Shipment` modelio ops'ui teks rankiniu darbu. Verta
padaryti prieš pirmą realų dropship supplier'į.
