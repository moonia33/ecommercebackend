# Užsakymų vykdymas: vykdymo dalys (FulfillmentPart)

Užsakymas automatiškai skaidomas į **vykdymo dalis** – po vieną kiekvienam
šaltinio sandėliui (panašiai kaip Shopify `FulfillmentOrder`). Kiekviena dalis
turi savo maršrutą, būseną, tiekėjo užsakymo nr. ir laukiamą datą.
Kodas: `checkout/fulfillment.py` (visi būsenų perėjimai), modelis
`checkout.models.FulfillmentPart`.

Užsakymo būsenų ašys lieka atskiros:

| Laukas | Ką atsako |
|---|---|
| `status` | gyvavimo ciklas (pending / processing / completed / cancelled) |
| `payment_status` | pinigai |
| `fulfillment_status` | ar visos prekės jau turimos (agregatas iš dalių) |
| `delivery_status` | siunta pas klientą |

## Maršrutas („Kaip siunčiama“)

`Warehouse.fulfillment_route` – numatytasis sandėlio maršrutas. Tuščias =
pagal `kind`: `local` → `own_stock`, `remote` → `via_local`.
Konkrečiai užsakymo daliai maršrutą galima pakeisti (`set-route`),
tada `route_overridden=true`.

| Maršrutas | Reikšmė | Dalies būsenos |
|---|---|---|
| `own_stock` | iš mūsų sandėlio | `in_warehouse` |
| `via_local` | tiekėjas atveža į mūsų sandėlį, perpakuojame | `to_order → ordered → partially_received → in_warehouse` |
| `supplier_our_label` | tiekėjas siunčia su mūsų etikete | `to_order → ordered → shipped` |
| `supplier_own_carrier` | tiekėjas siunčia savo kurjeriu | `to_order → ordered → shipped` |

Bet kuri atvira būsena → `problem` (su `problem_reason`) arba `cancelled`.
`resolve-problem` grąžina būseną, išvestą iš kiekių ir laikų
(`derive_status`). Neleistinas perėjimas → HTTP 409.

`Warehouse.supplier_search_url` – tiekėjo B2B / e-shop paieškos šablonas su
`{code}`, pvz. `https://b2b.tiekejas.lt/search?q={code}`. Leidžiama tik
`http(s)://` (apsauga nuo `javascript:` nuorodų admin'e).

## Kaip sudaromos dalys

`sync_fulfillment_parts(order)` (idempotentiškas) kviečiamas:

- po `reserve_inventory_for_order` (checkout, ops užsakymo kūrimas);
- po `reserve_inventory_for_line` ir `OrderLine` save/delete signalo
  (eilutės pridėjimas, kiekio keitimas, šalinimas);
- po užsakymų sujungimo (merge) ir pavėluoto apmokėjimo (atgaivintas užsakymas).

Eilutės šaltinis: aktyvi alokacija nuotoliniame sandėlyje → `OrderLine.offer`
sandėlis → pirma aktyvi alokacija. Jei likučio niekur nėra – dalis be sandėlio
su `via_local` (reikia užsakyti). Dovanų kuponų eilutės į dalis nepatenka.
Padidinus jau gautos eilutės kiekį, dalis grįžta į `partially_received`.
Atšaukus užsakymą (`mark_order_cancelled`) atviros dalys atšaukiamos.

`OrderLine.qty_received` – kiek vienetų jau atvyko į mūsų sandėlį. Įrašoma
ranka (`receive`); daugiau nei užsakyta priimti negalima (perteklius bus
pajamuojamas į sandėlį per tiekėjų užsakymų (PO) modulį, BZ-34).
Pirkimo kiekiai pagal pakuotę **neapvalinami**; `trade_pack_qty` tik informacija.

## Projekcijos į užsakymą (`refresh_order_fulfillment`)

`Order.fulfillment_status` (prioriteto tvarka):

1. `problem` – bent viena dalis `problem`;
2. `to_order` – bent viena dalis `to_order`;
3. `awaiting_supplier` – bent viena `ordered` / `partially_received`;
4. `ready` – visos prekės turimos (arba tiekėjas jau išsiuntė);
5. `""` – nėra ką vykdyti (pvz. tik dovanų kuponas, atšauktas).

Kol nėra išsiuntimo siuntos, `delivery_status` = `awaiting_stock`, jei
`fulfillment_status` ∈ {`to_order`, `awaiting_supplier`, `problem`}, kitaip
`pending`. Numatytai siunčiama kartu – užsakymas į „Paruošta pakuoti“ patenka tik
kai viskas turima.

`supplier_reservation_status` (suderinamumui) dabar skaičiuojamas iš dalių su
tiekėjo maršrutu: nėra → `not_needed`, `problem` → `failed`, `to_order` →
`pending`, visos atšauktos → `cancelled`, kitaip `reserved`. Seni rankiniai
įrašai (`PATCH /supplier`, `move-to-picking`, Django admin veiksmai) taikomi
dalims per `apply_legacy_supplier_status`.

Visi dalių pokyčiai rašomi į `OrderEvent(kind="fulfillment")`:
`part_created`, `part_ordered`, `part_received`, `part_shipped`,
`part_problem`, `part_problem_resolved`, `part_route_changed`,
`part_updated`, `part_cancelled`, `part_reopened`, `part_quantities_changed`.

## Ops API

- `GET /api/v1/ops/orders/{id}` → `fulfillment_status`, `fulfillment_parts[]`
  (sandėlis, maršrutas, būsena, `next_actions` – pirmas yra pagrindinis
  „kitas veiksmas“, `is_overdue`, `supplier_search_url`, eilutės su
  `supplier_code`, `barcode`, `trade_pack_qty`, `qty`, `qty_received`).
- `POST /api/v1/ops/orders/{id}/fulfillment-parts/{part_id}/actions/{action}`
  – `mark-ordered` (`supplier_reference`, `expected_date`), `receive`
  (`lines: [{order_line_id, qty}]`, be `lines` = viskas atvyko),
  `mark-shipped` (`tracking_number`, `carrier_code`), `supplier-label`,
  `report-problem` (`reason`), `resolve-problem`, `set-route` (`route`).
  Atsakymas – atnaujinta užsakymo detalė.
- `POST /api/v1/ops/orders/{id}/shipments/partial` – `lines: [{order_line_id, qty}]`
  („Išsiųsti dalį dabar“), atsakymas – siunta; etiketė per
  `POST /api/v1/ops/shipments/id/{shipment_id}/label`.
- `PATCH /api/v1/ops/orders/{id}/fulfillment-parts/{part_id}` –
  `supplier_reference`, `expected_date`, `clear_expected_date`, `notes`.
- `GET /api/v1/ops/orders?queue=...` ir `?fulfillment_status=a,b`.
- `GET /api/v1/ops/orders/queues` – darbo eilių skaičiai.
- `GET /api/v1/ops/warehouses` (+ `fulfillment_route`,
  `effective_fulfillment_route`, `supplier_search_url`),
  `PATCH /api/v1/ops/warehouses/{id}`.

Darbo eilės (tik `status=processing`):

| Eilė | Sąlyga |
|---|---|
| `to_order` | `fulfillment_status=to_order` |
| `awaiting_supplier` | `fulfillment_status=awaiting_supplier` |
| `ready_to_pack` | `fulfillment_status=ready` ir `delivery_status` ∈ pending/awaiting_stock/packing |
| `packed` | `delivery_status=packed` |
| `problem` | `fulfillment_status=problem`, `delivery_status=error` arba vėluojanti dalis (`expected_date` < šiandien) |
| `shipped` | `delivery_status` ∈ picked_up/in_transit/at_pickup_point |

Statusų lokalizacijos: `checkout/statuses.py` domenai `fulfillment_status`,
`fulfillment_part_status`, `fulfillment_route` (`GET /api/v1/orders/statuses`).

## Siuntos ir dalinis išsiuntimas (BZ-36)

`ShipmentLine(shipment, order_line, qty)` – kurias eilutes ir kiek vienetų veža
siunta. **Siunta be eilučių veža viską** (įprastas atvejis – viskas kartu; senos
siuntos nesikeičia). `Shipment.fulfillment_part` – siuntą siunčia tiekėjas.

- **Tiekėjas siunčia savo kurjeriu** (`supplier_own_carrier`): `mark-shipped` su
  `tracking_number` / `carrier_code` sukuria siuntą (`picked_up`) su dalies
  eilutėmis. Sekimo nr. projektuojamas į `Order.tracking_number`.
- **Tiekėjas siunčia su mūsų etikete** (`supplier_our_label`): `supplier-label`
  sukuria dalies siuntą ir DPD / Unisend etiketę (atskiras siuntinys);
  `mark-shipped` tą pačią siuntą pažymi `picked_up`.
- **„Išsiųsti dalį dabar“** (išimtis): `shipments/partial` – tik jau turimos
  prekės (`own_stock` – visas kiekis, `via_local` – `qty_received`), atėmus jau
  išsiųstas. Negalima, jei užsakymas jau turi siuntą be eilučių.
- Kai yra siuntų su eilutėmis, „Lipdukas“ / „Išsiųsta“ užsakymo lygiu naudoja
  dar neišvykusią mūsų siuntą arba sukuria naują su likusiomis prekėmis
  (`remaining_lines_for_shipment`).

`aggregate_delivery_status`: kol yra neišsiųstų vienetų (`unshipped_qty_by_line`),
būsena rodo, ką daryti su likučiu – atvira mūsų siunta (`pending` / `packed` /
`error`), kitaip `awaiting_stock` / `pending` pagal `fulfillment_status`. Taip
mišrus užsakymas po tiekėjo išsiuntimo patenka į „Paruošta pakuoti“, o kai
viskas išsiųsta – į „Išsiųsta“. Eilutės detalėje: `qty_shipped`, `qty_shippable`;
dalyje: `shipment_id`, `shipment_tracking_number`, `shipment_label_url`.

## Migracijos

- `catalog 0070`, `checkout 0046` – schema.
- `checkout 0047` – atskira duomenų migracija: atviriems užsakymams sukuria
  dalis; tiekėjo dalių būsena iš seno `supplier_reservation_status`
  (`reserved` → `ordered`, `failed` → `problem`), jau pakuojami/išsiųsti →
  `in_warehouse` / `shipped`.
- `checkout 0049` – `ShipmentLine`, `Shipment.fulfillment_part` (BZ-36).
- `checkout 0050` – kliento sekimas (BZ-37): `Shipment.dispatched_at` / `arrived_at`,
  `Order.delay_notified_at`, laiškų šablonai `order_shipped`, `order_arrived`,
  `order_delayed`, periodinė užduotis `checkout.notify_order_delays` (kasdien 9:00).
  Esamoms išvykusioms siuntoms ir jau pavėluotiems užsakymams žymos užpildomos –
  laiškai atgaline data nesiunčiami. Aprašas – `docs/frontend_svelte5_api_guide.md`.

## Toliau (Plane modulis „Užsakymų vykdymas ir tiekėjų užsakymai“)

BZ-34 tiekėjų užsakymai (PO) ir priėmimas skeneriu – `docs/purchase_orders.md`, BZ-35 admin darbo eilės,
BZ-36 `ShipmentLine` ir dalinis išsiuntimas, BZ-37 kliento sekimas ir laiškai (žr. aukščiau).
