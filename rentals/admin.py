from django.contrib import admin

from .models import (
    RentalBlackout,
    RentalBooking,
    RentalBookingEvent,
    RentalItem,
    RentalItemImage,
    RentalPrice,
    RentalSettings,
    RentalUnit,
)


@admin.register(RentalSettings)
class RentalSettingsAdmin(admin.ModelAdmin):
    list_display = ("shop", "is_enabled", "open_time", "close_time", "pickup_address")


class RentalPriceInline(admin.TabularInline):
    model = RentalPrice
    extra = 0


class RentalUnitInline(admin.TabularInline):
    model = RentalUnit
    extra = 0


class RentalItemImageInline(admin.TabularInline):
    model = RentalItemImage
    extra = 0


@admin.register(RentalItem)
class RentalItemAdmin(admin.ModelAdmin):
    list_display = ("name", "shop", "is_active", "deposit_gross", "sort_order")
    list_filter = ("shop", "is_active")
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}
    raw_id_fields = ("source_product",)
    inlines = [RentalPriceInline, RentalUnitInline, RentalItemImageInline]


@admin.register(RentalBlackout)
class RentalBlackoutAdmin(admin.ModelAdmin):
    list_display = ("shop", "starts_on", "ends_on", "reason")


class RentalBookingEventInline(admin.TabularInline):
    model = RentalBookingEvent
    extra = 0
    readonly_fields = ("kind", "message", "payload", "user", "created_at")
    can_delete = False


@admin.register(RentalBooking)
class RentalBookingAdmin(admin.ModelAdmin):
    list_display = ("id", "item", "unit", "status", "pickup_at", "return_at", "customer_name", "order")
    list_filter = ("status", "shop", "item")
    search_fields = ("customer_name", "customer_email", "customer_phone", "order__id")
    raw_id_fields = ("order", "user", "created_by")
    readonly_fields = ("created_at", "updated_at")
    inlines = [RentalBookingEventInline]

    def has_delete_permission(self, request, obj=None):
        return False
