from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from orders.models import Order, OrderStatus
from orders.services import transition_order_status

from .helpers import (
    auth_client, make_admin, make_product, make_user, place_order,
)

LIST = "/api/orders/my/"


class MyOrdersApiTests(TestCase):

    def setUp(self):
        self.user = make_user()
        self.client = auth_client(self.user)
        self.admin = make_admin()

    def test_requires_authentication(self):
        order = place_order(self.user)
        anon = APIClient()
        self.assertEqual(anon.get(LIST).status_code, 401)
        self.assertEqual(anon.get(f"{LIST}{order.pk}/").status_code, 401)

    def test_list_returns_only_own_orders_newest_first(self):
        first = place_order(self.user)
        second = place_order(self.user)
        place_order(make_user())  # someone else's

        data = self.client.get(LIST).json()

        self.assertEqual(data["count"], 2)
        self.assertEqual(
            [row["id"] for row in data["results"]], [second.pk, first.pk]
        )

    def test_list_fields_and_item_count(self):
        place_order(self.user, [(make_product(), 1), (make_product(), 2)])
        row = self.client.get(LIST).json()["results"][0]
        self.assertEqual(row["item_count"], 2)
        self.assertEqual(row["status"], "PENDING")
        self.assertEqual(row["payment_status"], "UNPAID")
        self.assertEqual(
            set(row),
            {"id", "order_number", "status", "payment_method",
             "payment_status", "total_amount", "item_count", "created_at"},
        )

    def test_status_filter_and_pagination(self):
        orders = [place_order(self.user) for _ in range(3)]
        transition_order_status(orders[0].pk, OrderStatus.CONFIRMED, self.admin)

        confirmed = self.client.get(LIST, {"status": "CONFIRMED"}).json()
        self.assertEqual(confirmed["count"], 1)
        self.assertEqual(confirmed["results"][0]["id"], orders[0].pk)

        page = self.client.get(LIST, {"page_size": 2}).json()
        self.assertEqual((page["count"], len(page["results"])), (3, 2))
        self.assertIsNotNone(page["next"])

    def test_empty_list(self):
        data = self.client.get(LIST).json()
        self.assertEqual((data["count"], data["results"]), (0, []))

    def test_detail_contains_items_totals_and_snapshot(self):
        product = make_product(price="250.00")
        order = place_order(self.user, [(product, 2)])
        data = self.client.get(f"{LIST}{order.pk}/").json()

        self.assertEqual(data["order_number"], order.order_number)
        self.assertEqual(data["total_amount"], "500.00")
        self.assertEqual(data["shipping_phone"], "01712345678")
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["product_name"], product.name)
        self.assertEqual(data["items"][0]["quantity"], "2.000")

    def test_timeline_follows_status_progress(self):
        order = place_order(self.user)
        for s in (OrderStatus.CONFIRMED, OrderStatus.PROCESSING, OrderStatus.SHIPPED):
            transition_order_status(order.pk, s, changed_by=self.admin)

        data = self.client.get(f"{LIST}{order.pk}/").json()

        self.assertEqual(
            [e["status"] for e in data["timeline"]],
            ["PENDING", "CONFIRMED", "PROCESSING", "SHIPPED"],
        )
        self.assertEqual(data["status"], "SHIPPED")
        self.assertIsNotNone(data["shipped_at"])
        for event in data["timeline"]:
            self.assertEqual(set(event), {"status", "created_at"})

    def test_other_customers_order_is_404_not_403(self):
        other_order = place_order(make_user())
        self.assertEqual(self.client.get(f"{LIST}{other_order.pk}/").status_code, 404)

    def test_unknown_order_is_404(self):
        self.assertEqual(self.client.get(f"{LIST}999999/").status_code, 404)

    def test_admin_account_only_sees_its_own_orders_here(self):
        place_order(self.user)
        data = auth_client(self.admin).get(LIST).json()
        self.assertEqual(data["count"], 0)

    def test_internal_data_is_never_exposed(self):
        product = make_product(stock="10")
        order = place_order(self.user, [(product, 1)])
        Order.objects.filter(pk=order.pk).update(admin_note="INTERNAL-SECRET-NOTE")
        transition_order_status(order.pk, OrderStatus.CONFIRMED, self.admin)
        transition_order_status(
            order.pk, OrderStatus.CANCELLED, self.admin, "INTERNAL-CANCEL-REASON"
        )

        body = (
            self.client.get(f"{LIST}{order.pk}/").content.decode()
            + self.client.get(LIST).content.decode()
        )

        for secret in ("INTERNAL-SECRET-NOTE", "INTERNAL-CANCEL-REASON",
                       self.admin.username, "admin_note", "stock",
                       "changed_by", "tracking_token"):
            self.assertNotIn(secret, body, secret)

    def test_snapshots_survive_later_address_and_product_edits(self):
        product = make_product(price="100.00", name="Original Name")
        order = place_order(self.user, [(product, 1)])
        product.name, product.price = "Renamed", 1
        product.save()
        order.shipping_address.city = "Elsewhere"
        order.shipping_address.save()

        data = self.client.get(f"{LIST}{order.pk}/").json()

        self.assertEqual(data["items"][0]["product_name"], "Original Name")
        self.assertEqual(data["shipping_city"], "Dhaka")

    def test_read_only_endpoints(self):
        order = place_order(self.user)
        for url in (LIST, f"{LIST}{order.pk}/"):
            for method in ("post", "put", "patch", "delete"):
                response = getattr(self.client, method)(url, {}, format="json")
                self.assertEqual(response.status_code, 405, (method, url))

    def test_query_count_does_not_grow_with_orders(self):
        place_order(self.user)
        with CaptureQueriesContext(connection) as one:
            self.client.get(LIST)
        for _ in range(5):
            place_order(self.user)
        with CaptureQueriesContext(connection) as many:
            self.client.get(LIST)
        self.assertEqual(len(many), len(one))

    def test_detail_query_count_is_constant_in_item_count(self):
        small = place_order(self.user, [(make_product(), 1)])
        big = place_order(self.user, [(make_product(), 1) for _ in range(6)])
        with CaptureQueriesContext(connection) as q_small:
            self.client.get(f"{LIST}{small.pk}/")
        with CaptureQueriesContext(connection) as q_big:
            self.client.get(f"{LIST}{big.pk}/")
        self.assertEqual(len(q_small), len(q_big))