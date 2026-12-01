from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from orders.tests.helpers import auth_client, make_admin, make_user
from products.models import Brand, Category, Product
from users.models import User


def rows(response):
    data = response.json()
    return data["results"] if isinstance(data, dict) else data


class CatalogueBase(TestCase):

    def setUp(self):
        self.admin = auth_client(make_admin())
        self.customer = auth_client(make_user())
        self.seller = auth_client(make_user(role=User.Role.SELLER))
        self.anon = APIClient()
        self.category = Category.objects.create(name="Sarees", slug="sarees")

    def product(self, name="Red Saree", **extra):
        defaults = dict(
            slug=name.lower().replace(" ", "-"), category=self.category,
            price=Decimal("1000.00"), stock_quantity=Decimal("5"),
        )
        defaults.update(extra)
        return Product.objects.create(name=name, **defaults)


BAD_SLUGS = ["A B", "UPPER", "a/b", "a--b", "-a", "a-", "a?b=1", "../x", "a_b", "সাড়ি"]


class NameSlugApiMixin:
    """Same rules for categories and brands. Subclasses set url/model."""

    url = None
    model = None

    def create(self, client=None, **data):
        return (client or self.admin).post(self.url, data, format="json")

    def test_only_admin_can_write(self):
        for client, expected in ((self.anon, 401), (self.customer, 403), (self.seller, 403)):
            self.assertEqual(self.create(client, name="X").status_code, expected)
        self.assertFalse(self.model.objects.filter(name="X").exists())

    def test_slug_auto_generated_and_deduplicated(self):
        first = self.create(name="Silk Wear")
        second = self.create(name="Silk Wear!")
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(first.json()["slug"], "silk-wear")
        self.assertEqual(second.json()["slug"], "silk-wear-2")

    def test_blank_slug_is_treated_as_omitted(self):
        response = self.create(name="Cotton Wear", slug="  ")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["slug"], "cotton-wear")

    def test_explicit_slug_is_used(self):
        response = self.create(name="Fancy", slug="my-custom-slug")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["slug"], "my-custom-slug")

    def test_invalid_slugs_rejected(self):
        for slug in BAD_SLUGS:
            response = self.create(name=f"N {slug}", slug=slug)
            self.assertEqual(response.status_code, 400, slug)
            self.assertIn("slug", response.json())

    def test_duplicate_slug_rejected(self):
        self.create(name="One", slug="same")
        response = self.create(name="Two", slug="same")
        self.assertEqual(response.status_code, 400)
        self.assertIn("slug", response.json())

    def test_names_are_unique_ignoring_case(self):
        self.create(name="Festive")
        for variant in ("festive", "FESTIVE", "Festive"):
            response = self.create(name=variant, slug=f"v-{variant.lower()}-x")
            self.assertEqual(response.status_code, 400, variant)
            self.assertIn("name", response.json())

    def test_missing_or_blank_name_rejected(self):
        self.assertEqual(self.create(slug="x").status_code, 400)
        self.assertEqual(self.create(name="   ").status_code, 400)
        self.assertEqual(self.create(name="n" * 101).status_code, 400)

    def test_rename_keeps_slug_and_case_change_of_own_name_is_allowed(self):
        created = self.create(name="festive").json()
        url = f"{self.url}{created[self.pk_field]}/"
        renamed = self.admin.patch(url, {"name": "Festive Wear"}, format="json")
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["slug"], "festive")
        recased = self.admin.patch(url, {"name": "FESTIVE WEAR"}, format="json")
        self.assertEqual(recased.status_code, 200)

    def test_rename_to_another_records_name_rejected_ignoring_case(self):
        self.create(name="Alpha")
        beta = self.create(name="Beta").json()
        response = self.admin.patch(
            f"{self.url}{beta[self.pk_field]}/", {"name": "ALPHA"}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_update_slug_rules(self):
        record = self.create(name="Gamma").json()
        other = self.create(name="Delta").json()
        url = f"{self.url}{record[self.pk_field]}/"
        self.assertEqual(self.admin.patch(url, {"slug": "Bad Slug"}, format="json").status_code, 400)
        self.assertEqual(self.admin.patch(url, {"slug": other["slug"]}, format="json").status_code, 400)
        self.assertEqual(self.admin.patch(url, {"slug": ""}, format="json").json()["slug"], "gamma")
        self.assertEqual(self.admin.patch(url, {"slug": "gamma-new"}, format="json").json()["slug"], "gamma-new")

    def test_public_sees_only_active_admin_sees_all(self):
        self.create(name="Visible")
        self.model.objects.create(name="Hidden", slug="hidden", is_active=False)
        public = [r["name"] for r in rows(self.anon.get(self.url))]
        admin = [r["name"] for r in rows(self.admin.get(self.url))]
        self.assertIn("Visible", public)
        self.assertNotIn("Hidden", public)
        self.assertIn("Hidden", admin)
        self.assertIn("Visible", admin)

    def test_inactive_detail_is_404_for_public_200_for_admin(self):
        hidden = self.model.objects.create(name="Hidden", slug="hidden", is_active=False)
        url = f"{self.url}{hidden.pk}/"
        self.assertEqual(self.anon.get(url).status_code, 404)
        self.assertEqual(self.customer.get(url).status_code, 404)
        self.assertEqual(self.admin.get(url).status_code, 200)

    def test_list_is_sorted_by_name(self):
        for name in ("Zed", "Alpha", "Mid"):
            self.create(name=name)
        names = [r["name"] for r in rows(self.anon.get(self.url))]
        self.assertEqual(names, sorted(names))

    def test_customer_cannot_update_or_delete(self):
        record = self.create(name="Locked").json()
        url = f"{self.url}{record[self.pk_field]}/"
        for method in ("patch", "put", "delete"):
            self.assertEqual(getattr(self.customer, method)(url, {"name": "Z"}, format="json").status_code, 403)
            self.assertEqual(getattr(self.anon, method)(url, {"name": "Z"}, format="json").status_code, 401)

    def test_read_only_fields_cannot_be_forged(self):
        response = self.create(name="Forged", **{self.pk_field: 99999, "created_at": "2001-01-01T00:00:00Z"})
        self.assertEqual(response.status_code, 201)
        self.assertNotEqual(response.json()[self.pk_field], 99999)
        self.assertNotEqual(response.json()["created_at"][:4], "2001")


class CategoryApiTests(NameSlugApiMixin, CatalogueBase):
    url = "/api/category/"
    model = Category
    pk_field = "CategoryId"

    def test_delete_empty_category_succeeds(self):
        empty = Category.objects.create(name="Empty", slug="empty")
        self.assertEqual(self.admin.delete(f"{self.url}{empty.pk}/").status_code, 204)
        self.assertFalse(Category.objects.filter(pk=empty.pk).exists())

    def test_delete_category_with_products_is_409_not_500(self):
        self.product()
        response = self.admin.delete(f"{self.url}{self.category.pk}/")
        self.assertEqual(response.status_code, 409)
        self.assertIn("Deactivate", response.json()["detail"])
        self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())

    def test_deactivating_category_via_api(self):
        response = self.admin.patch(f"{self.url}{self.category.pk}/", {"is_active": False}, format="json")
        self.assertEqual(response.status_code, 200)
        self.category.refresh_from_db()
        self.assertFalse(self.category.is_active)


class BrandApiTests(NameSlugApiMixin, CatalogueBase):
    url = "/api/brand/"
    model = Brand
    pk_field = "BrandId"

    def test_deleting_brand_keeps_products_without_brand(self):
        brand = Brand.objects.create(name="Aarong", slug="aarong")
        product = self.product(brand=brand)
        self.assertEqual(self.admin.delete(f"{self.url}{brand.pk}/").status_code, 204)
        product.refresh_from_db()
        self.assertIsNone(product.brand)


class AdminProductPermissionTests(CatalogueBase):

    def test_every_admin_product_endpoint_is_admin_only(self):
        p = self.product()
        endpoints = [
            ("get", "/api/admin/products/", None),
            ("post", "/api/admin/products/create/", {"name": "N", "category": self.category.pk, "price": "5.00"}),
            ("get", f"/api/admin/products/{p.pk}/", None),
            ("patch", f"/api/admin/products/{p.pk}/update/", {"price": "5.00"}),
            ("patch", f"/api/admin/products/{p.pk}/status/", {"is_active": False}),
            ("post", f"/api/admin/products/{p.pk}/stock-movements/", {"movement_type": "RECEIPT", "source": "MANUAL", "quantity": "1", "reason": "x"}),
            ("get", f"/api/admin/products/{p.pk}/stock-history/", None),
        ]
        for client, expected in ((self.anon, 401), (self.customer, 403), (self.seller, 403)):
            for method, url, body in endpoints:
                response = getattr(client, method)(url, body, format="json") if body else getattr(client, method)(url)
                self.assertEqual(response.status_code, expected, (expected, method, url))
        p.refresh_from_db()
        self.assertEqual(p.price, Decimal("1000.00"))
        self.assertTrue(p.is_active)
        self.assertEqual(p.stock_quantity, Decimal("5"))
        self.assertEqual(Product.objects.count(), 1)

    def test_admin_role_and_superuser_allowed(self):
        su = User.objects.create_superuser("root", "root@example.com", "password12345")
        for client in (self.admin, auth_client(su)):
            self.assertEqual(client.get("/api/admin/products/").status_code, 200)


class AdminProductCreateTests(CatalogueBase):
    URL = "/api/admin/products/create/"

    def payload(self, **extra):
        return {"name": "Cotton Kurti", "category": self.category.pk,
                "price": "1200.00", "unit_of_measure": "PCS", **extra}

    def post(self, **extra):
        return self.admin.post(self.URL, self.payload(**extra), format="json")

    def test_create_returns_full_record_with_id_and_autoslug(self):
        response = self.post()
        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(data["slug"], "cotton-kurti")
        self.assertEqual(data["stock_quantity"], "0.000")
        self.assertTrue(data["is_active"])
        self.assertFalse(data["is_available"])
        self.assertEqual(Product.objects.get(pk=data["ProductId"]).name, "Cotton Kurti")

    def test_colliding_auto_slug_gets_suffix(self):
        self.post(name="Red Kurti")
        second = self.post(name="red-kurti")
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second.json()["slug"], "red-kurti-2")

    def test_stock_and_active_flag_cannot_be_set_on_create(self):
        response = self.post(stock_quantity="500", is_active=False)
        data = response.json()
        self.assertEqual(data["stock_quantity"], "0.000")
        self.assertTrue(data["is_active"])

    def test_goj_product(self):
        response = self.post(name="Silk Cloth", unit_of_measure="GOJ")
        self.assertEqual(response.json()["unit_of_measure"], "GOJ")

    def test_invalid_input_rejected(self):
        cases = {
            "price": ["0", "-5", "0.001", "10.001", "abc", "99999999999", None],
            "unit_of_measure": ["KG", ""],
            "category": [999999, "x", None],
            "brand": [999999],
            "name": ["", "   ", "n" * 101, None],
            "slug": BAD_SLUGS,
        }
        for field, values in cases.items():
            for value in values:
                response = self.post(**{field: value})
                self.assertEqual(response.status_code, 400, (field, value))
        self.assertEqual(Product.objects.count(), 0)

    def test_missing_required_fields(self):
        for field in ("name", "category", "price"):
            data = self.payload()
            del data[field]
            self.assertEqual(self.admin.post(self.URL, data, format="json").status_code, 400, field)

    def test_duplicate_name_ignoring_case_and_duplicate_slug(self):
        self.post(name="Unique Item", slug="unique-item")
        self.assertEqual(self.post(name="UNIQUE ITEM").status_code, 400)
        self.assertEqual(self.post(name="Other", slug="unique-item").status_code, 400)
        self.assertEqual(Product.objects.count(), 1)


class AdminProductUpdateTests(CatalogueBase):

    def setUp(self):
        super().setUp()
        self.p = self.product(name="Blue Kurti", unit_of_measure="PCS")
        self.url = f"/api/admin/products/{self.p.pk}/update/"

    def test_patch_returns_full_record(self):
        response = self.admin.patch(self.url, {"price": "1250.50", "description": "new"}, format="json")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["ProductId"], self.p.pk)
        self.assertEqual(data["price"], "1250.50")
        self.assertEqual(data["stock_quantity"], "5.000")

    def test_unit_of_measure_is_immutable(self):
        response = self.admin.patch(self.url, {"unit_of_measure": "GOJ"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("unit_of_measure", response.json())
        self.p.refresh_from_db()
        self.assertEqual(self.p.unit_of_measure, "PCS")

    def test_unit_change_with_fractional_stock_is_400_not_500(self):
        goj = self.product(name="Silk Roll", unit_of_measure="GOJ", stock_quantity=Decimal("2.500"))
        response = self.admin.patch(f"/api/admin/products/{goj.pk}/update/", {"unit_of_measure": "PCS"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_resending_same_unit_is_fine(self):
        response = self.admin.patch(self.url, {"unit_of_measure": "PCS", "price": "2.00"}, format="json")
        self.assertEqual(response.status_code, 200)

    def test_put_with_full_payload(self):
        body = {"name": "Blue Kurti v2", "category": self.category.pk, "price": "999.00", "unit_of_measure": "PCS", "is_active": True}
        response = self.admin.put(self.url, body, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["name"], "Blue Kurti v2")
        self.assertEqual(response.json()["slug"], "blue-kurti")  # slug kept

    def test_stock_cannot_be_changed_through_update(self):
        response = self.admin.patch(self.url, {"stock_quantity": "999"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.p.refresh_from_db()
        self.assertEqual(self.p.stock_quantity, Decimal("5"))

    def test_validation(self):
        for body in ({"price": "0"}, {"price": "-1"}, {"slug": "Bad Slug"}, {"name": ""},
                     {"category": 999999}, {"price": "x"}):
            self.assertEqual(self.admin.patch(self.url, body, format="json").status_code, 400, body)

    def test_duplicates_rejected_on_update(self):
        other = self.product(name="Other Item")
        self.assertEqual(self.admin.patch(self.url, {"name": "OTHER ITEM"}, format="json").status_code, 400)
        self.assertEqual(self.admin.patch(self.url, {"slug": other.slug}, format="json").status_code, 400)
        self.assertEqual(self.admin.patch(self.url, {"name": "BLUE KURTI"}, format="json").status_code, 200)

    def test_unknown_product_is_404(self):
        self.assertEqual(self.admin.patch("/api/admin/products/999999/update/", {"price": "1.00"}, format="json").status_code, 404)
        self.assertEqual(self.admin.get("/api/admin/products/999999/").status_code, 404)

    def test_status_endpoint_toggles_activity(self):
        url = f"/api/admin/products/{self.p.pk}/status/"
        self.assertEqual(self.admin.patch(url, {"is_active": False}, format="json").status_code, 200)
        self.p.refresh_from_db()
        self.assertFalse(self.p.is_active)
        self.admin.patch(url, {"is_active": True}, format="json")
        self.p.refresh_from_db()
        self.assertTrue(self.p.is_active)
        self.assertEqual(self.admin.patch(url, {"is_active": "maybe"}, format="json").status_code, 400)

    def test_detail_shows_internal_fields_to_admin(self):
        data = self.admin.get(f"/api/admin/products/{self.p.pk}/").json()
        self.assertEqual(data["stock_quantity"], "5.000")
        self.assertIn("is_active", data)


class AdminProductListTests(CatalogueBase):

    def setUp(self):
        super().setUp()
        other_cat = Category.objects.create(name="Kurtis", slug="kurtis")
        self.brand = Brand.objects.create(name="Aarong", slug="aarong")
        self.saree = self.product("Red Saree", unit_of_measure="GOJ", stock_quantity=Decimal("5"), brand=self.brand, price=Decimal("3000"))
        self.kurti = self.product("Blue Kurti", category=other_cat, stock_quantity=Decimal("0"), price=Decimal("900"))
        self.green = self.product("Green Saree", stock_quantity=Decimal("3"), brand=self.brand, is_active=False, price=Decimal("2000"))

    def names(self, **params):
        response = self.admin.get("/api/admin/products/", params)
        self.assertEqual(response.status_code, 200, params)
        return [r["name"] for r in response.json()["results"]]

    def test_search_by_name_and_slug(self):
        self.assertEqual(sorted(self.names(search="saree")), ["Green Saree", "Red Saree"])
        self.assertEqual(self.names(search="blue-kurti"), ["Blue Kurti"])
        self.assertEqual(self.names(search="no-such-thing"), [])

    def test_filters(self):
        self.assertEqual(sorted(self.names(category=self.category.pk)), ["Green Saree", "Red Saree"])
        self.assertEqual(sorted(self.names(brand=self.brand.pk)), ["Green Saree", "Red Saree"])
        self.assertEqual(self.names(is_active="false"), ["Green Saree"])
        self.assertEqual(sorted(self.names(is_active="true")), ["Blue Kurti", "Red Saree"])
        self.assertEqual(self.names(unit_of_measure="GOJ"), ["Red Saree"])
        self.assertEqual(sorted(self.names(in_stock="true")), ["Green Saree", "Red Saree"])
        self.assertEqual(self.names(in_stock="false"), ["Blue Kurti"])
        self.assertEqual(sorted(self.names(max_stock="3")), ["Blue Kurti", "Green Saree"])

    def test_filters_combine(self):
        self.assertEqual(self.names(search="saree", is_active="true"), ["Red Saree"])

    def test_ordering(self):
        self.assertEqual(self.names(ordering="price"), ["Blue Kurti", "Green Saree", "Red Saree"])
        self.assertEqual(self.names(ordering="-price"), ["Red Saree", "Green Saree", "Blue Kurti"])
        self.assertEqual(self.names(ordering="stock_quantity")[0], "Blue Kurti")
        self.assertEqual(self.names(ordering="name"), ["Blue Kurti", "Green Saree", "Red Saree"])

    def test_default_order_is_newest_first(self):
        self.assertEqual(self.names(), ["Green Saree", "Blue Kurti", "Red Saree"])

    def test_unknown_ordering_and_invalid_filter_values(self):
        self.assertEqual(self.admin.get("/api/admin/products/", {"ordering": "password"}).status_code, 200)
        self.assertEqual(self.admin.get("/api/admin/products/", {"category": "abc"}).status_code, 400)
        self.assertEqual(self.admin.get("/api/admin/products/", {"max_stock": "abc"}).status_code, 400)

    def test_pagination(self):
        page = self.admin.get("/api/admin/products/", {"page_size": 2}).json()
        self.assertEqual((page["count"], len(page["results"])), (3, 2))
        self.assertIsNotNone(page["next"])