"""Races on the catalogue: duplicate creates, slug collisions, stock, primary image."""
import threading
from decimal import Decimal

from django.db import connection
from django.test import TransactionTestCase

from orders.tests.helpers import auth_client, make_admin, make_product
from products.models import Category, Product, ProductImage


def run_parallel(*funcs):
    barrier = threading.Barrier(len(funcs))
    results = [None] * len(funcs)

    def worker(index, func):
        try:
            barrier.wait(timeout=15)
            results[index] = func()
        except Exception as exc:  # noqa: BLE001
            results[index] = exc
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i, f)) for i, f in enumerate(funcs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive(), "thread hung"
    for r in results:
        assert not isinstance(r, Exception), f"unexpected exception: {r!r}"
    return results


class CatalogueRaceTests(TransactionTestCase):

    def setUp(self):
        self.admin = auth_client(make_admin())
        self.cat = Category.objects.create(name="Base", slug="base")

    def create_product(self, name, **extra):
        return lambda: self.admin.post(
            "/api/admin/products/create/",
            {"name": name, "category": self.cat.pk, "price": "10.00", **extra},
            format="json",
        )

    def codes(self, responses):
        return sorted(r.status_code for r in responses)

    def test_same_name_created_twice_gives_one_201_and_one_400(self):
        for i in range(4):
            name = f"Twin {i}"
            responses = run_parallel(self.create_product(name), self.create_product(name))
            self.assertEqual(self.codes(responses), [201, 400], name)
            self.assertEqual(Product.objects.filter(name=name).count(), 1)

    def test_names_differing_only_by_case_race_to_one_winner(self):
        for i in range(4):
            responses = run_parallel(
                self.create_product(f"Festive {i}"), self.create_product(f"FESTIVE {i}"))
            self.assertEqual(self.codes(responses), [201, 400])

    def test_same_auto_slug_race_gives_two_distinct_slugs_no_errors(self):
        for i in range(4):
            a, b = f"Red Saree {i}", f"red-saree-{i}"   # different names, same slug
            responses = run_parallel(self.create_product(a), self.create_product(b))
            self.assertEqual(self.codes(responses), [201, 201])
            slugs = sorted(r.json()["slug"] for r in responses)
            self.assertEqual(slugs, [f"red-saree-{i}", f"red-saree-{i}-2"])

    def test_concurrent_sales_never_oversell(self):
        product = make_product(stock="10")
        url = f"/api/admin/products/{product.pk}/stock-movements/"
        body = {"movement_type": "SALE", "source": "FACEBOOK", "quantity": "3", "reason": "sale"}
        responses = run_parallel(*[
            (lambda: self.admin.post(url, body, format="json")) for _ in range(6)
        ])
        self.assertEqual(self.codes(responses), [201, 201, 201, 400, 400, 400])
        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, Decimal("1.000"))

    def test_concurrent_set_primary_leaves_exactly_one_primary(self):
        product = make_product()
        images = [
            ProductImage.objects.create(
                product=product, processing_status="COMPLETED", processed_image="p.webp")
            for _ in range(3)
        ]
        responses = run_parallel(*[
            (lambda img=img: self.admin.patch(f"/api/images/{img.pk}/primary/"))
            for img in images
        ])
        self.assertEqual(self.codes(responses), [200, 200, 200])
        self.assertEqual(ProductImage.objects.filter(product=product, is_primary=True).count(), 1)