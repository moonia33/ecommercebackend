from __future__ import annotations

from decimal import Decimal

from ninja import Schema


class MoneyOut(Schema):
    currency: str
    net: Decimal
    vat_rate: Decimal
    vat: Decimal
    gross: Decimal


class BrandCategoryOut(Schema):
    slug: str
    name: str
    product_count: int


class AlternateOut(Schema):
    language_code: str
    slug: str


class BrandOut(Schema):
    id: int
    slug: str
    name: str
    description: str = ""
    logo_url: str | None = None
    # 256px webp thumb (jei sugeneruotas; kitaip fallback i logo_url).
    logo_thumb_url: str | None = None
    logo_alt: str = ""
    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""
    # Brand „shelf": kategorijos, kuriose brand'as turi prekių (detail endpoint).
    categories: list[BrandCategoryOut] = []
    alternates: list[AlternateOut] = []


class BrandRefOut(Schema):
    id: int
    slug: str
    name: str
    # Lengvas ref'as; logo naudojama PDP brand sekcijoje.
    logo_url: str | None = None
    logo_thumb_url: str | None = None


class ImageSourceOut(Schema):
    url: str
    width: int


class CategoryImageOut(Schema):
    url: str
    width: int = 0
    height: int = 0
    avif_srcset: list[ImageSourceOut] = []
    webp_srcset: list[ImageSourceOut] = []


class CategoryOut(Schema):
    id: int
    slug: str
    name: str
    parent_id: int | None = None
    # 'grid' (default) arba 'list' – storefront prekių sąrašo template.
    list_template: str = "grid"

    description: str = ""
    hero_image_url: str | None = None
    menu_icon_url: str | None = None
    card_image_url: str | None = None
    # AVIF/WebP srcset'ai (hero_image_url/card_image_url = optimizuotas WebP).
    hero_image: CategoryImageOut | None = None
    card_image: CategoryImageOut | None = None
    # Fallback nuotraukos iš kategorijos prekių (iki 4; tėvams — iš
    # palikuonių). Tik /catalog/categories endpoint'as.
    image_urls: list[str] = []
    # Aktyvių prekių skaičius medyje (su palikuonimis).
    product_count: int = 0

    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""


class CategoryRefOut(Schema):
    id: int
    slug: str
    name: str



class ProductImageOut(Schema):
    avif_url: str | None = None
    webp_url: str | None = None
    url: str
    alt_text: str
    sort_order: int
    # srcset rinkiniai FE <source srcset>: [{url, width}]. Listing kontekstas
    # duoda kvadratines (300/600), PDP — proporcingas (300/800) versijas.
    avif_srcset: list[ImageSourceOut] = []
    webp_srcset: list[ImageSourceOut] = []
    # Originalas (zoom/lightbox PDP'je).
    full_url: str | None = None
    # Originalo matmenys — PhotoSwipe/lightbox reikalauja tikslių w/h.
    # 0 = nežinoma (seni įrašai arba external-only šaltiniai).
    full_width: int = 0
    full_height: int = 0


class VariantOptionOut(Schema):
    option_type_code: str
    option_type_name: str
    option_value_code: str
    option_value_label: str


class VariantOut(Schema):
    id: int
    sku: str
    barcode: str | None = None
    product_group_code: str = ""
    name: str
    is_active: bool
    stock_available: int
    price: MoneyOut
    compare_at_price: MoneyOut | None = None
    # Omnibus: mažiausia kaina per 30 d. iki dabartinės kainos (null – istorijos nėra).
    prior_price: MoneyOut | None = None
    offer_id: int | None = None
    offer_label: str = ""
    condition_grade: str = ""
    offer_visibility: str = ""
    discount_percent: int | None = None
    # Trade-pack info (manufacturer data, same for all suppliers)
    sold_as_pack: bool = False
    pack_quantity: int = 0
    trade_pack_qty: int = 0
    pack_unit: str = ""
    pack_barcode: str = ""
    pack_price: MoneyOut | None = None
    options: list[VariantOptionOut]
    # Variant-level features (differ between variants; override product
    # features with the same feature_code on PDP merge)
    features: list["ProductFeatureOut"] = []
    images: list[ProductImageOut] = []
    # Sandėlių išskirstymas pagal Warehouse.kind (local=mine, remote=tiekėjo).
    stock_local: "StockLineOut | None" = None
    stock_remote: "StockLineOut | None" = None
    # Vietiniai sandėliai atskirai: is_store=True – parduotuvė, kiti – `name`.
    stock_lines: list["WarehouseStockLineOut"] = []


class BadgeOut(Schema):
    code: str
    name: str
    style: str = "primary"
    color: str = ""


class ProductListOut(Schema):
    id: int
    sku: str
    slug: str
    name: str
    is_active: bool
    is_part: bool = False
    product_group_code: str = ""

    brand: BrandRefOut | None = None
    category: CategoryRefOut | None = None

    images: list[ProductImageOut]

    # Representative price for lists: min active variant net + VAT breakdown
    price: MoneyOut
    # "Price to" for variant ranges: max active variant list price when it
    # differs from `price`; null when all variants share one price.
    price_to: MoneyOut | None = None

    compare_at_price: MoneyOut | None = None
    # Omnibus: mažiausia kaina per 30 d. iki dabartinės kainos (null – istorijos nėra).
    prior_price: MoneyOut | None = None
    discount_percent: int | None = None

    has_video: bool = False
    labels: list[str] = []
    badges: list[BadgeOut] = []


class ProductFeatureOut(Schema):
    feature_id: int
    feature_code: str
    feature_name: str
    value_id: int
    value: str
    value_label: str | None = None
    value_num: Decimal | None = None
    value_num_max: Decimal | None = None
    unit: str = ""
    datatype: str = ""


class DeliveryWindowOut(Schema):
    min_date: str
    max_date: str
    kind: str = "estimated"
    rule_code: str = ""
    source: str = ""


class StockLineOut(Schema):
    qty: int
    delivery_window: DeliveryWindowOut | None = None


class WarehouseStockLineOut(StockLineOut):
    code: str
    name: str = ""
    is_store: bool = False


class ContentBlockOut(Schema):
    key: str
    title: str = ""
    placement: str
    type: str
    payload: dict


class ProductVideoOut(Schema):
    url: str
    video_type: str
    language_code: str = ""
    sort_order: int = 0


class EconomicOperatorOut(Schema):
    name: str
    address: str = ""
    country_code: str = ""
    email: str = ""
    phone: str = ""
    url: str = ""


class SafetyNoticeOut(Schema):
    # gpsr | ingredients
    kind: str
    text: str


class ProductSafetyOut(Schema):
    """GPSR (ES) 2023/988 19 str.: gamintojas, atsakingas asmuo ES, įspėjimai."""

    manufacturer: EconomicOperatorOut | None = None
    responsible_person: EconomicOperatorOut | None = None
    notices: list[SafetyNoticeOut] = []


class ProductDetailOut(Schema):
    id: int
    sku: str
    slug: str
    name: str
    description: str
    is_active: bool
    is_gift_card: bool = False
    product_group_code: str = ""

    seo_title: str = ""
    seo_description: str = ""
    seo_keywords: str = ""

    brand: BrandRefOut | None = None
    category: CategoryRefOut | None = None

    images: list[ProductImageOut]
    videos: list[ProductVideoOut] = []
    features: list[ProductFeatureOut] = []
    delivery_window: DeliveryWindowOut | None = None
    content_blocks: list[ContentBlockOut] = []
    badges: list[BadgeOut] = []
    # hreflang: kalbos, kuriomis prekė turi savo slug'ą.
    alternates: list[AlternateOut] = []
    safety: ProductSafetyOut | None = None
    variants: list[VariantOut]


class CategoryDetailOut(CategoryOut):
    alternates: list[AlternateOut] = []


class ProductGroupOut(Schema):
    id: int
    code: str
    slug: str = ""
    name: str
    description: str = ""
    hero_image_url: str | None = None
    hero_image_alt: str = ""
    hero_image: CategoryImageOut | None = None
    redirect_to_slug: str | None = None


class FeatureValueOut(Schema):
    id: int
    value: str
    label: str | None = None


class FeatureOut(Schema):
    id: int
    code: str
    name: str
    # 'checkbox' (default) renders values; 'range' renders a numeric
    # min/max slider and carries min/max/unit instead of values.
    widget: str = "checkbox"
    min: Decimal | None = None
    max: Decimal | None = None
    unit: str = ""
    values: list[FeatureValueOut] = []


class OptionValueOut(Schema):
    id: int
    code: str
    label: str
    value_num: Decimal | None = None
    value_num_max: Decimal | None = None
    unit: str = ""


class OptionTypeOut(Schema):
    id: int
    code: str
    name: str
    display_type: str = "radio"
    swatch_type: str | None = None
    # Same facet widget contract as FeatureOut (F4).
    widget: str = "checkbox"
    min: Decimal | None = None
    max: Decimal | None = None
    unit: str = ""
    values: list[OptionValueOut] = []


class ProductPageOut(Schema):
    items: list[ProductListOut]
    count: int


class SuggestItemOut(Schema):
    """Lengvas autocomplete įrašas (Typesense hits + minimalus ORM
    enrichment). `name_html`/`sku_html` turi <mark> žymes."""
    id: int
    slug: str
    name: str
    name_html: str = ""
    sku: str = ""
    sku_html: str = ""
    brand_name: str = ""
    image_url: str | None = None
    price: MoneyOut | None = None
    compare_at_price: MoneyOut | None = None
    # Omnibus: mažiausia kaina per 30 d. iki dabartinės kainos (null – istorijos nėra).
    prior_price: MoneyOut | None = None
    discount_percent: int | None = None


class CatalogFacetsOut(Schema):
    categories: list[CategoryOut] = []
    brands: list[BrandOut] = []
    product_groups: list[ProductGroupOut] = []
    features: list[FeatureOut] = []
    option_types: list[OptionTypeOut] = []


class BackInStockSubscribeIn(Schema):
    email: str
    product_id: int | None = None
    variant_id: int | None = None
    channel: str = "normal"


class BackInStockSubscribeOut(Schema):
    status: str


class ActivityOut(Schema):
    id: int
    code: str
    slug: str = ""
    name: str
    parent_code: str | None = None
    short_description: str = ""
    image_url: str | None = None
    image_alt: str = ""
    product_count: int = 0
    visible: bool = True
    children: list["ActivityOut"] = []


class ActivityCategoryOut(Schema):
    slug: str
    name: str
    product_count: int


class ActivityBrandOut(Schema):
    slug: str
    name: str
    product_count: int


class ActivityDetailOut(ActivityOut):
    content_json: dict | None = None
    seo_title: str = ""
    seo_description: str = ""
    parent: ActivityOut | None = None
    top_categories: list[ActivityCategoryOut] = []
    top_brands: list[ActivityBrandOut] = []
    redirect_to_slug: str | None = None


ActivityOut.model_rebuild()
