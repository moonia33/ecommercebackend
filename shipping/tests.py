from __future__ import annotations

from datetime import date

from django.core.cache import cache
from django.test import TestCase

from datetime import datetime, timezone as dt_tz

from django.test import override_settings

from catalog.models import Warehouse

from .models import DeliveryRule, Holiday
from .services import (
    REMOTE_DEFAULT_RULE_CODE,
    add_business_days,
    estimate_delivery_window,
    is_business_day,
)


class HolidayCacheTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_business_days_use_single_query_per_country(self):
        Holiday.objects.create(country_code="LT", date=date(2026, 12, 24))
        Holiday.objects.create(country_code="LT", date=date(2026, 12, 25))
        with self.assertNumQueries(1):
            self.assertEqual(
                add_business_days(start=date(2026, 12, 22), days=5, country_code="LT"),
                date(2026, 12, 31),
            )
            self.assertFalse(is_business_day(d=date(2026, 12, 24), country_code="LT"))

    def test_cache_invalidated_on_save_and_delete(self):
        d = date(2026, 12, 23)
        self.assertTrue(is_business_day(d=d, country_code="LT"))
        with self.captureOnCommitCallbacks(execute=True):
            h = Holiday.objects.create(country_code="LT", date=d)
        self.assertFalse(is_business_day(d=d, country_code="LT"))
        with self.captureOnCommitCallbacks(execute=True):
            h.is_active = False
            h.save()
        self.assertTrue(is_business_day(d=d, country_code="LT"))
        with self.captureOnCommitCallbacks(execute=True):
            h.is_active = True
            h.save()
        self.assertFalse(is_business_day(d=d, country_code="LT"))
        with self.captureOnCommitCallbacks(execute=True):
            h.delete()
        self.assertTrue(is_business_day(d=d, country_code="LT"))

    def test_invalidation_waits_for_commit(self):
        d = date(2026, 12, 23)
        self.assertTrue(is_business_day(d=d, country_code="LT"))
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            Holiday.objects.create(country_code="LT", date=d)
        self.assertTrue(is_business_day(d=d, country_code="LT"))
        for cb in callbacks:
            cb()
        self.assertFalse(is_business_day(d=d, country_code="LT"))

    def test_moving_holiday_to_other_country_updates_both(self):
        d = date(2026, 12, 23)
        h = Holiday.objects.create(country_code="LT", date=d)
        self.assertFalse(is_business_day(d=d, country_code="LT"))
        self.assertTrue(is_business_day(d=d, country_code="DE"))
        with self.captureOnCommitCallbacks(execute=True):
            h.country_code = "DE"
            h.save()
        self.assertTrue(is_business_day(d=d, country_code="LT"))
        self.assertFalse(is_business_day(d=d, country_code="DE"))

    def test_countries_are_separate(self):
        Holiday.objects.create(country_code="DE", date=date(2026, 10, 3))
        self.assertTrue(is_business_day(d=date(2026, 10, 5), country_code="LT"))
        self.assertTrue(is_business_day(d=date(2026, 10, 2), country_code="DE"))
        with self.captureOnCommitCallbacks(execute=True):
            Holiday.objects.create(country_code="DE", date=date(2026, 10, 2))
        self.assertFalse(is_business_day(d=date(2026, 10, 2), country_code="DE"))
        self.assertTrue(is_business_day(d=date(2026, 10, 2), country_code="LT"))


class RemoteDefaultDeliveryTests(TestCase):
    # Monday 2026-12-07 10:00 UTC
    NOW = datetime(2026, 12, 7, 10, 0, tzinfo=dt_tz.utc)

    def setUp(self):
        cache.clear()
        self.local = Warehouse.objects.create(
            code="local", name="Local", kind=Warehouse.Kind.LOCAL, country_code="LT")
        self.remote = Warehouse.objects.create(
            code="mivardi", name="Mivardi", kind=Warehouse.Kind.REMOTE, country_code="CZ")
        DeliveryRule.objects.create(
            code="local-standard", processing_business_days_min=0,
            processing_business_days_max=1, shipping_business_days_min=1,
            shipping_business_days_max=2)

    def _eta(self, wh):
        return estimate_delivery_window(now=self.NOW, warehouse_id=wh.id)

    def test_local_uses_untargeted_rule(self):
        dw = self._eta(self.local)
        self.assertEqual(dw.rule_code, "local-standard")

    def test_remote_without_rule_gets_7_10_business_days(self):
        dw = self._eta(self.remote)
        self.assertEqual(dw.rule_code, REMOTE_DEFAULT_RULE_CODE)
        self.assertEqual(dw.source, REMOTE_DEFAULT_RULE_CODE)
        self.assertEqual(dw.min_date, date(2026, 12, 16))
        self.assertEqual(dw.max_date, date(2026, 12, 21))

    def test_remote_with_own_rule_uses_it(self):
        DeliveryRule.objects.create(
            code="supplier-mivardi", warehouse=self.remote,
            processing_business_days_min=3, processing_business_days_max=5,
            shipping_business_days_min=1, shipping_business_days_max=2)
        self.assertEqual(self._eta(self.remote).rule_code, "supplier-mivardi")

    @override_settings(DELIVERY_REMOTE_DEFAULT_BUSINESS_DAYS=(3, 4))
    def test_default_is_configurable(self):
        dw = self._eta(self.remote)
        self.assertEqual(dw.min_date, date(2026, 12, 10))
        self.assertEqual(dw.max_date, date(2026, 12, 11))

    def test_kind_change_invalidates_cache(self):
        self.assertEqual(self._eta(self.remote).rule_code, REMOTE_DEFAULT_RULE_CODE)
        self.remote.kind = Warehouse.Kind.LOCAL
        self.remote.save()
        self.assertEqual(self._eta(self.remote).rule_code, "local-standard")
