from __future__ import annotations

from django import forms
from django.contrib import admin

from api.admin_i18n import apply_language_code_choices
from .models import (
    PaymentMethod,
    PaymentMethodTranslation,
    ShopMontonioConfig,
    ShopPaymentMethodPolicy,
)


class PaymentMethodTranslationInline(admin.TabularInline):
    model = PaymentMethodTranslation
    extra = 0

    class Form(forms.ModelForm):
        language_code = forms.ChoiceField(choices=())

        class Meta:
            model = PaymentMethodTranslation
            fields = "__all__"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            apply_language_code_choices(self, exclude_default=True)

    form = Form


@admin.register(PaymentMethod)
class PaymentMethodAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "name",
        "kind",
        "provider",
        "image",
        "is_active",
        "country_code",
        "sort_order",
        "updated_at",
    )
    list_filter = ("is_active", "kind", "provider", "country_code")
    search_fields = ("code", "name")
    ordering = ("sort_order", "code")
    filter_horizontal = ("allowed_shipping_methods",)
    inlines = (PaymentMethodTranslationInline,)


@admin.register(ShopPaymentMethodPolicy)
class ShopPaymentMethodPolicyAdmin(admin.ModelAdmin):
    list_display = ("shop", "payment_method", "country_code", "is_active", "name_override", "sort_order_override")
    list_filter = ("shop", "is_active", "country_code")
    search_fields = ("shop__code", "payment_method__code", "payment_method__name")
    autocomplete_fields = ("shop", "payment_method")


@admin.register(ShopMontonioConfig)
class ShopMontonioConfigAdmin(admin.ModelAdmin):
    list_display = ("shop", "is_active", "access_key_masked", "api_url", "return_url", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("shop__code", "shop__name")
    autocomplete_fields = ("shop",)
    readonly_fields = ("created_at", "updated_at")

    @admin.display(description="Access key")
    def access_key_masked(self, obj: ShopMontonioConfig) -> str:
        ak = (obj.access_key or "").strip()
        if not ak:
            return "—"
        return f"{ak[:6]}…{ak[-4:]}" if len(ak) > 10 else "***"
