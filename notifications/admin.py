from django.contrib import admin

from .models import EmailTemplate, OutboundEmail, PlunkEvent


@admin.register(EmailTemplate)
class EmailTemplateAdmin(admin.ModelAdmin):
    list_display = ("key", "language_code", "name", "is_active", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("key", "name", "subject")
    ordering = ("key", "language_code")


@admin.register(OutboundEmail)
class OutboundEmailAdmin(admin.ModelAdmin):
    list_display = ("to_email", "template_key",
                    "status", "created_at", "sent_at")
    list_filter = ("status", "template_key")
    search_fields = ("to_email", "subject", "template_key")
    ordering = ("-created_at",)

    readonly_fields = (
        "to_email",
        "template_key",
        "subject",
        "body_text",
        "body_html",
        "status",
        "error_message",
        "created_at",
        "sent_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(PlunkEvent)
class PlunkEventAdmin(admin.ModelAdmin):
    list_display = ("event", "email", "shop", "status", "attempts", "created_at", "sent_at")
    list_filter = ("status", "event", "shop")
    search_fields = ("email", "event", "dedupe_key")
    ordering = ("-id",)
    readonly_fields = ("uuid", "shop", "event", "email", "subscribed", "data", "dedupe_key", "collapse_key",
                       "status", "attempts", "next_attempt_at", "last_error", "created_at", "sent_at")

    def has_add_permission(self, request):
        return False
