"""Every list/timeline must be deterministic when timestamps tie.

Windows' clock ticks about every 15 ms, so rows created back-to-back can share
a created_at. Ordering by created_at alone then returns them in arbitrary
order. These tests force exact ties and also scramble the physical row order
(rewriting rows in an unhelpful order) so the database cannot get lucky.
"""
from datetime import datetime, timezone as dt_timezone

from django.apps import apps
from django.test import TestCase

from cart.models import CartItem
from orders.models import Order, OrderItem, OrderStatusHistory, PaymentHistory
from orders.services import transition_order_status, transition_payment_status
from orders.tests.helpers import (
    add_to_cart, auth_client, make_admin, make_product, make_user, place_order,
)
from products.models import ProductImage, StockMovement

FIXED = datetime(2026, 11, 20, 10, 0, 0, tzinfo=dt_timezone.utc)


def tie(queryset, field="created_at", newest_first=False):
    """Give every row the same timestamp and scramble the physical order.

    Rows are rewritten one by one; Postgres stores each new row version after
    the previous ones, so a sort that ties on the timestamp returns rows in
    the order they were rewritten. For lists sorted newest-first we rewrite
    oldest-first (and vice versa) so a missing tie-breaker shows up.
    """
    model = queryset.model
    rows = list(queryset.order_by("pk"))

    if not newest_first:
        rows.reverse()

    for row in rows:
        model.objects.filter(pk=row.pk).update(**{field: FIXED})


class TimelineOrderingTests(TestCase):

    def setUp(self):
        self.admin_user = make_admin()
        self.admin = auth_client(self.admin_user)
        self.customer = make_user()
        self.order = place_order(self.customer)
        for status in ("CONFIRMED", "PROCESSING", "SHIPPED", "DELIVERED"):
            transition_order_status(self.order.pk, status, self.admin_user)

    def test_status_history_is_in_lifecycle_order_when_timestamps_tie(self):
        tie(OrderStatusHistory.objects.filter(order=self.order))
        expected = ["PENDING", "CONFIRMED", "PROCESSING", "SHIPPED", "DELIVERED"]

        rows = self.admin.get(f"/api/orders/admin/{self.order.pk}/history/").json()
        rows = rows["results"] if isinstance(rows, dict) else rows
        self.assertEqual([r["new_status"] for r in rows], expected)

        timeline = auth_client(self.customer).get(f"/api/orders/my/{self.order.pk}/").json()["timeline"]
        self.assertEqual([e["status"] for e in timeline], expected)

        self.assertEqual(self.order.status_history.last().new_status, "DELIVERED")
        self.assertEqual(self.order.status_history.first().new_status, "PENDING")

    def test_payment_history_is_in_order_when_timestamps_tie(self):
        transition_payment_status(self.order.pk, "PAID", self.admin_user)
        transition_payment_status(self.order.pk, "REFUNDED", self.admin_user, "returned")
        tie(PaymentHistory.objects.filter(order=self.order))

        rows = self.admin.get(f"/api/orders/admin/{self.order.pk}/payment/history/").json()
        rows = rows["results"] if isinstance(rows, dict) else rows
        self.assertEqual([r["new_status"] for r in rows], ["UNPAID", "PAID", "REFUNDED"])
        self.assertEqual(self.order.payment_history.last().new_status, "REFUNDED")

    def test_order_items_keep_a_stable_order(self):
        order = place_order(make_user(), [(make_product(), 1), (make_product(), 2), (make_product(), 3)])
        tie(OrderItem.objects.filter(order=order))
        ids = [i.pk for i in order.items.all()]
        self.assertEqual(ids, sorted(ids))
        detail = auth_client(order.user).get(f"/api/orders/my/{order.pk}/").json()
        self.assertEqual([i["quantity"] for i in detail["items"]], ["1.000", "2.000", "3.000"])


class ListPaginationTests(TestCase):

    def collect(self, client, url, page_size=2):
        seen, page = [], 1
        while True:
            data = client.get(url, {"page_size": page_size, "page": page}).json()
            seen += [row["id"] if "id" in row else row["ProductId"] for row in data["results"]]
            if not data["next"]:
                return seen
            page += 1

    def test_admin_order_list_pages_are_complete_and_newest_first(self):
        orders = [place_order(make_user()) for _ in range(5)]
        tie(Order.objects.all(), newest_first=True)
        seen = self.collect(auth_client(make_admin()), "/api/orders/admin/")
        self.assertEqual(seen, sorted((o.pk for o in orders), reverse=True))

    def test_customer_order_list_is_stable(self):
        user = make_user()
        orders = [place_order(user) for _ in range(5)]
        tie(Order.objects.all(), newest_first=True)
        seen = self.collect(auth_client(user), "/api/orders/my/")
        self.assertEqual(seen, sorted((o.pk for o in orders), reverse=True))

    def test_public_product_list_pages_are_complete_and_newest_first(self):
        products = [make_product() for _ in range(5)]
        from products.models import Product
        tie(Product.objects.all(), newest_first=True)
        seen = self.collect(auth_client(make_user()), "/api/products/")
        self.assertEqual(seen, sorted((p.pk for p in products), reverse=True))

    def test_admin_product_list_pages_are_complete_and_newest_first(self):
        products = [make_product() for _ in range(5)]
        from products.models import Product
        tie(Product.objects.all(), newest_first=True)
        seen = self.collect(auth_client(make_admin()), "/api/admin/products/")
        self.assertEqual(seen, sorted((p.pk for p in products), reverse=True))

    def test_stock_history_is_newest_first_when_timestamps_tie(self):
        admin_user = make_admin()
        product = make_product(stock="10")
        client = auth_client(admin_user)
        for qty in ("1", "2", "3", "4"):
            client.post(f"/api/admin/products/{product.pk}/stock-movements/",
                        {"movement_type": "RECEIPT", "source": "MANUAL", "quantity": qty, "reason": f"r{qty}"}, format="json")
        tie(StockMovement.objects.filter(product=product), newest_first=True)
        rows = client.get(f"/api/admin/products/{product.pk}/stock-history/").json()["results"]
        self.assertEqual([r["reason"] for r in rows], ["r4", "r3", "r2", "r1"])


class CartAndImageOrderingTests(TestCase):

    def test_cart_items_keep_insertion_order_when_timestamps_tie(self):
        user = make_user()
        products = [make_product() for _ in range(4)]
        for index, product in enumerate(products, start=1):
            add_to_cart(user, product, index)
        tie(CartItem.objects.filter(cart__user=user))
        data = auth_client(user).get("/api/cart/").json()
        items = data["items"] if "items" in data else data["results"]
        self.assertEqual([i["quantity"] for i in items], ["1.000", "2.000", "3.000", "4.000"])

    def test_public_images_are_primary_first_then_oldest_first(self):
        product = make_product()
        images = [
            ProductImage.objects.create(product=product, processing_status="COMPLETED",
                                        processed_image=f"p{i}.webp", is_primary=(i == 3))
            for i in range(1, 5)
        ]
        tie(ProductImage.objects.filter(product=product))
        data = auth_client(make_user()).get(f"/api/products/{product.pk}/").json()
        self.assertEqual([i["ProductImageId"] for i in data["images"]],
                         [images[2].pk, images[0].pk, images[1].pk, images[3].pk])


class ModelOrderingGuardTests(TestCase):

    def test_every_model_ordering_ends_in_a_unique_tiebreaker(self):
        """A default ordering that can tie makes pagination and timelines flaky."""
        project_apps = {"users", "products", "cart", "orders", "analytics"}
        problems = []

        for model in apps.get_models():
            if model._meta.app_label not in project_apps or not model._meta.ordering:
                continue

            fields = [o.lstrip("-") for o in model._meta.ordering]
            unique = {"pk", "id", model._meta.pk.name}
            unique |= {f.name for f in model._meta.fields if f.unique}

            if not (set(fields) & unique):
                problems.append(f"{model.__name__}: {model._meta.ordering}")

        self.assertEqual(problems, [], "Add the primary key to these orderings")

        