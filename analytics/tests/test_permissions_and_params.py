from datetime import date
from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from users.models import User

from .helpers import BASE, auth_client, make_admin, make_user

ENDPOINTS = ["overview/", "sales/", "top-products/", "category-sales/", "inventory/"]
TODAY = date(2026, 11, 21)


class PermissionTests(TestCase):

    def test_matrix(self):
        superuser = User.objects.create_superuser("root", "root@example.com", "Root-Pass-48201")
        cases = [
            (APIClient(), 401),
            (auth_client(make_user()), 403),
            (auth_client(make_user(role=User.Role.SELLER)), 403),
            (auth_client(make_admin()), 200),
            (auth_client(superuser), 200),
        ]
        for client, expected in cases:
            for endpoint in ENDPOINTS:
                response = client.get(BASE + endpoint)
                self.assertEqual(response.status_code, expected, (expected, endpoint))

    def test_read_only(self):
        client = auth_client(make_admin())
        for endpoint in ENDPOINTS:
            for method in ("post", "put", "patch", "delete"):
                response = getattr(client, method)(BASE + endpoint, {}, format="json")
                self.assertEqual(response.status_code, 405, (method, endpoint))


@mock.patch("analytics.params.store_today", return_value=TODAY)
class ParamTests(TestCase):

    def setUp(self):
        self.client = auth_client(make_admin())

    def get(self, endpoint, **params):
        return self.client.get(BASE + endpoint, params)

    def test_default_range_is_last_30_days_including_today(self, _):
        period = self.get("overview/").json()["period"]
        self.assertEqual((period["from"], period["to"], period["days"]), ("2026-10-23", "2026-11-21", 30))
        self.assertEqual(period["timezone"], "Asia/Dhaka")

    def test_only_to_or_only_from(self, _):
        period = self.get("overview/", to="2026-11-10").json()["period"]
        self.assertEqual((period["from"], period["to"]), ("2026-10-12", "2026-11-10"))
        period = self.get("overview/", **{"from": "2026-11-01"}).json()["period"]
        self.assertEqual((period["from"], period["to"]), ("2026-11-01", "2026-11-21"))

    def test_from_in_the_future_without_to_is_400(self, _):
        self.assertEqual(self.get("overview/", **{"from": "2026-12-01"}).status_code, 400)

    def test_invalid_dates_are_400_field_keyed(self, _):
        for bad in ("2026/11/01", "20261101", "01-11-2026", "2026-13-01", "2026-02-30", "abc", "2026-1-1"):
            for field in ("from", "to"):
                response = self.get("overview/", **{field: bad})
                self.assertEqual(response.status_code, 400, (field, bad))
                self.assertIn(field, response.json())

    def test_from_after_to_is_400(self, _):
        response = self.get("overview/", **{"from": "2026-11-10", "to": "2026-11-01"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("from", response.json())

    def test_single_day_range_is_fine(self, _):
        response = self.get("overview/", **{"from": "2026-11-10", "to": "2026-11-10"})
        self.assertEqual(response.json()["period"]["days"], 1)

    def test_range_limit(self, _):
        ok = self.get("overview/", **{"from": "2023-11-27", "to": "2026-11-26"})   # 1096 days
        too_long = self.get("overview/", **{"from": "2023-11-26", "to": "2026-11-26"})  # 1097 days
        self.assertEqual((ok.status_code, too_long.status_code), (200, 400))

    def test_interval_validation(self, _):
        self.assertEqual(self.get("sales/", interval="hour").status_code, 400)
        daily_366 = self.get("sales/", interval="day", **{"from": "2026-01-01", "to": "2026-12-31"})  # 365 days
        self.assertEqual(daily_366.status_code, 200)
        daily_too_long = self.get("sales/", interval="day", **{"from": "2025-11-20", "to": "2026-11-21"})  # 367 days
        self.assertEqual(daily_too_long.status_code, 400)
        self.assertIn("interval", daily_too_long.json())
        for interval in ("week", "month"):
            long_range = self.get("sales/", interval=interval, **{"from": "2023-11-27", "to": "2026-11-26"})
            self.assertEqual(long_range.status_code, 200, interval)

    def test_limit_validation(self, _):
        for bad in ("0", "-1", "abc", "101", "1.5", " "):
            self.assertEqual(self.get("top-products/", limit=bad).status_code, 400, bad)
        self.assertEqual(self.get("top-products/", limit="100").status_code, 200)
        self.assertEqual(self.get("inventory/", limit="200").status_code, 200)
        self.assertEqual(self.get("inventory/", limit="201").status_code, 400)

    def test_threshold_validation(self, _):
        for bad in ("-1", "abc", "NaN", "Infinity", "1000001", ""):
            response = self.get("inventory/", threshold=bad)
            if bad == "":
                self.assertEqual(response.status_code, 400)
            else:
                self.assertEqual(response.status_code, 400, bad)
        for good in ("0", "5.5", "1000000"):
            self.assertEqual(self.get("inventory/", threshold=good).status_code, 200, good)
        self.assertEqual(self.get("overview/", threshold="-3").status_code, 400)

    def test_metric_and_unit_validation(self, _):
        self.assertEqual(self.get("top-products/", metric="profit").status_code, 400)
        self.assertEqual(self.get("top-products/", unit="KG").status_code, 400)
        missing_unit = self.get("top-products/", metric="quantity")
        self.assertEqual(missing_unit.status_code, 400)
        self.assertIn("unit", missing_unit.json())
        self.assertEqual(self.get("top-products/", metric="quantity", unit="PCS").status_code, 200)
        self.assertEqual(self.get("top-products/", metric="revenue").status_code, 200)