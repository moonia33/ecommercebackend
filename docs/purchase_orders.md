# Užsakymai tiekėjams (PO) ir prekių priėmimas

BZ-34 (2 etapas). Remiasi vykdymo dalimis (`docs/order_fulfillment.md`).
Logika – `checkout/purchasing.py`, ops API – `checkout/ops/purchasing.py`.

## Modelis

| Modelis | Paskirtis |
|---|---|
| `PurchaseOrder` | Užsakymas tiekėjui. Tiekėjas = `Warehouse` (nutolęs arba su tiekėjo maršrutu). `number` = `PO-YYYY-NNNNN`, `supplier_reference` (tiekėjo užsakymo nr.), `expected_date`, `notes`, `ordered_at` / `received_at` / `cancelled_at`, `created_by`. |
| `PurchaseOrderLine` | Prekė (`variant`) su snapshot'u (`sku`, `name`, `supplier_code`), `qty_ordered`, `qty_received`, `unit_cost_eur`. |
| `PurchaseOrderDemand` | Kiek eilutės vienetų skirta kliento užsakymo eilutei (`order_line`), `qty`, `qty_received`. Eilutės kiekis virš `sum(demand.qty)` – atsargoms. |

Būsenos: `draft` → `ordered` → `partially_received` → `received`; `draft` / `ordered`
(kol nieko negauta) → `cancelled`. Pavadinimai – `GET /api/v1/orders/statuses`
domenas `purchase_order_status` (lt/en/pl).

**Kiekiai neapvalinami.** Pagal nutylėjimą PO eilutės kiekis = klientams reikalingas
kiekis, bet jį galima keisti ranka. `trade_pack_qty` rodomas tik informacijai.

## „Reikia užsakyti“

Poreikis = klientų užsakymų eilutės, kurių vykdymo dalis yra `to_order` ir tiekėjo
maršrute (`via_local`, `supplier_*`), užsakymas apmokėtas arba COD, neatšauktas ir
neužbaigtas. Iš eilutės kiekio atimama jau gauta ir tai, ką dengia atviri PO
(`draft`, `ordered`, `partially_received`). Grupuojama pagal tiekėją ir prekę,
užsakymai – seniausiai apmokėtas pirmas.

Kiekvienai prekei: SKU, `supplier_code` (`order_code` – jei tuščias, SKU), EAN,
`trade_pack_qty`, savikaina (sandėlio `cost_eur`, kitaip `Variant.cost_eur`),
`search_url` iš `Warehouse.supplier_search_url` (`{code}` pakeičiamas URL-koduotu kodu)
ir užsakymų sąrašas. Grupė turi `copy_text` „Kopijuoti visus“: `kodas<TAB>kiekis`.

## Tiekėjo krepšelis

Tiekėjo krepšelis yra atviras PO juodraštis (`draft`) su klientų poreikiu, vienas
kiekvienam tiekėjui (`purchasing.open_cart`). Prekės į jį kaupiamos kelias dienas, o
vėliau visas krepšelis paleidžiamas vienu užsakymu tiekėjui (`mark-ordered`).

- Prekės į krepšelį dedamos per `POST /api/v1/ops/purchasing/cart` su laukais
  `warehouse_id`, `variant_ids?` ir `order_line_ids?`. Užsakymo kortelėje tam yra dalies
  veiksmas `add-to-cart`. Jei krepšelio nėra, jis sukuriamas. Esamos prekės eilutės
  kiekis padidinamas, o poreikis susiejamas būtent su nurodytomis kliento eilutėmis.
- Kol prekės krepšelyje, dalis lieka `to_order`. Užsakymas iškrenta iš darbo eilės
  `to_order` ir rodomas `awaiting_supplier` eilėje su `in_supplier_cart=true`.
- Dalies `next_actions[0]` reikšmė yra `add_to_cart`, jei yra į PO neįtrauktų vienetų
  (`qty_uncovered`), arba `open_cart`, jei visi vienetai jau krepšelyje
  (`cart_po_id`, `cart_po_number`). `purchase_orders` nurodo visus PO, kuriuose yra dalis.
- Senas `supplier_reservation_status=reserved` taip pat deda prekes į krepšelį.
  Dalis tampa „Užsakyta“ tik paleidus PO.
- Dalis, kurios anksčiau buvo pažymėtos „Užsakyta“ be PO, sutvarko komanda
  `manage.py cart_orphan_ordered_parts` (be parametrų – tik peržiūra, su `--apply` – pakeitimai).

## Kai PO pažymimas „Užsakyta“

Susietos vykdymo dalys `to_order` → `ordered`, kai visus jų negautus vienetus dengia
išsiųsti PO. Dalis gauna `supplier_reference` (PO tiekėjo nr., kitaip PO numeris) ir
`expected_date`. Vėliau pakeitus PO tiekėjo nr. ar datą – atnaujinamos ir dalys.
Atšaukus PO arba sumažinus kiekį, nebepadengtos dalys (be gautų prekių) grįžta į
`to_order` (`part_reset`).

## Priėmimas

- Ranka: `POST /purchase-orders/{id}/receive` su `lines=[{line_id, qty}]`.
- Skeneriu: `POST /purchase-orders/{id}/scan` su `code` – EAN, SKU arba tiekėjo kodas
  (1 vnt.), pakuotės EAN (`pack_barcode`) – `trade_pack_qty` vnt. (jei prekė
  `sold_as_pack`, 1 vnt.). `qty` = nuskaitymų skaičius. Jei kodas tinka kelioms PO
  eilutėms – 409, priimama ranka.
- Juodraščio priėmimas pirmiausia pažymi PO „Užsakyta“ (kaip `mark-ordered`).
- Jei dalį tik iš dalies dengia PO, po priėmimo ji lieka `to_order` – likę vienetai
  matomi „Reikia užsakyti“.
- Django admin PO tik peržiūrai (būsena, sandėlis, eilutės) – keičiama per ops API.

Atvykęs kiekis pirmiausia skiriamas laukiantiems užsakymams (`PurchaseOrderDemand`,
seniausiai apmokėtas pirmas) per `fulfillment.receive` – dalis tampa
`partially_received` / `in_warehouse`, o kai visos dalys paruoštos, užsakymas patenka
į „Paruošta pakuoti“. Likutis (atsargoms, atšauktiems užsakymams, daugiau nei užsakyta)
pajamuojamas į vietinį sandėlį: `InventoryItem.qty_on_hand` + `InventoryAdjustment`
su `reason_code=purchase_receipt` ir PO numeriu komentare.

Vietinis sandėlis: `receive_warehouse_id`; jei aktyvus tik vienas vietinis sandėlis –
jis naudojamas automatiškai, kitaip laukas privalomas (409).

Priimant draft PO, jis automatiškai tampa `ordered`. Daugiau nei užsakyta priimti
galima – perteklius eina į sandėlį.

## Ops API (`/api/v1/ops`, staff JWT)

| Metodas | Kelias | Paskirtis |
|---|---|---|
| GET | `/purchasing/to-order?warehouse_id=` | „Reikia užsakyti“ grupės |
| GET | `/purchase-orders?status=&warehouse_id=&overdue=&q=&page=` | Sąrašas (`status=open` = draft, ordered, partially_received; `overdue=true` – praėjusi laukiama data) |
| POST | `/purchase-orders` | Sukurti: `warehouse_id`, `lines` (`null` = visas poreikis; `qty: null` = reikalingas kiekis), `link_demand`, `supplier_reference`, `expected_date`, `notes` |
| GET | `/purchase-orders/{id}` | Detalė su eilutėmis, `demands`, `order_ids`, `copy_text`, `search_url` |
| PATCH | `/purchase-orders/{id}` | `supplier_reference`, `expected_date`, `clear_expected_date`, `notes` |
| POST | `/purchase-orders/{id}/lines` | Pridėti prekę (`variant_id`, `qty`, `unit_cost_eur`) |
| PATCH | `/purchase-orders/{id}/lines/{line_id}` | `qty` (0 = pašalinti, jei negauta), `unit_cost_eur`, `clear_unit_cost` |
| POST | `/purchase-orders/{id}/actions/mark-ordered` | Pažymėti užsakytu (neprivaloma: `supplier_reference`, `expected_date`) |
| POST | `/purchase-orders/{id}/actions/cancel` | Atšaukti (tik kol nieko negauta) |
| POST | `/purchase-orders/{id}/receive` | Priėmimas ranka |
| POST | `/purchase-orders/{id}/scan` | Priėmimas skeneriu |

Priėmimo atsakymas: `purchase_order`, `allocated[]` (`order_id`, `order_line_id`,
`sku`, `qty`) ir `to_stock[]` (`sku`, `qty`, `warehouse_code`). Neleistinas veiksmas – 409.

## Migracijos

`catalog/0071_purchase_orders` (`InventoryAdjustment.reason_code` + `purchase_receipt`),
`checkout/0048_purchase_orders` (nauji modeliai). Duomenų migracijos nėra.
