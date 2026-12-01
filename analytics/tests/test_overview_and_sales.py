from datetime import date, datetime
from decimal import Decimal
from unittest import mock

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from orders.models import Order
from users.models import User

from .helpers import (
    BASE, UTC, at, auth_client, make_admin, make_order, make_product, make_user,
)

RANGE = {"from": "2026-11-01", "to": "2026-11-30"}


class AnalyticsBase(TestCase):

    def setUp(self):
        self.admin_user = make_admin()
        self.client = auth_client(self.admin_user)

    def get(self, endpoint, **params):
        response = self.client.get(BASE + endpoint, params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def build_fixture(self):
        """Dhaka-local placement dates. Sales = CONFIRMED/PROCESSING/SHIPPED/DELIVERED."""
        o = {}
        o["A"] = make_order(placed="2026-11-05", status="PENDING", total="1000.00")
        o["B"] = make_order(placed="2026-11-06", status="CONFIRMED", total="2000.00")
        o["C"] = make_order(placed="2026-11-06", status="SHIPPED", total="3000.00")
        o["D"] = make_order(placed="2026-11-10", status="DELIVERED", payment="PAID", total="4000.00")
        o["E"] = make_order(placed="2026-11-12", status="DELIVERED", payment="REFUNDED", total="500.00")
        o["F"] = make_order(placed="2026-11-15", status="CANCELLED", total="700.00")
        o["G"] = make_order(placed="2026-10-20", status="DELIVERED", payment="PAID", total="9000.00")  # previous period
        return o


class OverviewTests(AnalyticsBase):

    def test_empty_database_returns_zeros_not_errors(self):
        data = self.get("overview/", **RANGE)
        self.assertEqual(data["orders"]["total"], 0)
        self.assertEqual(data["orders"]["cancellation_rate_percent"], 0.0)
        self.assertEqual(data["sales"]["gross"], "0.00")
        self.assertEqual(data["sales"]["average_order_value"], "0.00")
        self.assertEqual(data["sales"]["orders"], 0)
        self.assertEqual(data["attention"]["pending_orders"], 0)
        self.assertIsNone(data["attention"]["oldest_pending_at"])
        self.assertTrue(all(v is None for v in data["previous_period"]["change_percent"].values()))
        self.assertEqual(set(data["orders"]["by_status"]),
                         {"PENDING", "CONFIRMED", "PROCESSING", "SHIPPED", "DELIVERED", "CANCELLED"})

    def test_definitions_with_a_known_fixture(self):
        self.build_fixture()
        data = self.get("overview/", **RANGE)

        self.assertEqual(data["orders"]["total"], 6)
        self.assertEqual(data["orders"]["by_status"], {
            "PENDING": 1, "CONFIRMED": 1, "PROCESSING": 0, "SHIPPED": 1, "DELIVERED": 2, "CANCELLED": 1})
        self.assertEqual(data["orders"]["cancelled"], 1)
        self.assertEqual(data["orders"]["cancellation_rate_percent"], 16.7)

        sales = data["sales"]
        self.assertEqual(sales["orders"], 4)                      # B, C, D, E
        self.assertEqual(sales["gross"], "9500.00")               # 2000+3000+4000+500
        self.assertEqual(sales["refunded"], "500.00")             # E
        self.assertEqual(sales["net"], "9000.00")
        self.assertEqual(sales["collected"], "4000.00")           # D only
        self.assertEqual(sales["awaiting_collection"], "5000.00") # B + C (COD cash not yet collected)
        self.assertEqual(sales["average_order_value"], "2375.00")

    def test_pending_and_cancelled_orders_are_not_sales(self):
        make_order(status="PENDING", total="5000.00")
        make_order(status="CANCELLED", total="6000.00")
        sales = self.get("overview/", **RANGE)["sales"]
        self.assertEqual((sales["orders"], sales["gross"]), (0, "0.00"))

    def test_previous_period_and_change_percent(self):
        self.build_fixture()
        previous = self.get("overview/", **RANGE)["previous_period"]
        self.assertEqual((previous["from"], previous["to"]), ("2026-10-02", "2026-10-31"))
        self.assertEqual((previous["orders_total"], previous["sales_orders"]), (1, 1))
        self.assertEqual((previous["gross_sales"], previous["net_sales"]), ("9000.00", "9000.00"))
        change = previous["change_percent"]
        self.assertEqual(change["orders_total"], 500.0)
        self.assertEqual(change["gross_sales"], 5.6)        # 9500 vs 9000
        self.assertEqual(change["net_sales"], 0.0)
        self.assertEqual(change["average_order_value"], -73.6)
        self.assertIsNone(change["new_customers"])          # no customers in the previous period

    def test_new_customers_exclude_staff_and_other_periods(self):
        User.objects.all().update(date_joined=at("2026-01-01"))
        c1, c2, c_prev, c_out = (make_user() for _ in range(4))
        staff = make_admin()
        root = User.objects.create_superuser("root", "root@example.com", "Root-Pass-48201")
        for user, day in ((c1, "2026-11-03"), (c2, "2026-11-30"), (c_prev, "2026-10-10"),
                          (c_out, "2026-12-01"), (staff, "2026-11-04"), (root, "2026-11-05")):
            User.objects.filter(pk=user.pk).update(date_joined=at(day))
        data = self.get("overview/", **RANGE)
        self.assertEqual(data["customers"]["new"], 2)
        self.assertEqual(data["previous_period"]["new_customers"], 1)
        self.assertEqual(data["previous_period"]["change_percent"]["new_customers"], 100.0)

    def test_attention_block_is_current_state_not_range_bound(self):
        old_pending = make_order(placed="2025-01-15", status="PENDING")
        make_order(placed="2026-11-18", status="PENDING")
        make_order(placed="2026-03-01", status="CONFIRMED")
        make_order(placed="2026-03-02", status="PROCESSING")
        make_order(placed="2026-03-03", status="SHIPPED")
        make_product(stock="0"); make_product(stock="3"); make_product(stock="5"); make_product(stock="50")
        make_product(stock="1", active=False)
        attention = self.get("overview/", **RANGE)["attention"]       # range has no orders at all
        self.assertEqual(attention["pending_orders"], 2)
        self.assertEqual(attention["orders_to_fulfil"], 2)             # CONFIRMED + PROCESSING
        self.assertEqual(attention["out_of_stock_products"], 1)        # the one active product with stock 0
        self.assertEqual(attention["low_stock_products"], 2)           # stock 3 and 5 (== threshold)
        self.assertEqual(attention["low_stock_threshold"], "5")
        oldest = datetime.fromisoformat(attention["oldest_pending_at"].replace("Z", "+00:00"))
        self.assertEqual(oldest, old_pending.created_at)

    def test_threshold_parameter_changes_low_stock_count(self):
        for stock in ("1", "6", "9"):
            make_product(stock=stock)
        self.assertEqual(self.get("overview/", threshold="5")["attention"]["low_stock_products"], 1)
        self.assertEqual(self.get("overview/", threshold="9")["attention"]["low_stock_products"], 3)
        self.assertEqual(self.get("overview/", threshold="0")["attention"]["low_stock_products"], 0)

    def test_range_is_inclusive_in_dhaka_time(self):
        # 17:59 UTC on 5 Nov = 23:59 in Dhaka (still the 5th); 18:00 UTC = 00:00 on the 6th.
        make_order(placed="2026-11-05", hour=17, minute=59, tz=UTC, status="CONFIRMED", total="100.00")
        make_order(placed="2026-11-05", hour=18, minute=0, tz=UTC, status="CONFIRMED", total="200.00")
        on_5th = self.get("overview/", **{"from": "2026-11-05", "to": "2026-11-05"})
        on_6th = self.get("overview/", **{"from": "2026-11-06", "to": "2026-11-06"})
        self.assertEqual(on_5th["sales"]["gross"], "100.00")
        self.assertEqual(on_6th["sales"]["gross"], "200.00")

    def test_money_is_two_decimal_strings(self):
        make_order(status="CONFIRMED", total="1234.5")
        sales = self.get("overview/", **RANGE)["sales"]
        for key in ("gross", "refunded", "net", "collected", "awaiting_collection", "average_order_value"):
            self.assertRegex(sales[key], r"^-?\d+\.\d{2}$", key)

    def test_query_count_does_not_grow_with_data(self):
        make_order(status="CONFIRMED")
        with CaptureQueriesContext(connection) as one:
            self.get("overview/", **RANGE)
        for _ in range(6):
            make_order(status="DELIVERED", payment="PAID")
        with CaptureQueriesContext(connection) as many:
            self.get("overview/", **RANGE)
        self.assertEqual(len(many), len(one))


class SalesSeriesTests(AnalyticsBase):

    def test_daily_series_is_zero_filled_and_per_day(self):
        self.build_fixture()
        data = self.get("sales/", interval="day", **{"from": "2026-11-04", "to": "2026-11-08"})
        points = data["points"]
        self.assertEqual([p["period_start"] for p in points],
                         ["2026-11-04", "2026-11-05", "2026-11-06", "2026-11-07", "2026-11-08"])
        by_day = {p["period_start"]: p for p in points}
        self.assertEqual((by_day["2026-11-04"]["orders"], by_day["2026-11-04"]["gross_sales"]), (0, "0.00"))
        self.assertEqual((by_day["2026-11-05"]["orders"], by_day["2026-11-05"]["sales_orders"], by_day["2026-11-05"]["gross_sales"]),
                         (1, 0, "0.00"))                       # pending order: counted as an order, not a sale
        self.assertEqual((by_day["2026-11-06"]["orders"], by_day["2026-11-06"]["sales_orders"], by_day["2026-11-06"]["gross_sales"]),
                         (2, 2, "5000.00"))
        self.assertEqual(data["totals"]["gross_sales"], "5000.00")
        self.assertEqual(data["totals"]["orders"], 3)

    def test_dhaka_midnight_boundary(self):
        make_order(placed="2026-11-05", hour=17, minute=59, tz=UTC, status="CONFIRMED", total="100.00")
        make_order(placed="2026-11-05", hour=18, minute=0, tz=UTC, status="CONFIRMED", total="200.00")
        points = {p["period_start"]: p for p in
                  self.get("sales/", **{"from": "2026-11-05", "to": "2026-11-06"})["points"]}
        self.assertEqual(points["2026-11-05"]["gross_sales"], "100.00")
        self.assertEqual(points["2026-11-06"]["gross_sales"], "200.00")

    def test_weekly_buckets_start_on_monday(self):
        self.build_fixture()
        points = self.get("sales/", interval="week", **{"from": "2026-11-02", "to": "2026-11-22"})["points"]
        self.assertEqual([(p["period_start"], p["period_end"]) for p in points],
                         [("2026-11-02", "2026-11-08"), ("2026-11-09", "2026-11-15"), ("2026-11-16", "2026-11-22")])
        self.assertEqual([p["orders"] for p in points], [3, 3, 0])
        self.assertEqual(points[0]["gross_sales"], "5000.00")   # B + C
        self.assertEqual(points[1]["gross_sales"], "4500.00")   # D + E
        self.assertEqual(points[1]["refunded"], "500.00")
        self.assertEqual(points[1]["net_sales"], "4000.00")
        self.assertEqual(points[1]["collected"], "4000.00")
        self.assertEqual(points[1]["cancelled"], 1)

    def test_partial_first_and_last_weeks_are_clipped_to_the_range(self):
        points = self.get("sales/", interval="week", **{"from": "2026-11-04", "to": "2026-11-18"})["points"]
        self.assertEqual([(p["period_start"], p["period_end"]) for p in points],
                         [("2026-11-04", "2026-11-08"), ("2026-11-09", "2026-11-15"), ("2026-11-16", "2026-11-18")])

    def test_monthly_buckets(self):
        self.build_fixture()
        points = self.get("sales/", interval="month", **{"from": "2026-10-15", "to": "2026-12-10"})["points"]
        self.assertEqual([(p["period_start"], p["period_end"]) for p in points],
                         [("2026-10-15", "2026-10-31"), ("2026-11-01", "2026-11-30"), ("2026-12-01", "2026-12-10")])
        self.assertEqual([p["gross_sales"] for p in points], ["9000.00", "9500.00", "0.00"])

    def test_month_bucket_handles_december_to_january(self):
        make_order(placed="2026-12-20", status="CONFIRMED", total="300.00")
        make_order(placed="2027-01-05", status="CONFIRMED", total="400.00")
        points = self.get("sales/", interval="month", **{"from": "2026-12-01", "to": "2027-01-31"})["points"]
        self.assertEqual([(p["period_start"], p["gross_sales"]) for p in points],
                         [("2026-12-01", "300.00"), ("2027-01-01", "400.00")])

    def test_series_totals_equal_overview_for_the_same_range(self):
        self.build_fixture()
        overview = self.get("overview/", **RANGE)
        for interval in ("day", "week", "month"):
            totals = self.get("sales/", interval=interval, **RANGE)["totals"]
            self.assertEqual(totals["gross_sales"], overview["sales"]["gross"], interval)
            self.assertEqual(totals["refunded"], overview["sales"]["refunded"], interval)
            self.assertEqual(totals["net_sales"], overview["sales"]["net"], interval)
            self.assertEqual(totals["collected"], overview["sales"]["collected"], interval)
            self.assertEqual(totals["orders"], overview["orders"]["total"], interval)
            self.assertEqual(totals["sales_orders"], overview["sales"]["orders"], interval)
            self.assertEqual(totals["cancelled"], overview["orders"]["cancelled"], interval)

    def test_default_interval_is_day(self):
        data = self.get("sales/", **{"from": "2026-11-01", "to": "2026-11-03"})
        self.assertEqual(data["period"]["interval"], "day")
        self.assertEqual(len(data["points"]), 3)