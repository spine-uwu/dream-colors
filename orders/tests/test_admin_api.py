from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from orders.models import OrderStatus, PaymentStatus
from orders.services import transition_order_status
from products.models import StockMovement

from .helpers import (
    auth_client, make_admin, make_product, make_user, place_order,
)
from users.models import User


def deliver(order, admin):
    for s in (OrderStatus.CONFIRMED, OrderStatus.PROCESSING,
              OrderStatus.SHIPPED, OrderStatus.DELIVERED):
        transition_order_status(order.pk, s, changed_by=admin)


class AdminOrderPermissionTests(TestCase):
    """Every management endpoint: who may call it."""

    def setUp(self):
        self.order = place_order()
        pk = self.order.pk
        self.endpoints = [
            ("get", f"/api/orders/admin/", None),
            ("get", f"/api/orders/admin/{pk}/", None),
            ("patch", f"/api/orders/admin/{pk}/status/", {"status": "CONFIRMED"}),
            ("get", f"/api/orders/admin/{pk}/history/", None),
            ("patch", f"/api/orders/admin/{pk}/payment/", {"payment_status": "PAID"}),
            ("get", f"/api/orders/admin/{pk}/payment/history/", None),
        ]

    def call(self, client, method, url, body):
        return getattr(client, method)(url, body, format="json") if body \
            else getattr(client, method)(url)

    def test_anonymous_is_401(self):
        for method, url, body in self.endpoints:
            self.assertEqual(self.call(APIClient(), method, url, body).status_code, 401, url)

    def test_customer_and_seller_are_403(self):
        for role in (User.Role.CUSTOMER, User.Role.SELLER):
            client = auth_client(make_user(role=role))
            for method, url, body in self.endpoints:
                self.assertEqual(self.call(client, method, url, body).status_code, 403, (role, url))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING)  # nothing changed

    def test_admin_role_is_allowed(self):
        client = auth_client(make_admin())
        for method, url, body in self.endpoints[:2] + self.endpoints[3:4] + self.endpoints[5:]:
            self.assertEqual(self.call(client, method, url, body).status_code, 200, url)

    def test_superuser_without_admin_role_is_allowed(self):
        su = User.objects.create_superuser("root", "root@example.com", "password12345")
        self.assertEqual(su.role, User.Role.CUSTOMER)
        response = auth_client(su).get("/api/orders/admin/")
        self.assertEqual(response.status_code, 200)

    def test_inactive_admin_is_rejected(self):
        admin = make_admin()
        client = auth_client(admin)
        admin.is_active = False
        admin.save()
        self.assertIn(client.get("/api/orders/admin/").status_code, (401, 403))


class AdminOrderApiTests(TestCase):

    def setUp(self):
        self.admin = make_admin()
        self.client = auth_client(self.admin)
        self.product = make_product(stock="10")
        self.order = place_order(lines=[(self.product, 3)])
        self.base = f"/api/orders/admin/{self.order.pk}"

    def test_list_pagination_search_and_filters(self):
        for _ in range(2):
            place_order()
        data = self.client.get("/api/orders/admin/").json()
        self.assertEqual(data["count"], 3)

        one = self.client.get(
            "/api/orders/admin/", {"search": self.order.order_number}
        ).json()
        self.assertEqual(one["count"], 1)

        transition_order_status(self.order.pk, "CONFIRMED", changed_by=self.admin)
        confirmed = self.client.get("/api/orders/admin/", {"status": "CONFIRMED"}).json()
        self.assertEqual(confirmed["count"], 1)
        unpaid = self.client.get("/api/orders/admin/", {"payment_status": "UNPAID"}).json()
        self.assertEqual(unpaid["count"], 3)
        paid = self.client.get("/api/orders/admin/", {"payment_status": "PAID"}).json()
        self.assertEqual(paid["count"], 0)

        page = self.client.get("/api/orders/admin/", {"page_size": 2}).json()
        self.assertEqual(len(page["results"]), 2)
        capped = self.client.get("/api/orders/admin/", {"page_size": 100000}).json()
        self.assertEqual(len(capped["results"]), 3)

    def test_detail_contains_items_and_snapshots(self):
        data = self.client.get(f"{self.base}/").json()
        self.assertEqual(data["order_number"], self.order.order_number)
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["shipping_phone"], "01712345678")
        self.assertEqual(Decimal(data["total_amount"]), Decimal("4500.00"))

    def test_unknown_order_is_404_everywhere(self):
        missing = "/api/orders/admin/999999"
        cases = [
            ("get", f"{missing}/", None),
            ("patch", f"{missing}/status/", {"status": "CONFIRMED"}),
            ("get", f"{missing}/history/", None),
            ("patch", f"{missing}/payment/", {"payment_status": "PAID"}),
            ("get", f"{missing}/payment/history/", None),
        ]
        for method, url, body in cases:
            call = getattr(self.client, method)
            response = call(url, body, format="json") if body else call(url)
            self.assertEqual(response.status_code, 404, url)

    # ---- status endpoint ----

    def test_confirm_deducts_stock_via_api(self):
        response = self.client.patch(f"{self.base}/status/", {"status": "CONFIRMED"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "CONFIRMED")
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, Decimal("7.000"))
        self.assertEqual(StockMovement.objects.filter(movement_type="SALE").count(), 1)

    def test_invalid_transition_is_400(self):
        response = self.client.patch(f"{self.base}/status/", {"status": "DELIVERED"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("status", response.json())

    def test_unknown_status_value_is_400(self):
        response = self.client.patch(f"{self.base}/status/", {"status": "NOPE"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_missing_status_is_400(self):
        self.assertEqual(self.client.patch(f"{self.base}/status/", {}, format="json").status_code, 400)

    def test_cancel_without_reason_is_400_note_error(self):
        response = self.client.patch(f"{self.base}/status/", {"status": "CANCELLED"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("note", response.json())

    def test_confirm_then_cancel_via_api_restocks(self):
        self.client.patch(f"{self.base}/status/", {"status": "CONFIRMED"}, format="json")
        response = self.client.patch(
            f"{self.base}/status/", {"status": "CANCELLED", "note": "customer called"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, Decimal("10.000"))

    def test_insufficient_stock_on_confirm_is_400_and_unchanged(self):
        self.product.stock_quantity = Decimal("1")
        self.product.save()
        response = self.client.patch(f"{self.base}/status/", {"status": "CONFIRMED"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING)

    def test_history_endpoint_lists_changes_in_order(self):
        self.client.patch(f"{self.base}/status/", {"status": "CONFIRMED"}, format="json")
        rows = self.client.get(f"{self.base}/history/").json()
        rows = rows["results"] if isinstance(rows, dict) else rows
        self.assertEqual([r["new_status"] for r in rows], ["PENDING", "CONFIRMED"])
        self.assertEqual(rows[1]["changed_by_username"], self.admin.username)

    # ---- payment endpoint ----

    def test_payment_flow_via_api(self):
        deliver(self.order, self.admin)
        paid = self.client.patch(f"{self.base}/payment/", {"payment_status": "PAID"}, format="json")
        self.assertEqual(paid.status_code, 200)
        self.assertEqual(paid.json()["payment_status"], "PAID")

        refund = self.client.patch(
            f"{self.base}/payment/", {"payment_status": "REFUNDED", "note": "returned"}, format="json"
        )
        self.assertEqual(refund.status_code, 200)

        rows = self.client.get(f"{self.base}/payment/history/").json()
        rows = rows["results"] if isinstance(rows, dict) else rows
        self.assertEqual([r["new_status"] for r in rows], ["UNPAID", "PAID", "REFUNDED"])

    def test_cod_payment_before_delivery_is_400_field_error(self):
        response = self.client.patch(f"{self.base}/payment/", {"payment_status": "PAID"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("payment_status", response.json())  # same shape as status endpoint

    def test_refund_without_reason_is_400_note_error(self):
        deliver(self.order, self.admin)
        self.client.patch(f"{self.base}/payment/", {"payment_status": "PAID"}, format="json")
        response = self.client.patch(f"{self.base}/payment/", {"payment_status": "REFUNDED"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("note", response.json())

    def test_payment_bad_payloads_are_400(self):
        for body in ({}, {"payment_status": "NOPE"}, {"payment_status": "PAID", "note": "x" * 1001}):
            self.assertEqual(
                self.client.patch(f"{self.base}/payment/", body, format="json").status_code, 400, body
            )
