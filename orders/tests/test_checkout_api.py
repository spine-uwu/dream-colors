from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from cart.models import CartItem
from orders.models import Order

from .helpers import (
    add_to_cart, auth_client, make_address, make_product, make_user,
)

URL = "/api/orders/checkout/"


class CheckoutApiTests(TestCase):

    def setUp(self):
        self.user = make_user()
        self.client = auth_client(self.user)
        self.address = make_address(self.user)

    def test_requires_authentication(self):
        response = APIClient().post(URL, {"address_id": 1}, format="json")
        self.assertEqual(response.status_code, 401)

    def test_success_returns_201_and_order_summary(self):
        product = make_product(price="250.00", stock="9")
        add_to_cart(self.user, product, 2)

        response = self.client.post(
            URL, {"address_id": self.address.pk, "customer_note": "Call me"},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        order = response.json()["order"]
        self.assertEqual(order["status"], "PENDING")
        self.assertEqual(order["payment_status"], "UNPAID")
        self.assertEqual(order["total_amount"], "500.00")
        self.assertEqual(order["shipping_address"]["phone"], "01712345678")
        self.assertEqual(len(order["items"]), 1)
        self.assertEqual(Order.objects.count(), 1)

    def test_response_never_exposes_stock_quantity(self):
        add_to_cart(self.user, make_product(stock="9"), 1)
        response = self.client.post(
            URL, {"address_id": self.address.pk}, format="json"
        )
        self.assertNotIn("stock", response.content.decode().lower())

    def test_partial_checkout_by_cart_item_ids(self):
        keep = add_to_cart(self.user, make_product(), 1)
        buy = add_to_cart(self.user, make_product(), 1)
        response = self.client.post(
            URL, {"address_id": self.address.pk, "cart_item_ids": [buy.pk]},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(CartItem.objects.filter(pk=keep.pk).exists())
        self.assertFalse(CartItem.objects.filter(pk=buy.pk).exists())

    def test_missing_address_id_is_400(self):
        response = self.client.post(URL, {}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("address_id", response.json())

    def test_bad_payloads_are_400(self):
        add_to_cart(self.user, make_product(), 1)
        bad = [
            {"address_id": 0},
            {"address_id": "abc"},
            {"address_id": self.address.pk, "cart_item_ids": []},
            {"address_id": self.address.pk, "cart_item_ids": [1, 1]},
            {"address_id": self.address.pk, "cart_item_ids": [-1]},
            {"address_id": self.address.pk, "customer_note": "x" * 1001},
        ]
        for payload in bad:
            response = self.client.post(URL, payload, format="json")
            self.assertEqual(response.status_code, 400, payload)
        self.assertEqual(Order.objects.count(), 0)

    def test_other_users_address_is_400_field_error(self):
        add_to_cart(self.user, make_product(), 1)
        other = make_address(make_user())
        response = self.client.post(URL, {"address_id": other.pk}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("address_id", response.json())

    def test_address_without_phone_is_400(self):
        add_to_cart(self.user, make_product(), 1)
        legacy = make_address(self.user, phone="")
        response = self.client.post(URL, {"address_id": legacy.pk}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("phone", str(response.json()["address_id"]).lower())

    def test_empty_cart_is_400(self):
        response = self.client.post(URL, {"address_id": self.address.pk}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_insufficient_stock_is_400_and_nothing_created(self):
        add_to_cart(self.user, make_product(stock="1"), 5)
        response = self.client.post(URL, {"address_id": self.address.pk}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Order.objects.count(), 0)

    def test_double_submit_creates_one_order(self):
        add_to_cart(self.user, make_product(), 1)
        first = self.client.post(URL, {"address_id": self.address.pk}, format="json")
        second = self.client.post(URL, {"address_id": self.address.pk}, format="json")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 400)
        self.assertEqual(Order.objects.count(), 1)
