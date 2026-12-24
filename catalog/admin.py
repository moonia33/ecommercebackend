from __future__ import annotations

from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db.models import F, IntegerField, Sum, Value
from django.db.models.functions import Coalesce
from django.forms.models import BaseInlineFormSet
from django.utils.html import format_html_join
from mptt.admin import DraggableMPTTAdmin

from api.admin_i18n import apply_language_code_choices

from .models import (
    ResponsiblePerson,
    SafetyTextTranslation,
    Activity,
    ActivityRule,
    ActivityTranslation,
    BackInStockSubscription,
    Badge,
    BadgeRule,
    BadgeTranslation,
    Brand,
    BrandTranslation,
    Category,
    CategoryFacet,
    CategoryTranslation,
    ContentBlock,
    ContentBlockTranslation,
    ContentRule,
    EnrichmentMatch,
    EnrichmentRule,
    EnrichmentRun,
    Feature,
    FeatureTranslation,
    FeatureValue,
    FeatureValueGroup,
    FeatureValueTranslation,
    InventoryItem,
    LegacyRedirect,
    OptionType,
    OptionTypeTranslation,
    OptionValue,
    OptionValueGroup,
    OptionValueTranslation,
    Product,
    ProductActivity,
    ProductBadge,
    ProductFeatureValue,
    ProductGroup,
    ProductGroupTranslation,
    ProductImage,
    ProductOptionType,
    ProductSlugRedirect,
    ProductTranslation,
    ShopAssortmentRule,
    ShopPriceList,
    ShopPriceRule,
    VariantShopPrice,
    TaxClass,
    TaxRate,
    Variant,
    VariantFeatureValue,
    VariantOptionValue,
    VariantPriceHistory,
    Warehouse,
    WarehouseTranslation,
)
from .widgets import TableEditorWidget, ToastUIMarkdownWidget


class CategoryTranslationInline(admin.StackedInline):
    model = CategoryTranslation
    extra = 0
    show_change_link = True

    fieldsets = (
        (None, {"fields": ("language_code", "name", "slug")}),
        ("Turinys", {"fields": ("description",)}),
        ("SEO", {"fields": ("seo_title", "seo_description", "seo_keywords")}),
    )

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())
        description = forms.CharField(
            required=False,
            widget=ToastUIMarkdownWidget(mode="wysiwyg", height="280px"),
        )

        class Meta:
            model = CategoryTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


class BrandTranslationInline(admin.StackedInline):
    model = BrandTranslation
    extra = 0
    show_change_link = True
    fields = (
        "language_code",
        "name",
        "slug",
        "description",
        "seo_title",
        "seo_description",
        "seo_keywords",
    )

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())

        class Meta:
            model = BrandTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


class CategoryFacetInline(admin.TabularInline):
    model = CategoryFacet
    extra = 0
    fields = ("code", "source", "widget", "order", "is_enabled")
    ordering = ("order", "code")


@admin.register(Category)
class CategoryAdmin(DraggableMPTTAdmin):
    list_display = ("tree_actions", "indented_title", "import_source", "import_code", "slug", "locker_excluded", "is_active")
    list_display_links = ("indented_title",)
    list_filter = ("is_active", "locker_excluded", "import_source")
    search_fields = ("name", "slug", "import_code")
    prepopulated_fields = {"slug": ("name",)}
    inlines = (CategoryTranslationInline, CategoryFacetInline)

    class Form(forms.ModelForm):
        description = forms.CharField(
            required=False,
            widget=ToastUIMarkdownWidget(mode="wysiwyg", height="520px"),
        )

        class Meta:
            model = Category
            fields = "__all__"

    form = Form

    fieldsets = (
        (None, {"fields": ("import_source", "import_code", "name", "slug", "parent", "is_active", "locker_excluded")}),
        ("Turinys", {"fields": ("description",)}),
        (
            "Media",
            {
                "fields": (
                    "hero_image",
                    "hero_image_url",
                    "hero_image_alt",
                    "menu_icon",
                    "menu_icon_url",
                    "menu_icon_alt",
                    "card_image",
                    "card_image_url",
                    "card_image_alt",
                )
            },
        ),
        ("SEO", {"fields": ("seo_title", "seo_description", "seo_keywords")}),
    )


@admin.register(Brand)
class BrandAdmin(admin.ModelAdmin):
    list_display = ("name", "import_source", "import_code", "slug", "is_active")
    list_filter = ("is_active", "import_source")
    search_fields = ("name", "slug", "import_code")
    prepopulated_fields = {"slug": ("name",)}
    inlines = (BrandTranslationInline,)

    class Form(forms.ModelForm):
        description = forms.CharField(
            required=False,
            widget=ToastUIMarkdownWidget(mode="wysiwyg", height="320px"),
        )

        class Meta:
            model = Brand
            fields = "__all__"

    form = Form

    fieldsets = (
        (None, {"fields": ("import_source", "import_code", "name", "slug", "is_active")}),
        ("Turinys", {"fields": ("description",)}),
        ("Media", {"fields": ("logo", "logo_url", "logo_alt")}),
        ("SEO", {"fields": ("seo_title", "seo_description", "seo_keywords")}),
        ("Gamintojas (GPSR)", {"fields": (
            "manufacturer_name", "manufacturer_address", "manufacturer_country",
            "manufacturer_email", "manufacturer_url", "responsible_person",
        )}),
    )
    autocomplete_fields = ("responsible_person",)


@admin.register(ResponsiblePerson)
class ResponsiblePersonAdmin(admin.ModelAdmin):
    list_display = ("name", "country_code", "email", "website")
    search_fields = ("name", "email")


@admin.register(SafetyTextTranslation)
class SafetyTextTranslationAdmin(admin.ModelAdmin):
    list_display = ("source_hash", "language_code", "is_manual", "updated_at")
    list_filter = ("language_code", "is_manual")
    search_fields = ("source_hash", "text")


class ProductTranslationInline(admin.StackedInline):
    model = ProductTranslation
    extra = 0
    show_change_link = True
    fieldsets = (
        (None, {"fields": ("language_code", "name", "slug")}),
        ("Turinys", {"fields": ("description",)}),
        ("SEO", {"fields": ("seo_title", "seo_description", "seo_keywords")}),
    )

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())
        description = forms.CharField(
            required=False,
            widget=ToastUIMarkdownWidget(mode="wysiwyg", height="320px"),
        )

        class Meta:
            model = ProductTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 0
    fields = ("image", "image_url", "alt_text", "sort_order", "variants",
              "ingest_status", "ingest_error")
    readonly_fields = ("ingest_status", "ingest_error")
    autocomplete_fields = ("variants",)


class ProductFeatureValueInline(admin.TabularInline):
    model = ProductFeatureValue
    extra = 0
    autocomplete_fields = ("feature", "feature_value")


class ProductOptionTypeInline(admin.TabularInline):
    model = ProductOptionType
    extra = 0


class VariantInlineForm(forms.ModelForm):
    sku = forms.CharField(required=False)

    class Meta:
        model = Variant
        fields = "__all__"


class VariantInlineFormSet(BaseInlineFormSet):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._product = self.instance

        # On the "add product" page the parent instance has no PK yet.
        # Accessing reverse relations (product.option_types) would raise:
        # ValueError: instance needs a primary key before this relationship can be used.
        if not getattr(self._product, "pk", None):
            self._product_option_types = []
            self._option_fields = []
            return

        self._product_option_types = list(
            self._product.option_types.select_related("option_type").order_by(
                "sort_order", "id"
            )
        )
        self._option_fields: list[tuple[OptionType, str]] = [
            (pot.option_type, f"opt_{pot.option_type_id}")
            for pot in self._product_option_types
        ]

    def add_fields(self, form, index):
        super().add_fields(form, index)

        for option_type, field_name in self._option_fields:
            # Field may already be declared on the form class via VariantInline.get_formset
            if field_name not in form.fields:
                form.fields[field_name] = forms.ModelChoiceField(
                    label=option_type.name or option_type.code,
                    queryset=OptionValue.objects.filter(
                        option_type=option_type, is_active=True
                    ).order_by("sort_order", "label"),
                    required=False,
                )

            if form.instance.pk:
                # Prefetch cache (VariantInline.get_queryset) — be
                # papildomos query per kiekvieną variantą/eilutę.
                existing = next(
                    (
                        r
                        for r in form.instance.option_values.all()
                        if r.option_type_id == option_type.id
                    ),
                    None,
                )
                if existing:
                    form.initial[field_name] = existing.option_value_id

    def clean(self):
        super().clean()
        if any(self.errors):
            return

        active_option_fields = list(self._option_fields)
        seen: dict[str, int] = {}

        for i, form in enumerate(self.forms):
            if not hasattr(form, "cleaned_data"):
                continue
            if self.can_delete and self._should_delete_form(form):
                continue

            # Skip completely empty extra rows
            if not form.instance.pk and not form.has_changed():
                continue

            # Enforce SKU presence (auto-generated later if blank)
            # Keep this validation light; we fill blanks in save().

            # If product has option types, enforce full selection and prevent duplicates.
            if active_option_fields:
                signature_parts: list[str] = []
                for option_type, field_name in active_option_fields:
                    ov = form.cleaned_data.get(field_name)
                    if ov is None:
                        raise ValidationError(
                            f"Variantui privaloma parinkti '{option_type.code}' reikšmę."
                        )
                    signature_parts.append(str(ov.pk))

                signature = "|".join(signature_parts)
                if signature in seen:
                    raise ValidationError(
                        "Negalima turėti dviejų variantų su ta pačia option kombinacija."
                    )
                seen[signature] = i

    def _generate_sku(self, base: str, option_values: list[OptionValue]) -> str:
        parts = [base] + [ov.code for ov in option_values if ov]
        candidate = "-".join([p for p in parts if p])
        if len(candidate) <= 64:
            return candidate

        # Fallback: keep base and append a compact hash
        import hashlib

        digest = hashlib.sha1(candidate.encode("utf-8")).hexdigest()[:10]
        trimmed_base = base[: (64 - 1 - len(digest))]
        return f"{trimmed_base}-{digest}"

    def save(self, commit=True):
        # Save variants first
        instances = super().save(commit=commit)

        option_type_ids = [
            pot.option_type_id for pot in self._product_option_types]

        for form in self.forms:
            if not hasattr(form, "cleaned_data"):
                continue
            if self.can_delete and self._should_delete_form(form):
                continue
            if not form.instance.pk and not form.has_changed():
                continue

            variant = form.instance
            if not variant.pk:
                continue

            selected_values: list[OptionValue] = []
            selected_by_type: dict[int, OptionValue] = {}
            for option_type, field_name in self._option_fields:
                ov = form.cleaned_data.get(field_name)
                if ov is not None:
                    selected_values.append(ov)
                    selected_by_type[option_type.id] = ov

            # If SKU is blank, auto-generate one from product SKU + option codes
            if not variant.sku:
                base = self._product.sku
                variant.sku = self._generate_sku(base, selected_values)

                # Ensure uniqueness by suffixing -2, -3 ... if needed
                if Variant.objects.exclude(pk=variant.pk).filter(sku=variant.sku).exists():
                    n = 2
                    while True:
                        suffix = f"-{n}"
                        sku_candidate = variant.sku
                        if len(sku_candidate) + len(suffix) > 64:
                            sku_candidate = sku_candidate[: (64 - len(suffix))]
                        sku_candidate = f"{sku_candidate}{suffix}"
                        if not Variant.objects.exclude(pk=variant.pk).filter(
                            sku=sku_candidate
                        ).exists():
                            variant.sku = sku_candidate
                            break
                        n += 1

                variant.save(update_fields=["sku"])

            # Remove option values for option types that are no longer enabled on product
            VariantOptionValue.objects.filter(variant=variant).exclude(
                option_type_id__in=option_type_ids
            ).delete()

            # Naudojam prefetch cache (get_queryset) vietoj atskiros
            # query per variantą.
            _option_type_ids = set(option_type_ids)
            existing = {
                v.option_type_id: v
                for v in variant.option_values.all()
                if v.option_type_id in _option_type_ids
            }

            for option_type, _field_name in self._option_fields:
                ov = selected_by_type.get(option_type.id)
                if ov is None:
                    VariantOptionValue.objects.filter(
                        variant=variant, option_type=option_type
                    ).delete()
                    continue

                current = existing.get(option_type.id)
                if current:
                    if current.option_value_id != ov.id:
                        current.option_value = ov
                        current.save(update_fields=["option_value"])
                else:
                    VariantOptionValue.objects.create(
                        variant=variant,
                        option_type=option_type,
                        option_value=ov,
                    )

        return instances


class VariantInline(admin.TabularInline):
    model = Variant
    extra = 0
    form = VariantInlineForm
    formset = VariantInlineFormSet

    def get_queryset(self, request):
        # option_values + jų tipai/reikšmės prefetch — formset'as naudoja
        # cache ir nedaro atskiros query kiekvienam variantui.
        return super().get_queryset(request).prefetch_related(
            "option_values__option_type",
            "option_values__option_value",
        )

    def get_formset(self, request, obj=None, **kwargs):
        # When editing an existing Product, declare dynamic opt_* fields on the form
        # class up-front. Otherwise, if get_fields() includes opt_* names, Django will
        # raise: FieldError: Unknown field(s) (opt_*) specified for Variant.
        if obj is not None and getattr(obj, "pk", None):
            product_option_types = list(
                obj.option_types.select_related("option_type").order_by(
                    "sort_order", "id"
                )
            )

            declared: dict[str, object] = {}
            for pot in product_option_types:
                option_type = pot.option_type
                field_name = f"opt_{option_type.id}"
                declared[field_name] = forms.ModelChoiceField(
                    label=option_type.name or option_type.code,
                    queryset=OptionValue.objects.filter(
                        option_type=option_type, is_active=True
                    ).order_by("sort_order", "label"),
                    required=False,
                )

            DynamicForm = type(
                "VariantInlineDynamicForm",
                (self.form,),
                declared,
            )
            kwargs["form"] = DynamicForm

        return super().get_formset(request, obj, **kwargs)

    def get_fields(self, request, obj=None):
        base_fields = [
            "sku",
            "barcode",
            "name",
            "price_eur",
            "is_active",
        ]

        if obj is None:
            return base_fields

        option_type_ids = list(
            obj.option_types.order_by("sort_order", "id").values_list(
                "option_type_id", flat=True
            )
        )
        dynamic_fields = [f"opt_{ot_id}" for ot_id in option_type_ids]
        return base_fields + dynamic_fields


class ProductBadgeInline(admin.TabularInline):
    model = ProductBadge
    extra = 0
    fields = ("badge", "source", "rule", "valid_until", "created_at")
    readonly_fields = ("rule", "created_at")
    autocomplete_fields = ("badge",)


class ProductActivityInline(admin.TabularInline):
    model = ProductActivity
    extra = 0
    fields = ("activity", "source", "rule", "created_at")
    readonly_fields = ("rule", "created_at")
    autocomplete_fields = ("activity",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("sku", "product_group_code", "name", "brand", "category", "group", "is_active")
    list_select_related = ("brand", "category", "group")
    list_filter = ("is_active", "is_gift_card", "import_source", "brand", "category", "group")
    search_fields = (
        "sku",
        "import_code",
        "product_group_code",
        "name",
        "slug",
        "translations__name",
        "brand__name",
        "category__name",
        "variants__sku",
        "variants__barcode",
        "variants__import_code",
    )
    prepopulated_fields = {"slug": ("name",)}
    autocomplete_fields = ("tax_class", "brand", "category", "group", "responsible_person")
    inlines = (
        ProductTranslationInline,
        ProductImageInline,
        ProductFeatureValueInline,
        ProductOptionTypeInline,
        ProductBadgeInline,
        ProductActivityInline,
        VariantInline,
    )

    class Media:
        js = ("catalog/admin/cascade.js",)

    class Form(forms.ModelForm):
        description = forms.CharField(
            required=False,
            widget=ToastUIMarkdownWidget(mode="wysiwyg", height="520px"),
        )

        class Meta:
            model = Product
            fields = "__all__"

    form = Form

    fieldsets = (
        (None, {"fields": ("import_source", "import_code", "product_group_code", "sku", "name", "slug", "is_active", "is_gift_card")}),
        ("Klasifikacija", {
         "fields": ("brand", "category", "group", "tax_class", "responsible_person")}),
        ("Turinys", {"fields": ("description",)}),
        ("SEO", {"fields": ("seo_title", "seo_description", "seo_keywords")}),
        ("Meta", {"fields": ("created_at", "updated_at")}),
    )

    readonly_fields = ("created_at", "updated_at")


@admin.register(TaxClass)
class TaxClassAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "is_active")
    list_filter = ("is_active",)
    search_fields = ("code", "name")
    ordering = ("sort_order", "code")


@admin.register(TaxRate)
class TaxRateAdmin(admin.ModelAdmin):
    list_display = ("country_code", "tax_class", "rate",
                    "valid_from", "valid_to", "is_active")
    list_filter = ("country_code", "tax_class", "is_active")
    search_fields = ("country_code", "tax_class__code", "tax_class__name")
    ordering = ("country_code", "tax_class__code", "-valid_from")
    autocomplete_fields = ("tax_class",)


class FeatureValueInline(admin.TabularInline):
    model = FeatureValue
    extra = 0


class FeatureTranslationInline(admin.StackedInline):
    model = FeatureTranslation
    extra = 0
    show_change_link = True

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())

        class Meta:
            model = FeatureTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


@admin.register(Feature)
class FeatureAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "is_filterable",
                    "allows_multiple", "recommendation_boost", "is_active")
    # is_filterable perjungimas tiesiai iš sąrašo — spec-only features
    # (sudėtis, material-fabrics) nereikia atidarinėti po vieną.
    list_editable = ("is_filterable",)
    list_filter = ("is_filterable", "allows_multiple",
                   "recommendation_boost", "is_active")
    search_fields = ("code", "name")
    ordering = ("sort_order", "code")
    inlines = (FeatureTranslationInline, FeatureValueInline)


class OptionValueInline(admin.TabularInline):
    model = OptionValue
    extra = 0


class OptionTypeTranslationInline(admin.StackedInline):
    model = OptionTypeTranslation
    extra = 0
    show_change_link = True

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())

        class Meta:
            model = OptionTypeTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


@admin.register(OptionType)
class OptionTypeAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "display_type", "swatch_type", "is_active")
    list_filter = ("is_active",)
    search_fields = ("code", "name")
    ordering = ("sort_order", "code")
    inlines = (OptionTypeTranslationInline, OptionValueInline)


class FeatureValueTranslationInline(admin.StackedInline):
    model = FeatureValueTranslation
    extra = 0
    show_change_link = True

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())

        class Meta:
            model = FeatureValueTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


@admin.register(FeatureValue)
class FeatureValueAdmin(admin.ModelAdmin):
    list_display = ("feature", "value", "sort_order", "is_active")
    list_filter = ("is_active", "feature")
    search_fields = ("value", "feature__code", "feature__name")
    autocomplete_fields = ("feature",)
    inlines = (FeatureValueTranslationInline,)

    def get_search_results(self, request, queryset, search_term):
        # Kaskada iš inline formų: admin_cascade.js perduoda
        # ?feature_id=N → rodomos tik to feature reikšmės.
        feature_id = (request.GET.get("feature_id") or "").strip()
        if feature_id.isdigit():
            queryset = queryset.filter(feature_id=int(feature_id))
        return super().get_search_results(request, queryset, search_term)


class OptionValueTranslationInline(admin.StackedInline):
    model = OptionValueTranslation
    extra = 0
    show_change_link = True

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())

        class Meta:
            model = OptionValueTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


@admin.register(OptionValue)
class OptionValueAdmin(admin.ModelAdmin):
    list_display = ("option_type", "code", "label", "sort_order", "is_active")
    list_filter = ("is_active", "option_type")
    search_fields = ("code", "label", "option_type__code", "option_type__name")
    autocomplete_fields = ("option_type",)
    inlines = (OptionValueTranslationInline,)

    def get_search_results(self, request, queryset, search_term):
        # Kaskada iš inline formų (option_type→option_value).
        option_type_id = (request.GET.get("option_type_id") or "").strip()
        if option_type_id.isdigit():
            queryset = queryset.filter(option_type_id=int(option_type_id))
        return super().get_search_results(request, queryset, search_term)


@admin.register(FeatureValueGroup)
class FeatureValueGroupAdmin(admin.ModelAdmin):
    list_display = (
        "feature", "code", "label", "min_value", "max_value",
        "member_count", "sort_order", "is_active",
    )
    list_filter = ("is_active", "feature")
    search_fields = ("code", "label", "feature__code", "feature__name")
    autocomplete_fields = ("feature",)
    filter_horizontal = ("values",)
    ordering = ("feature", "sort_order", "code")

    actions = ("auto_assign_by_range",)

    @admin.display(description="Values")
    def member_count(self, obj):
        return obj.values.count()

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("values")

    def auto_assign_by_range(self, request, queryset):
        from catalog.services.value_groups import auto_assign_feature_group

        total = 0
        skipped = 0
        for group in queryset:
            added = auto_assign_feature_group(group)
            total += added
            if group.min_value is None and group.max_value is None:
                skipped += 1
        msg = f"Auto-assigned {total} value(s) into {queryset.count()} group(s)."
        if skipped:
            msg += f" {skipped} group(s) skipped (no min/max bounds set)."
        self.message_user(request, msg)

    auto_assign_by_range.short_description = (
        "Auto-assign values whose range fits within bounds"
    )


@admin.register(OptionValueGroup)
class OptionValueGroupAdmin(admin.ModelAdmin):
    list_display = (
        "option_type", "code", "label", "min_value", "max_value",
        "member_count", "sort_order", "is_active",
    )
    list_filter = ("is_active", "option_type")
    search_fields = ("code", "label", "option_type__code", "option_type__name")
    autocomplete_fields = ("option_type",)
    filter_horizontal = ("values",)
    ordering = ("option_type", "sort_order", "code")

    actions = ("auto_assign_by_range",)

    @admin.display(description="Values")
    def member_count(self, obj):
        return obj.values.count()

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("values")

    def auto_assign_by_range(self, request, queryset):
        from catalog.services.value_groups import auto_assign_option_group

        total = 0
        skipped = 0
        for group in queryset:
            added = auto_assign_option_group(group)
            total += added
            if group.min_value is None and group.max_value is None:
                skipped += 1
        msg = f"Auto-assigned {total} value(s) into {queryset.count()} group(s)."
        if skipped:
            msg += f" {skipped} group(s) skipped (no min/max bounds set)."
        self.message_user(request, msg)

    auto_assign_by_range.short_description = (
        "Auto-assign values whose range overlaps bounds"
    )


class VariantOptionValueInline(admin.TabularInline):
    model = VariantOptionValue
    extra = 0
    # Raw <select> čia render'intų ~2k option'ų per eilutę — autocomplete
    # laiko puslapį lengvą; kaskada option_type→option_value per JS.
    autocomplete_fields = ("option_type", "option_value")


class VariantFeatureValueInline(admin.TabularInline):
    model = VariantFeatureValue
    extra = 0
    # Tas pats — ~4.7k feature values kiekvienai eilutei be autocomplete.
    autocomplete_fields = ("feature", "feature_value")


class InventoryItemInline(admin.TabularInline):
    model = InventoryItem
    extra = 0
    autocomplete_fields = ("warehouse",)
    fields = ("warehouse", "qty_on_hand", "qty_reserved", "cost_eur")


@admin.register(Variant)
class VariantAdmin(admin.ModelAdmin):
    list_display = (
        "sku",
        "barcode",
        "product",
        "option_values_display",
        "price_eur",
        "cost_eur",
        "stock_available",
        "is_active",
    )
    # `product` kaip tiesioginis filtras render'intų ~20k produktų
    # dropdown'ą — naudojam brand/category; paieška randa ir pagal
    # product sku/name/import kodą.
    list_filter = (
        "is_active",
        "sold_as_pack",
        "product__brand",
        "product__category",
        "product__is_gift_card",
    )
    search_fields = (
        "sku",
        "name",
        "barcode",
        "pack_barcode",
        "import_code",
        "product__sku",
        "product__name",
        "product__import_code",
        "product_group_code",
        "option_values__option_value__label",
        "option_values__option_value__code",
        "option_values__option_type__code",
        "option_values__option_type__name",
    )
    ordering = ("sku",)
    readonly_fields = ("variant_images_display",)
    # `product` raw select = ~20k <option> per change forma — autocomplete.
    autocomplete_fields = ("product",)
    fields = (
        "import_source", "import_code", "product_group_code",
        "product", "sku", "barcode", "name", "price_eur", "cost_eur",
        "weight_g", "length_cm", "width_cm", "height_cm", "is_active",
        "sold_as_pack", "pack_quantity", "trade_pack_qty", "pack_unit",
        "pack_barcode", "pack_price_eur", "pack_purchase_price_eur",
        "variant_images_display",
    )
    inlines = (VariantOptionValueInline, VariantFeatureValueInline, InventoryItemInline)

    class Media:
        js = ("catalog/admin/cascade.js",)

    @admin.display(description="Varianto nuotraukos")
    def variant_images_display(self, obj):
        images = list(obj.variant_images.all())
        if not images:
            return "—"
        return format_html_join(
            ", ",
            '<a href="{}#productimage-tab">{}</a>',
            ((f"/admin/catalog/product/{obj.product_id}/change/", img.alt_text or img.image_url or img.id) for img in images),
        )

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        qs = qs.select_related("product").prefetch_related(
            "option_values__option_type",
            "option_values__option_value",
        )
        available_expr = Coalesce(
            Sum(
                F("inventory_items__qty_on_hand") -
                F("inventory_items__qty_reserved"),
                output_field=IntegerField(),
            ),
            Value(0),
        )
        return qs.annotate(_stock_available=available_expr)

    @admin.display(description="Options")
    def option_values_display(self, obj: Variant) -> str:
        # get_queryset jau prefetch'ina option_values__option_type/value —
        # .all() naudoja cache (select_related čia darytų N+1).
        rows = list(obj.option_values.all())
        parts = []
        for r in rows:
            parts.append(f"{r.option_type.code}:{r.option_value.label}")
        return ", ".join(parts)

    @admin.display(description="Stock (available)")
    def stock_available(self, obj: Variant) -> int:
        # Sum across warehouses.
        annotated = getattr(obj, "_stock_available", None)
        if annotated is not None:
            return int(annotated)
        return 0


class WarehouseTranslationInline(admin.TabularInline):
    model = WarehouseTranslation
    extra = 0

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())

        class Meta:
            model = WarehouseTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "name",
        "kind",
        "country_code",
        "city",
        "dispatch_days_min",
        "dispatch_days_max",
        "fulfillment_route",
            "is_active",
    )
    list_filter = ("is_active", "kind", "fulfillment_route", "country_code")
    search_fields = ("code", "name", "city")
    ordering = ("sort_order", "code")
    inlines = (WarehouseTranslationInline,)


@admin.register(InventoryItem)
class InventoryItemAdmin(admin.ModelAdmin):
    list_display = (
        "variant",
        "warehouse",
        "offer_visibility",
        "condition_grade",
        "offer_priority",
        "never_discount",
        "offer_price_override_eur",
        "offer_discount_percent",
        "qty_on_hand",
        "qty_reserved",
        "qty_available",
        "cost_eur",
        "updated_at",
    )
    list_filter = ("warehouse", "offer_visibility", "condition_grade", "never_discount")
    search_fields = (
        "variant__sku",
        "variant__product__sku",
        "variant__product__name",
        "warehouse__code",
        "warehouse__name",
    )
    autocomplete_fields = ("variant", "warehouse")

    @admin.display(description="Available")
    def qty_available(self, obj: InventoryItem) -> int:
        return obj.qty_available


class ProductGroupTranslationInline(admin.StackedInline):
    model = ProductGroupTranslation
    extra = 0
    prepopulated_fields = {"slug": ("name",)}


@admin.register(ProductGroup)
class ProductGroupAdmin(admin.ModelAdmin):
    inlines = [ProductGroupTranslationInline]
    list_display = ("code", "name", "is_active")
    list_filter = ("is_active",)
    search_fields = ("code", "name")


@admin.register(BackInStockSubscription)
class BackInStockSubscriptionAdmin(admin.ModelAdmin):
    list_display = ("email", "channel", "product", "variant", "is_active", "created_at", "notified_at")
    list_filter = ("channel", "is_active")
    search_fields = ("email", "product__sku", "product__name", "variant__sku")
    autocomplete_fields = ("product", "variant")


class ContentBlockTranslationInline(admin.StackedInline):
    model = ContentBlockTranslation
    extra = 0
    show_change_link = True

    fieldsets = (
        (None, {"fields": ("language_code", "title")}),
        ("Turinys", {"fields": ("markdown", "payload")}),
    )

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())
        markdown = forms.CharField(
            required=False,
            widget=ToastUIMarkdownWidget(mode="wysiwyg", height="360px"),
        )

        payload = forms.JSONField(
            required=False,
            widget=TableEditorWidget(),
        )

        class Meta:
            model = ContentBlockTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


@admin.register(ContentBlock)
class ContentBlockAdmin(admin.ModelAdmin):
    list_display = ("key", "type", "placement", "priority", "is_active", "valid_from", "valid_to")
    list_filter = ("is_active", "type", "placement")
    search_fields = ("key",)

    inlines = (ContentBlockTranslationInline,)

    fieldsets = (
        (None, {"fields": ("key", "type", "placement", "is_active", "priority")}),
        ("Galiojimas", {"fields": ("valid_from", "valid_to")}),
    )


@admin.register(ContentRule)
class ContentRuleAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "content_block",
        "priority",
        "is_active",
        "is_exclusive",
        "channel",
        "brand",
        "category",
        "include_descendants",
        "product_group",
        "product",
        "valid_from",
        "valid_to",
    )
    list_filter = ("is_active", "is_exclusive", "channel", "brand")
    search_fields = ("content_block__key",)
    autocomplete_fields = ("content_block", "brand", "category", "product_group", "product")


@admin.register(ContentBlockTranslation)
class ContentBlockTranslationAdmin(admin.ModelAdmin):
    list_display = ("content_block", "language_code", "title")
    list_filter = ("language_code",)
    search_fields = ("content_block__key", "title")
    autocomplete_fields = ("content_block",)

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())
        markdown = forms.CharField(
            required=False,
            widget=ToastUIMarkdownWidget(mode="wysiwyg", height="520px"),
        )
        payload = forms.JSONField(
            required=False,
            widget=TableEditorWidget(),
            help_text="Naudojama tik kai ContentBlock.type=table (redaguokite kaip lentelę).",
        )

        class Meta:
            model = ContentBlockTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form

@admin.register(EnrichmentRule)
class EnrichmentRuleAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "name",
        "feature",
        "matcher_type",
        "priority",
        "is_active",
        "brand",
        "category",
        "product_group",
        "updated_at",
    )
    list_filter = ("is_active", "matcher_type", "feature")
    search_fields = ("name", "pattern", "value_template", "fixed_value")
    autocomplete_fields = ("feature", "brand", "category", "product_group")
    ordering = ("-priority", "id")

    actions = ("run_selected_dry_run", "run_selected_apply")

    def run_selected_dry_run(self, request, queryset):
        from catalog.enrichment import apply_enrichment_rules

        rule_ids = list(queryset.values_list("id", flat=True))
        run, result = apply_enrichment_rules(
            dry_run=True,
            rule_ids=rule_ids,
            triggered_by=request.user,
        )
        self.message_user(
            request,
            (
                "Dry-run done. "
                f"run_id={run.id}, processed_products={result.processed_products}, "
                f"matched={result.matched}, assigned={result.assigned}, "
                f"created_feature_values={result.created_feature_values}, "
                f"skipped_existing={result.skipped_existing}, skipped_conflict={result.skipped_conflict}"
            ),
        )

    run_selected_dry_run.short_description = "Run selected rules (dry-run)"

    def run_selected_apply(self, request, queryset):
        from catalog.enrichment import apply_enrichment_rules

        rule_ids = list(queryset.values_list("id", flat=True))
        run, result = apply_enrichment_rules(
            dry_run=False,
            rule_ids=rule_ids,
            triggered_by=request.user,
        )
        self.message_user(
            request,
            (
                "Apply done. "
                f"run_id={run.id}, processed_products={result.processed_products}, "
                f"matched={result.matched}, assigned={result.assigned}, "
                f"created_feature_values={result.created_feature_values}, "
                f"skipped_existing={result.skipped_existing}, skipped_conflict={result.skipped_conflict}"
            ),
        )

    run_selected_apply.short_description = "Run selected rules (apply)"


@admin.register(EnrichmentRun)
class EnrichmentRunAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "status",
        "dry_run",
        "triggered_by",
        "started_at",
        "finished_at",
    )
    list_filter = ("status", "dry_run")
    search_fields = ("id", "error")
    autocomplete_fields = ("triggered_by",)
    readonly_fields = (
        "status",
        "dry_run",
        "triggered_by",
        "started_at",
        "finished_at",
        "summary",
        "error",
    )


@admin.register(EnrichmentMatch)
class EnrichmentMatchAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "run",
        "rule",
        "product",
        "action",
        "matched_field",
        "extracted_value",
        "created_at",
    )
    list_filter = ("action", "matched_field")
    search_fields = (
        "product__sku",
        "product__name",
        "matched_text",
        "extracted_value",
    )
    autocomplete_fields = ("run", "rule", "product")
    readonly_fields = (
        "run",
        "rule",
        "product",
        "action",
        "matched_field",
        "matched_text",
        "extracted_value",
        "created_at",
    )


@admin.register(ShopAssortmentRule)
class ShopAssortmentRuleAdmin(admin.ModelAdmin):
    list_display = ("shop", "scope", "priority", "is_active", "product", "category", "brand", "product_group")
    list_filter = ("shop", "scope", "is_active")
    search_fields = ("shop__code", "product__sku", "product__name", "category__name", "brand__name", "product_group__code")
    autocomplete_fields = ("shop", "product", "category", "brand", "product_group")
    ordering = ("shop", "-priority", "id")


class ShopPriceRuleInline(admin.TabularInline):
    model = ShopPriceRule
    extra = 0
    autocomplete_fields = ("product", "variant", "category", "brand", "product_group")


@admin.register(ShopPriceList)
class ShopPriceListAdmin(admin.ModelAdmin):
    list_display = ("shop", "code", "name", "channel_type", "customer_group", "priority", "is_active")
    list_filter = ("shop", "channel_type", "is_active")
    search_fields = ("shop__code", "code", "name", "customer_group__code")
    autocomplete_fields = ("shop", "customer_group")
    inlines = (ShopPriceRuleInline,)


@admin.register(ShopPriceRule)
class ShopPriceRuleAdmin(admin.ModelAdmin):
    list_display = ("price_list", "rule_type", "priority", "is_active", "variant", "product")
    list_filter = ("price_list__shop", "price_list", "rule_type", "is_active")
    search_fields = ("price_list__code", "variant__sku", "product__sku", "product__name")
    autocomplete_fields = ("price_list", "product", "variant", "category", "brand", "product_group")


@admin.register(VariantShopPrice)
class VariantShopPriceAdmin(admin.ModelAdmin):
    list_display = ("shop", "variant", "net_amount", "source", "price_locked", "is_active", "updated_at")
    list_filter = ("shop", "source", "price_locked", "is_active")
    search_fields = ("shop__code", "variant__sku", "variant__product__sku", "variant__product__name")
    autocomplete_fields = ("shop", "variant")
    readonly_fields = ("created_at", "updated_at")


@admin.register(LegacyRedirect)
class LegacyRedirectAdmin(admin.ModelAdmin):
    list_display = ("old_path", "language_code", "target_type", "product", "category", "brand", "hits", "last_hit_at")
    list_filter = ("source", "target_type", "language_code", "shop")
    search_fields = ("old_path", "legacy_id", "product__sku", "target_slug", "target_path")
    raw_id_fields = ("product", "category", "brand")
    readonly_fields = ("hits", "last_hit_at", "created_at", "updated_at")


@admin.register(ProductSlugRedirect)
class ProductSlugRedirectAdmin(admin.ModelAdmin):
    list_display = ("slug", "language_code", "product", "created_at")
    list_filter = ("language_code",)
    search_fields = ("slug", "product__sku", "product__name")
    raw_id_fields = ("product",)


class BadgeTranslationInline(admin.TabularInline):
    model = BadgeTranslation
    extra = 0


class BadgeProductInline(admin.TabularInline):
    model = ProductBadge
    extra = 1
    fields = ("product", "source", "rule", "valid_until", "created_at")
    readonly_fields = ("rule", "created_at")
    autocomplete_fields = ("product",)
    verbose_name = "Priskirta prekė"
    verbose_name_plural = "Priskirtos prekės (rankiniu būdu galima pridėti bet kiek)"


@admin.register(Badge)
class BadgeAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "style", "priority", "is_active", "valid_from", "valid_to", "products")
    list_filter = ("is_active", "style")
    search_fields = ("code", "name", "translations__name")
    inlines = (BadgeTranslationInline, BadgeProductInline)

    @admin.display(description="Prekės")
    def products(self, obj):
        return obj.product_links.values("product_id").distinct().count()


@admin.register(BadgeRule)
class BadgeRuleAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "badge", "is_active", "brand", "category", "sku_prefix", "feature", "assigned", "updated_at")
    list_filter = ("is_active", "badge")
    search_fields = ("name", "pattern", "sku_prefix")
    autocomplete_fields = ("badge", "brand", "category", "product_group", "feature", "feature_value", "warehouse")
    actions = ("run_selected_dry_run", "run_selected_apply")
    fieldsets = (
        (None, {"fields": ("name", "badge", "is_active")}),
        ("Kur", {"fields": ("brand", "category", "include_descendants", "product_group", "sku_prefix")}),
        ("Feature (pvz. iš enrichment)", {"fields": ("feature", "feature_value")}),
        ("Tekstas", {"fields": ("matcher_type", "pattern", "match_in_name", "match_in_description", "match_in_sku")}),
        ("Likutis / kaina / naujumas", {"fields": ("in_stock_only", "warehouse", "discounted_only", "created_within_days")}),
    )

    @admin.display(description="Priskirta")
    def assigned(self, obj):
        return obj.assignments.count()

    def _run(self, request, queryset, *, dry_run: bool):
        from catalog.badges import apply_badge_rules

        result = apply_badge_rules(rule_ids=queryset.values_list("id", flat=True), dry_run=dry_run)
        prefix = "Dry-run" if dry_run else "Pritaikyta"
        self.message_user(
            request,
            f"{prefix}: atitinka {sum(result.matched.values())}, pridėtų {result.added}, nuimtų {result.removed}.",
        )

    @admin.action(description="Badge taisyklės: dry-run")
    def run_selected_dry_run(self, request, queryset):
        self._run(request, queryset, dry_run=True)

    @admin.action(description="Badge taisyklės: pritaikyti")
    def run_selected_apply(self, request, queryset):
        self._run(request, queryset, dry_run=False)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        from catalog.badges import apply_badge_rules

        apply_badge_rules(rule_ids=[obj.id])

    def delete_queryset(self, request, queryset):
        from catalog.badges import reindex_products

        ids = list(ProductBadge.objects.filter(rule__in=queryset).values_list("product_id", flat=True))
        super().delete_queryset(request, queryset)
        reindex_products(ids)

    def delete_model(self, request, obj):
        from catalog.badges import reindex_products

        ids = list(obj.assignments.values_list("product_id", flat=True))
        super().delete_model(request, obj)
        reindex_products(ids)


class ActivityTranslationInline(admin.StackedInline):
    model = ActivityTranslation
    extra = 0
    prepopulated_fields = {"slug": ("name",)}


@admin.register(Activity)
class ActivityAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "parent", "is_active", "sort_order", "min_products", "products")
    list_filter = ("is_active", "parent")
    search_fields = ("code", "name")
    prepopulated_fields = {"code": ("name",)}
    autocomplete_fields = ("parent",)
    inlines = (ActivityTranslationInline,)

    @admin.display(description="Prekės")
    def products(self, obj):
        from catalog.activities import activity_product_counts

        return activity_product_counts().get(obj.id, 0)


@admin.register(ActivityRule)
class ActivityRuleAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "activity", "is_active", "sku_prefix", "pattern", "assigned", "updated_at")
    list_filter = ("is_active", "activity")
    search_fields = ("name", "pattern", "sku_prefix")
    autocomplete_fields = ("activity", "categories", "exclude_categories", "brands", "product_group", "feature", "feature_value")
    actions = ("run_selected_dry_run", "run_selected_apply")
    fieldsets = (
        (None, {"fields": ("name", "activity", "is_active")}),
        ("Kur (sąraše – bet kuris; skirtingos sąlygos – visos)", {"fields": ("categories", "include_descendants", "exclude_categories", "brands", "product_group", "sku_prefix")}),
        ("Feature", {"fields": ("feature", "feature_value")}),
        ("Tekstas", {"fields": ("matcher_type", "pattern", "match_in_name", "match_in_description")}),
    )

    @admin.display(description="Priskirta")
    def assigned(self, obj):
        return obj.assignments.count()

    def _run(self, request, queryset, *, dry_run: bool):
        from catalog.activities import apply_activity_rules

        result = apply_activity_rules(rule_ids=queryset.values_list("id", flat=True), dry_run=dry_run)
        prefix = "Dry-run" if dry_run else "Pritaikyta"
        self.message_user(
            request,
            f"{prefix}: atitinka {sum(result.matched.values())}, pridėtų {result.added}, nuimtų {result.removed}.",
        )

    @admin.action(description="Veiklų taisyklės: dry-run")
    def run_selected_dry_run(self, request, queryset):
        self._run(request, queryset, dry_run=True)

    @admin.action(description="Veiklų taisyklės: pritaikyti")
    def run_selected_apply(self, request, queryset):
        self._run(request, queryset, dry_run=False)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        from catalog.activities import apply_activity_rules

        apply_activity_rules(rule_ids=[form.instance.id])

    def delete_queryset(self, request, queryset):
        from catalog.badges import reindex_products

        ids = list(ProductActivity.objects.filter(rule__in=queryset).values_list("product_id", flat=True))
        super().delete_queryset(request, queryset)
        reindex_products(ids)

    def delete_model(self, request, obj):
        from catalog.badges import reindex_products

        ids = list(obj.assignments.values_list("product_id", flat=True))
        super().delete_model(request, obj)
        reindex_products(ids)



@admin.register(VariantPriceHistory)
class VariantPriceHistoryAdmin(admin.ModelAdmin):
    list_display = ("variant", "shop", "channel", "unit_net", "prior_unit_net", "valid_from", "valid_to")
    list_filter = ("shop", "channel")
    search_fields = ("variant__sku",)
    raw_id_fields = ("variant",)
    date_hierarchy = "valid_from"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
