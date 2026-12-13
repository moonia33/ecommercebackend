from __future__ import annotations

from django.contrib import admin, messages

from .models import (
    GiftCardAct,
    Invoice,
    InvoiceLine,
    InvoiceSeries,
    ShopBillingProfile,
)
from .services import (
    ensure_gift_card_act_pdf,
    ensure_invoice_pdf,
    send_gift_card_act_emails,
    send_invoice_email,
)


class InvoiceLineInline(admin.TabularInline):
    model = InvoiceLine
    extra = 0
    can_delete = False
    fields = ("line_type", "name", "sku", "qty",
              "unit_net", "vat_rate", "total_gross")
    readonly_fields = fields
    max_num = 0


@admin.register(ShopBillingProfile)
class ShopBillingProfileAdmin(admin.ModelAdmin):
    list_display = ("shop", "legal_name", "company_code",
                    "invoice_prefix", "credit_prefix", "gift_card_act_prefix",
                    "number_digits", "accounting_email")
    search_fields = ("shop__name", "shop__code", "legal_name")


@admin.register(InvoiceSeries)
class InvoiceSeriesAdmin(admin.ModelAdmin):
    list_display = ("shop", "kind", "year", "next_number")
    list_filter = ("kind", "year")


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("number", "kind", "status", "order",
                    "issue_date", "emailed_at")
    list_filter = ("kind", "status", "issue_date")
    search_fields = ("number", "order__id")
    readonly_fields = ("number", "kind", "order", "shop", "credit_of",
                       "issue_date", "currency", "language_code",
                       "seller", "buyer", "totals", "pdf", "emailed_at",
                       "issued_at", "created_at")
    inlines = [InvoiceLineInline]
    actions = ["regenerate_pdf", "resend_email"]

    @admin.action(description="Persiųsti sąskaitą el. paštu")
    def resend_email(self, request, queryset):
        sent = 0
        for inv in queryset:
            if send_invoice_email(inv):
                sent += 1
        self.message_user(request, f"Persiųsta sąskaitų: {sent}",
                          level=messages.SUCCESS)

    @admin.action(description="Sugeneruoti PDF iš naujo (jei trūksta)")
    def regenerate_pdf(self, request, queryset):
        done = 0
        for inv in queryset.filter(pdf=""):
            ensure_invoice_pdf(inv)
            done += 1
        self.message_user(request, f"Sugeneruota PDF: {done}",
                          level=messages.SUCCESS)


@admin.register(GiftCardAct)
class GiftCardActAdmin(admin.ModelAdmin):
    list_display = ("number", "order", "issue_date", "total", "currency",
                    "emailed_at", "accounting_emailed_at")
    list_filter = ("issue_date",)
    search_fields = ("number", "order__id")
    readonly_fields = ("number", "order", "shop", "issue_date", "currency",
                       "language_code", "seller", "buyer", "items", "total",
                       "pdf", "emailed_at", "accounting_emailed_at",
                       "created_at")
    actions = ["regenerate_pdf", "resend_email"]

    @admin.action(description="Persiųsti aktą pirkėjui ir buhalterijai")
    def resend_email(self, request, queryset):
        sent = 0
        for act in queryset:
            ensure_gift_card_act_pdf(act)
            res = send_gift_card_act_emails(act, force=True)
            sent += int(res["buyer"]) + int(res["accounting"])
        self.message_user(request, f"Išsiųsta laiškų: {sent}",
                          level=messages.SUCCESS)

    @admin.action(description="Sugeneruoti PDF iš naujo (jei trūksta)")
    def regenerate_pdf(self, request, queryset):
        done = 0
        for act in queryset.filter(pdf=""):
            ensure_gift_card_act_pdf(act)
            done += 1
        self.message_user(request, f"Sugeneruota PDF: {done}",
                          level=messages.SUCCESS)
