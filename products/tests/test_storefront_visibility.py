from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from rest_framework.test import APIClient

from cart.models import CartItem
from cart.services import add_item, update_item_quantity
from orders.models import Order
from orders.services import checkout_order
from orders.tests.helpers import (
    add_to_cart, auth_client, make_address, make_admin, make_user,
)
from products.models import Brand, Category, Product


def results(response):
    data = response.json()
    return data["results"] if isinstance(data, dict) else data


class StorefrontVisibilityTests(TestCase):

    def setUp(self):
        self.anon = APIClient()
        self.admin = auth_client(make_admin())
        self.cat = Category.objects.create(name="Sarees", slug="sarees")
        self.other_cat = Category.objects.create(name="Kurtis", slug="kurtis")
        self.saree = Product.objects.create(
            name="Red Saree", slug="red-saree", category=self.cat,
            price=Decimal("1000"), stock_quantity=Decimal("5"))
        self.kurti = Product.objects.create(
            name="Blue Kurti", slug="blue-kurti", category=self.other_cat,
            price=Decimal("500"), stock_quantity=Decimal("0"))

    def listed(self, **params):
        response = self.anon.get("/api/products/", params)
        self.assertEqual(response.status_code, 200)
        return sorted(p["name"] for p in results(response))

    def set_category_active(self, category, active):
        response = self.admin.patch(
            f"/api/category/{category.pk}/", {"is_active": active}, format="json")
        self.assertEqual(response.status_code, 200)

    def test_active_products_visible_in_list_and_detail(self):
        self.assertEqual(self.listed(), ["Blue Kurti", "Red Saree"])
        self.assertEqual(self.anon.get(f"/api/products/{self.saree.pk}/").status_code, 200)

    def test_inactive_product_hidden(self):
        self.saree.is_active = False
        self.saree.save()
        self.assertEqual(self.listed(), ["Blue Kurti"])
        self.assertEqual(self.anon.get(f"/api/products/{self.saree.pk}/").status_code, 404)

    def test_inactive_category_hides_category_and_all_its_products(self):
        self.set_category_active(self.cat, False)

        self.assertEqual(self.listed(), ["Blue Kurti"])
        self.assertEqual(self.anon.get(f"/api/products/{self.saree.pk}/").status_code, 404)
        names = [c["name"] for c in results(self.anon.get("/api/category/"))]
        self.assertNotIn("Sarees", names)
        self.assertIn("Kurtis", names)

    def test_reactivating_category_restores_products(self):
        self.set_category_active(self.cat, False)
        self.set_category_active(self.cat, True)
        self.assertEqual(self.listed(), ["Blue Kurti", "Red Saree"])
        self.assertEqual(self.anon.get(f"/api/products/{self.saree.pk}/").status_code, 200)

    def test_filtering_or_searching_by_inactive_category_finds_nothing(self):
        self.set_category_active(self.cat, False)
        self.assertEqual(self.listed(category=self.cat.pk), [])
        self.assertEqual(self.listed(search="Sarees"), [])

    def test_admin_still_sees_everything(self):
        self.set_category_active(self.cat, False)
        response = self.admin.get("/api/admin/products/")
        self.assertEqual(response.json()["count"], 2)
        self.assertEqual(self.admin.get(f"/api/admin/products/{self.saree.pk}/").status_code, 200)

    def test_inactive_brand_hidden_from_brand_list_but_products_stay(self):
        brand = Brand.objects.create(name="OldBrand", slug="oldbrand", is_active=False)
        self.saree.brand = brand
        self.saree.save()
        names = [b["name"] for b in results(self.anon.get("/api/brand/"))]
        self.assertNotIn("OldBrand", names)
        self.assertIn("Red Saree", self.listed())

    def test_public_payloads_have_no_internal_fields(self):
        item = results(self.anon.get("/api/products/"))[0]
        self.assertEqual(set(item), {
            "ProductId", "name", "slug", "description", "category", "brand",
            "price", "unit_of_measure", "is_available", "primary_image"})
        detail = self.anon.get(f"/api/products/{self.saree.pk}/").json()
        self.assertEqual(set(detail), {
            "ProductId", "name", "slug", "description", "category", "brand",
            "price", "unit_of_measure", "is_available", "images", "created_at"})
        self.assertNotIn("stock_quantity", str(item) + str(detail))
        self.assertTrue(detail["is_available"])
        self.assertFalse(self.anon.get(f"/api/products/{self.kurti.pk}/").json()["is_available"])

    def test_public_ordering_and_search_work_and_unknown_ordering_is_ignored(self):
        names = [p["name"] for p in results(self.anon.get("/api/products/", {"ordering": "price"}))]
        self.assertEqual(names, ["Blue Kurti", "Red Saree"])
        self.assertEqual(self.anon.get("/api/products/", {"ordering": "stock_quantity"}).status_code, 200)
        self.assertEqual(self.listed(search="saree"), ["Red Saree"])


class InactiveCategoryCartAndCheckoutTests(TestCase):
    """A hidden category's products must also be unbuyable."""

    def setUp(self):
        self.user = make_user()
        self.address = make_address(self.user)
        self.cat = Category.objects.create(name="Sarees", slug="sarees")
        self.product = Product.objects.create(
            name="Red Saree", slug="red-saree", category=self.cat,
            price=Decimal("1000"), stock_quantity=Decimal("5"))

    def deactivate(self):
        self.cat.is_active = False
        self.cat.save()

    def test_cannot_add_product_from_inactive_category(self):
        self.deactivate()
        with self.assertRaises(ValidationError):
            add_item(self.user, self.product.pk, 1)
        client = auth_client(self.user)
        response = client.post("/api/cart/items/", {"product_id": self.product.pk, "quantity": "1"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(CartItem.objects.count(), 0)

    def test_cannot_increase_quantity_after_category_deactivated(self):
        item = add_to_cart(self.user, self.product, 1)
        self.deactivate()
        with self.assertRaises(ValidationError):
            update_item_quantity(self.user, item.pk, 2)

    def test_checkout_rejects_items_from_inactive_category_and_changes_nothing(self):
        add_to_cart(self.user, self.product, 1)
        self.deactivate()
        with self.assertRaises(ValidationError) as ctx:
            checkout_order(self.user, self.address.pk)
        self.assertIn("cart_item_ids", ctx.exception.message_dict)
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(CartItem.objects.count(), 1)

    def test_checkout_works_again_after_reactivation(self):
        add_to_cart(self.user, self.product, 1)
        self.deactivate()
        self.cat.is_active = True
        self.cat.save()
        self.assertEqual(checkout_order(self.user, self.address.pk).items.count(), 1)