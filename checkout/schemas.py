from __future__ import annotations

from decimal import Decimal

from ninja import Schema

from catalog.api_schemas import ProductImageOut, ProductListOut


class MoneyOut(Schema):
    currency: str = "EUR"
    net: Decimal
    vat_rate: Decimal
    vat: Decimal
    gross: Decimal


class DeliveryWindowOut(Schema):
    min_date: str
    max_date: str
    kind: str = "estimated"
    rule_code: str = ""
    source: str = ""


class CartItemOptionOut(Schema):
    option_type_code: str
    option_type_name: str
    option_value_code: str
    option_value_label: str


class CartItemOut(Schema):
    id: int
    variant_id: int
    offer_id: int | None = None
    sku: str
    name: str
    product_slug: str = ""
    # Varianto vardas/options — kad būtų aišku ką užsakė (ne tik produktas).
    variant_name: str = ""
    options: list[CartItemOptionOut] = []
    image: ProductImageOut | None = None
    qty: int
    stock_available: int
    unit_price: MoneyOut
    compare_at_price: MoneyOut | None = None
    discount_percent: int | None = None
    line_total: MoneyOut
    delivery_window: DeliveryWindowOut | None = None
    # Skaitmeninė dovanų kortelė — nereikalauja pristatymo; checkout'e
    # slėpiamas shipping žingsnis kai VISOS eilutės tokios.
    is_gift_card: bool = False


class ShippingGroupOut(Schema):
    """Siuntų grupė (BZ-43): `local` – savas/centrinis sandėlis,
    `remote` – tiekėjų sandėliai. Dovanų kortelės į grupes nepatenka."""
    key: str
    item_ids: list[int] = []
    line_ids: list[int] = []
    delivery_window: DeliveryWindowOut | None = None
    # Tik `split`: šios siuntos pristatymo kaina (0 – nemokama siunta).
    shipping: MoneyOut | None = None


class CartOut(Schema):
    currency: str = "EUR"
    country_code: str
    items: list[CartItemOut]
    items_total: MoneyOut
    delivery_window: DeliveryWindowOut | None = None
    shipping_groups: list[ShippingGroupOut] = []
    split_available: bool = False


class CartItemAddIn(Schema):
    variant_id: int
    offer_id: int | None = None
    qty: int = 1


class CartItemUpdateIn(Schema):
    qty: int


class ShippingMethodOut(Schema):
    code: str
    name: str
    carrier_code: str = ""
    requires_pickup_point: bool = False
    image_url: str = ""
    pickup_points_url: str = ""
    price: MoneyOut
    # Nemokamo pristatymo slenkstis (prekių suma su PVM, parduotuvės valiuta); None – nėra.
    free_over_gross: Decimal | None = None


class FavoriteAddIn(Schema):
    variant_id: int | None = None
    # Kortelės heart'as — variantas sprendžiamas serveryje (pirmas aktyvus).
    product_id: int | None = None


class FavoriteVariantOut(Schema):
    id: int
    label: str
    sku: str
    in_stock: bool


class FavoriteItemOut(Schema):
    favorite_id: int
    variant_id: int
    product: "ProductListOut"
    variants: list[FavoriteVariantOut]


class FavoritesOut(Schema):
    items: list[FavoriteItemOut]
    variant_ids: list[int]
    count: int


class CheckoutPreviewIn(Schema):
    # Optional: digital-only carts (gift cards) don't ship — backend
    # falls back to the user's default billing/shipping address.
    shipping_address_id: int | None = None
    shipping_method: str = ""
    pickup_point_id: str | None = None
    payment_method: str = "bank_transfer"
    channel: str = "normal"
    coupon_code: str | None = None
    # "together" | "split"; split taikomas tik kai split_available.
    shipping_preference: str = "together"


class CheckoutPreviewOut(Schema):
    currency: str = "EUR"
    country_code: str
    shipping_method: str
    # True kai visas krepšelis skaitmeninis (dovanų kortelės) —
    # shipping/pickup validacija praleista, pristatymas 0.
    is_digital: bool = False

    items: list[CartItemOut]

    delivery_window: DeliveryWindowOut | None = None
    shipping_preference: str = "together"
    split_available: bool = False
    shipments_count: int = 0
    # Kiek siuntų apmokestinta pilna kaina (prieš kupono nemokamą pristatymą).
    charged_parcels: int = 0
    shipping_groups: list[ShippingGroupOut] = []

    items_total: MoneyOut
    discount_total: MoneyOut
    shipping_total: MoneyOut
    fees_total: MoneyOut
    fees: list["FeeOut"]
    order_total: MoneyOut
    # Pristatymas 0, nes pasiektas būdo nemokamo pristatymo slenkstis.
    free_shipping: bool = False


class FeeOut(Schema):
    code: str
    name: str
    amount: MoneyOut


class OrderConsentIn(Schema):
    kind: str
    document_version: str


class ConsentDefinitionOut(Schema):
    kind: str
    name: str
    document_version: str
    required: bool = True
    url: str = ""


class CheckoutConfirmIn(Schema):
    # Optional for digital-only carts; otherwise required.
    shipping_address_id: int | None = None
    shipping_method: str = ""
    pickup_point_id: str | None = None
    payment_method: str = "bank_transfer"
    # Montonio: banko kodas (preferredProvider, pvz. "HABALT22")
    payment_provider: str | None = None
    # Montonio method: paymentInitiation|cardPayments|applePay|...
    montonio_method: str | None = None
    # Inbank: produkto kodas (keli finansavimo produktai vienoje parduotuvėje)
    inbank_product_code: str | None = None
    # Gift card: bearer code — debited at confirm as a stored-value
    # payment. Covers min(balance, order_total); any remainder goes to
    # `payment_method` (split tender). Full cover → provider=gift_card.
    gift_card_code: str | None = None
    # Gift card purchase UX: kam išsiųsti išleistą kortelę.
    # Tuščia → pirkėjo el. paštas. Tik tada, kai krepšelyje yra
    # is_gift_card prekių; formatas validuojamas.
    gift_card_recipient_email: str | None = None
    channel: str = "normal"
    coupon_code: str | None = None
    shipping_preference: str = "together"
    consents: list[OrderConsentIn]


class CheckoutConfirmOut(Schema):
    order_id: int
    payment_provider: str
    payment_status: str
    redirect_url: str = ""
    payment_instructions: str = ""


class ApplyPickupPointIn(Schema):
    shipping_method: str
    pickup_point_id: str
    set_as_primary_pickup_point: bool = True


class ApplyPickupPointOut(Schema):
    shipping_address_id: int


class PaymentMethodOut(Schema):
    code: str
    name: str
    kind: str
    provider: str = ""
    instructions: str = ""
    logo_url: str = ""


class PaymentOptionOut(Schema):
    id: str
    kind: str
    title: str
    provider: str = ""
    instructions: str = ""
    logo_url: str = ""
    payload: dict = {}


class OrderLineOut(Schema):
    id: int
    sku: str
    name: str
    qty: int
    unit_price: MoneyOut
    compare_at_unit_price: MoneyOut | None = None
    discount_percent: int | None = None
    line_total: MoneyOut
    compare_at_line_total: MoneyOut | None = None
    delivery_window: DeliveryWindowOut | None = None
    # RMA info — FE rodo "Grąžinti" tik grąžinamoms eilutėms.
    returnable: bool = True
    return_days: int = 0
    returned_qty: int = 0


class OrderProgressOut(Schema):
    items_total: int = 0
    items_ready: int = 0
    items_shipped: int = 0


class OrderTimelineStepOut(Schema):
    code: str
    label: str = ""
    done: bool = False
    at: str = ""


class CustomerShipmentItemOut(Schema):
    name: str
    qty: int


class CustomerShipmentOut(Schema):
    id: int
    status: str
    status_label: str = ""
    source: str = "own"
    source_label: str = ""
    carrier: str = ""
    tracking_number: str = ""
    pickup_point_name: str = ""
    dispatched_at: str = ""
    items: list[CustomerShipmentItemOut] = []


class OrderInvoiceOut(Schema):
    """Pardavimo sąskaita. Siunčiant atskirai – po vieną kiekvienai siuntai."""
    id: int
    number: str
    issue_date: str
    shipment_id: int | None = None


class OrderOut(Schema):
    id: int
    status: str
    status_label: str = ""
    delivery_status: str
    delivery_status_label: str = ""
    fulfillment_mode: str = ""
    fulfillment_mode_label: str = ""
    supplier_reservation_status: str = ""
    supplier_reservation_status_label: str = ""
    supplier_reserved_at: str = ""
    supplier_reference: str = ""
    currency: str
    country_code: str
    shipping_method: str
    carrier_code: str = ""
    tracking_number: str = ""
    delivered_at: str = ""
    invoice_number: str = ""
    invoices: list[OrderInvoiceOut] = []
    gift_card_act_number: str = ""

    # Kliento sekimas (customer_tracking): etapas, progresas, siuntos, vėlavimas.
    customer_stage: str = ""
    customer_stage_label: str = ""
    progress: OrderProgressOut | None = None
    timeline: list[OrderTimelineStepOut] = []
    shipments: list[CustomerShipmentOut] = []
    delayed: bool = False
    eta_date: str = ""

    payment_provider: str = ""
    payment_provider_label: str = ""
    payment_status: str = ""
    payment_status_label: str = ""
    payment_redirect_url: str = ""
    payment_instructions: str = ""
    # Split tender: kiek padengta dovanų kortele / kiek liko provider'iui.
    gift_card_amount: str = "0.00"
    provider_amount: str = "0.00"

    items: list[OrderLineOut]

    delivery_window: DeliveryWindowOut | None = None
    shipping_preference: str = "together"
    shipping_groups: list[ShippingGroupOut] = []

    items_total: MoneyOut
    discount_total: MoneyOut
    shipping_total: MoneyOut
    fees_total: MoneyOut
    fees: list[FeeOut]
    order_total: MoneyOut

    created_at: str
