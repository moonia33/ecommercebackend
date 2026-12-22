"""Daiktų nuoma (laiveliai ir kt.): turinys nepriklauso nuo pardavimo prekės.

RentalItem – nuomojamas modelis su savo aprašymu, nuotraukomis ir kainomis.
RentalUnit – konkretus fizinis vienetas. RentalBooking – rezervacija vienam
vienetui; persidengimą DB lygiu draudžia ExclusionConstraint (btree_gist).
"""
from __future__ import annotations

from datetime import time
from decimal import Decimal

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeOperators
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Func, Q

RENTAL_SHIPPING_METHOD = "rental_pickup"


def default_weekdays() -> list[int]:
    return [0, 1, 2, 3, 4]


class TsTzRange(Func):
    function = "TSTZRANGE"
    output_field = DateTimeRangeField()


class RentalSettings(models.Model):
    shop = models.OneToOneField("api.Shop", on_delete=models.CASCADE, related_name="rental_settings")
    is_enabled = models.BooleanField(default=False)
    open_time = models.TimeField(default=time(10, 0))
    close_time = models.TimeField(default=time(17, 0))
    working_weekdays = models.JSONField(default=default_weekdays, blank=True,
                                        help_text="0 = pirmadienis … 6 = sekmadienis")
    slot_minutes = models.PositiveSmallIntegerField(default=30)
    hold_minutes = models.PositiveSmallIntegerField(
        default=30, help_text="Kiek laiko neapmokėta rezervacija laiko vienetą")
    min_lead_minutes = models.PositiveIntegerField(
        default=120, help_text="Mažiausias laikas iki atsiėmimo užsakant internetu")
    max_advance_days = models.PositiveSmallIntegerField(default=120)
    pickup_address = models.CharField(max_length=255, blank=True, default="")
    staff_email = models.EmailField(blank=True, default="",
                                    help_text="Pranešimai apie naujas rezervacijas ir vėlavimus")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Nuomos nustatymai"
        verbose_name_plural = "Nuomos nustatymai"

    def __str__(self) -> str:
        return f"rental settings: {self.shop_id}"


class RentalItem(models.Model):
    shop = models.ForeignKey("api.Shop", on_delete=models.PROTECT, related_name="rental_items")
    slug = models.SlugField(max_length=200)
    name = models.CharField(max_length=255)
    short_description = models.TextField(blank=True, default="")
    description = models.TextField(blank=True, default="", help_text="Markdown")
    specs = models.JSONField(default=list, blank=True, help_text='[{"name": "...", "value": "..."}]')
    source_product = models.ForeignKey(
        "catalog.Product", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="rental_items",
        help_text="Iš kurios pardavimo prekės nukopijuota; turinys po kopijavimo nepriklausomas")
    deposit_gross = models.DecimalField(max_digits=10, decimal_places=2,
                                        validators=[MinValueValidator(Decimal("0"))])
    extra_day_gross = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="Kaina už kiekvieną parą virš ilgiausios kainų lentelės eilutės")
    min_days = models.PositiveSmallIntegerField(default=1)
    max_days = models.PositiveSmallIntegerField(default=14)
    buffer_minutes = models.PositiveIntegerField(
        default=60, help_text="Pertrauka po grąžinimo (įkrovimas, patikra)")
    is_active = models.BooleanField(default=False)
    sort_order = models.IntegerField(default=0)
    seo_title = models.CharField(max_length=255, blank=True, default="")
    seo_description = models.CharField(max_length=320, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [models.UniqueConstraint(fields=["shop", "slug"], name="uniq_rental_item_slug")]

    def __str__(self) -> str:
        return self.name


class RentalItemImage(models.Model):
    item = models.ForeignKey(RentalItem, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(upload_to="rental-images/%Y/%m/")
    alt_text = models.CharField(max_length=255, blank=True, default="")
    sort_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "id"]


class RentalPrice(models.Model):
    item = models.ForeignKey(RentalItem, on_delete=models.CASCADE, related_name="prices")
    days = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    price_gross = models.DecimalField(max_digits=10, decimal_places=2,
                                      validators=[MinValueValidator(Decimal("0"))])

    class Meta:
        ordering = ["days"]
        constraints = [models.UniqueConstraint(fields=["item", "days"], name="uniq_rental_price_days")]


class RentalUnit(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Nuomojamas"
        MAINTENANCE = "maintenance", "Remontas"
        RETIRED = "retired", "Nurašytas"

    item = models.ForeignKey(RentalItem, on_delete=models.PROTECT, related_name="units")
    label = models.CharField(max_length=80)
    serial_number = models.CharField(max_length=120, blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["item_id", "id"]

    def __str__(self) -> str:
        return f"{self.item.name} – {self.label}"


class RentalBlackout(models.Model):
    """Uždarytos dienos (inventorizacija, atostogos) – atsiimti/grąžinti negalima."""
    shop = models.ForeignKey("api.Shop", on_delete=models.CASCADE, related_name="rental_blackouts")
    starts_on = models.DateField()
    ends_on = models.DateField()
    reason = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["starts_on"]
        constraints = [models.CheckConstraint(condition=Q(ends_on__gte=models.F("starts_on")),
                                              name="rental_blackout_range")]


class RentalBooking(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Laukia apmokėjimo"
        CONFIRMED = "confirmed", "Patvirtinta"
        PICKED_UP = "picked_up", "Atsiimta"
        RETURNED = "returned", "Grąžinta"
        CANCELLED = "cancelled", "Atšaukta"

    ACTIVE_STATUSES = (Status.PENDING, Status.CONFIRMED, Status.PICKED_UP)

    class PaymentChoice(models.TextChoices):
        MINIMUM = "minimum", "Internetu – vienos paros kaina"
        FULL = "full", "Internetu – visa suma"
        STORE = "store", "Parduotuvėje (admino rezervacija)"

    class DepositStatus(models.TextChoices):
        DUE = "due", "Mokamas atsiimant"
        HELD = "held", "Gautas"
        RETURNED = "returned", "Grąžintas"
        RETAINED = "retained", "Išskaičiuotas"

    class Source(models.TextChoices):
        WEB = "web", "Internetu"
        ADMIN = "admin", "Adminas"

    shop = models.ForeignKey("api.Shop", on_delete=models.PROTECT, related_name="rental_bookings")
    item = models.ForeignKey(RentalItem, on_delete=models.PROTECT, related_name="bookings")
    unit = models.ForeignKey(RentalUnit, on_delete=models.PROTECT, related_name="bookings")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                             on_delete=models.SET_NULL, related_name="rental_bookings")
    order = models.OneToOneField("checkout.Order", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="rental_booking")
    source = models.CharField(max_length=8, choices=Source.choices, default=Source.WEB)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)

    pickup_at = models.DateTimeField()
    return_at = models.DateTimeField()
    blocked_until = models.DateTimeField(help_text="return_at + pertrauka")
    days = models.PositiveSmallIntegerField()

    price_gross = models.DecimalField(max_digits=12, decimal_places=2)
    payment_choice = models.CharField(max_length=10, choices=PaymentChoice.choices)
    prepay_gross = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    deposit_gross = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    deposit_status = models.CharField(max_length=10, choices=DepositStatus.choices,
                                      default=DepositStatus.DUE)
    deposit_retained_gross = models.DecimalField(max_digits=10, decimal_places=2,
                                                 default=Decimal("0.00"))

    customer_name = models.CharField(max_length=200, blank=True, default="")
    customer_email = models.EmailField(blank=True, default="")
    customer_phone = models.CharField(max_length=40, blank=True, default="")
    customer_notes = models.TextField(blank=True, default="")
    staff_notes = models.TextField(blank=True, default="")
    damage_notes = models.TextField(blank=True, default="")

    hold_expires_at = models.DateTimeField(null=True, blank=True)
    picked_up_at = models.DateTimeField(null=True, blank=True)
    returned_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=255, blank=True, default="")

    confirmation_sent_at = models.DateTimeField(null=True, blank=True)
    pickup_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    return_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    overdue_notified_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["pickup_at", "id"]
        indexes = [
            models.Index(fields=["status", "pickup_at"]),
            models.Index(fields=["status", "return_at"]),
            models.Index(fields=["status", "hold_expires_at"]),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(return_at__gt=models.F("pickup_at")),
                                   name="rental_booking_return_after_pickup"),
            models.CheckConstraint(condition=Q(blocked_until__gte=models.F("return_at")),
                                   name="rental_booking_blocked_after_return"),
            ExclusionConstraint(
                name="rental_booking_no_overlap",
                expressions=[
                    ("unit", RangeOperators.EQUAL),
                    (TsTzRange("pickup_at", "blocked_until"), RangeOperators.OVERLAPS),
                ],
                condition=Q(status__in=["pending", "confirmed", "picked_up"]),
            ),
        ]

    def __str__(self) -> str:
        return f"rental:{self.id} {self.item_id}/{self.unit_id} {self.status}"


class RentalBookingEvent(models.Model):
    booking = models.ForeignKey(RentalBooking, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=32)
    message = models.TextField(blank=True, default="")
    payload = models.JSONField(default=dict, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                             on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
