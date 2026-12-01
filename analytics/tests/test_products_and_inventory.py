from decimal import Decimal

from django.test import TestCase

from products.models import Product

from .helpers import BASE, auth_client, make_admin, make_order, make_product

RANGE = {"from": "2026-11-01", "to": "2026-11-30"}


class ProductAnalyticsBase(TestCase):

    def setUp(self):
        self.client = auth_client(make_admin())

    def get(self, endpoint, **params):
        response = self.client.get(BASE + endpoint, params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def build_sales(self):
        self.saree = make_product(name="Red Saree", price="1000.00", stock="1000")
        self.roll = make_product(name="Silk Roll", price="500.00", stock="1000", unit="GOJ")
        self.kurti = make_product(name="Blue Kurti", price="300.00", stock="1000")
        # counted: confirmed-and-beyond, placed in November
        make_order(placed="2026-11-10", status="DELIVERED", total=None, lines=[(self.saree, 2), (self.roll, "3.5")])
        make_order(placed="2026-11-11", status="CONFIRMED", total=None, lines=[(self.saree, 1), (self.kurti, 4)])
        # ignored: pending, cancelled, outside the range
        make_order(placed="2026-11-12", status="PENDING", total=None, lines=[(self.kurti, 100)])
        make_order(placed="2026-11-13", status="CANCELLED", total=None, lines=[(self.saree, 50)])
        make_order(placed="2026-10-01", status="SHIPPED", total=None, lines=[(self.roll, 10)])


class TopProductsTests(ProductAnalyticsBase):

    def test_ranked_by_revenue_by_default(self):
        self.build_sales()
        data = self.get("top-products/", **RANGE)
        self.assertEqual(data["metric"], "revenue")
        names = [r["name"] for r in data["results"]]
        self.assertEqual(names, ["Red Saree", "Silk Roll", "Blue Kurti"])
        saree = data["results"][0]
        self.assertEqual((saree["rank"], saree["revenue"], saree["quantity"], saree["orders"], saree["unit"]),
                         (1, "3000.00", "3.000", 2, "PCS"))
        roll = data["results"][1]
        self.assertEqual((roll["revenue"], roll["quantity"], roll["orders"], roll["unit"]),
                         ("1750.00", "3.500", 1, "GOJ"))
        self.assertEqual(data["results"][2]["revenue"], "1200.00")

    def test_pending_cancelled_and_out_of_range_orders_are_excluded(self):
        self.build_sales()
        results = {r["name"]: r for r in self.get("top-products/", **RANGE)["results"]}
        self.assertEqual(results["Blue Kurti"]["quantity"], "4.000")    # not 104
        self.assertEqual(results["Red Saree"]["quantity"], "3.000")     # not 53
        self.assertEqual(results["Silk Roll"]["quantity"], "3.500")     # not 13.5

    def test_quantity_ranking_requires_and_respects_unit(self):
        self.build_sales()
        pcs = self.get("top-products/", metric="quantity", unit="PCS", **RANGE)["results"]
        self.assertEqual([(r["name"], r["quantity"]) for r in pcs],
                         [("Blue Kurti", "4.000"), ("Red Saree", "3.000")])
        goj = self.get("top-products/", metric="quantity", unit="GOJ", **RANGE)["results"]
        self.assertEqual([(r["name"], r["quantity"]) for r in goj], [("Silk Roll", "3.500")])

    def test_unit_filter_also_works_with_revenue_metric(self):
        self.build_sales()
        names = [r["name"] for r in self.get("top-products/", unit="GOJ", **RANGE)["results"]]
        self.assertEqual(names, ["Silk Roll"])

    def test_limit(self):
        self.build_sales()
        results = self.get("top-products/", limit="2", **RANGE)["results"]
        self.assertEqual([r["rank"] for r in results], [1, 2])
        self.assertEqual([r["name"] for r in results], ["Red Saree", "Silk Roll"])

    def test_ties_are_broken_by_product_id(self):
        # Many products with identical revenue, ordered in different orders
        # in different orders: the ranking must still be stable (by id).
        products = [make_product(name=f"Tie {i:02d}", price="100.00", stock="100") for i in range(12)]
        for chunk in (products[6:], products[:6]):
            make_order(placed="2026-11-10", status="DELIVERED", total=None,
                       lines=[(p, 1) for p in reversed(chunk)])
        results = self.get("top-products/", limit="100", **RANGE)["results"]
        self.assertEqual([r["product_id"] for r in results], [p.pk for p in products])
        self.assertEqual([r["rank"] for r in results], list(range(1, 13)))

    def test_empty_range_returns_empty_list(self):
        data = self.get("top-products/", **RANGE)
        self.assertEqual(data["results"], [])

    def test_names_come_from_products_and_basis_is_stated(self):
        self.build_sales()
        data = self.get("top-products/", **RANGE)
        self.assertIn("item subtotals", data["revenue_basis"])
        self.assertEqual(set(data["results"][0]), {"rank", "product_id", "name", "slug", "unit", "quantity", "revenue", "orders"})


class CategorySalesTests(ProductAnalyticsBase):

    def test_revenue_by_category_sorted_descending(self):
        self.build_sales()
        results = self.get("category-sales/", **RANGE)["results"]
        self.assertEqual([r["revenue"] for r in results], ["3000.00", "1750.00", "1200.00"])
        self.assertEqual(results[0]["items_sold"], 2)      # two order lines for the saree
        self.assertEqual(results[0]["orders"], 2)
        self.assertEqual(results[1]["orders"], 1)

    def test_several_products_in_one_category_are_summed(self):
        category = make_product().category
        a = make_product(price="100.00", stock="50"); b = make_product(price="250.00", stock="50")
        Product.objects.filter(pk__in=[a.pk, b.pk]).update(category=category)
        make_order(placed="2026-11-10", status="DELIVERED", total=None, lines=[(a, 2), (b, 1)])
        results = self.get("category-sales/", **RANGE)["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual((results[0]["revenue"], results[0]["items_sold"], results[0]["orders"]),
                         ("450.00", 2, 1))

    def test_category_revenue_adds_up_to_product_revenue(self):
        self.build_sales()
        categories = sum(Decimal(r["revenue"]) for r in self.get("category-sales/", **RANGE)["results"])
        products = sum(Decimal(r["revenue"]) for r in self.get("top-products/", limit="100", **RANGE)["results"])
        self.assertEqual(categories, products)

    def test_empty(self):
        self.assertEqual(self.get("category-sales/", **RANGE)["results"], [])


class InventoryAnalyticsTests(ProductAnalyticsBase):

    def setUp(self):
        super().setUp()
        self.a = make_product(name="A zero", stock="0", price="100.00")
        self.b = make_product(name="B two", stock="2", price="100.00")
        self.c = make_product(name="C five", stock="5", price="100.00")            # == threshold -> low
        self.d = make_product(name="D just above", stock="5.001", price="100.00", unit="GOJ")  # not low
        self.e = make_product(name="E inactive", stock="3", price="100.00", active=False)
        self.f = make_product(name="F cloth", stock="12.5", price="200.00", unit="GOJ")

    def test_counts_and_threshold_boundaries(self):
        data = self.get("inventory/")
        self.assertEqual(data["threshold"], "5")
        summary = data["summary"]
        self.assertEqual((summary["active"], summary["in_stock"], summary["out_of_stock"], summary["low_stock"]),
                         (5, 4, 1, 2))

    def test_lists_sorted_and_exclude_inactive(self):
        data = self.get("inventory/")
        self.assertEqual([p["name"] for p in data["low_stock"]], ["B two", "C five"])   # lowest first
        self.assertEqual([p["name"] for p in data["out_of_stock"]], ["A zero"])
        everything = {p["name"] for p in data["low_stock"] + data["out_of_stock"]}
        self.assertNotIn("E inactive", everything)

    def test_row_shape_and_formatting(self):
        row = self.get("inventory/")["low_stock"][0]
        self.assertEqual(set(row), {"product_id", "name", "slug", "category", "unit", "stock_quantity", "price"})
        self.assertEqual((row["stock_quantity"], row["price"], row["unit"]), ("2.000", "100.00", "PCS"))
        self.assertEqual(row["category"], self.b.category.name)

    def test_threshold_parameter(self):
        names = lambda **p: [x["name"] for x in self.get("inventory/", **p)["low_stock"]]
        self.assertEqual(names(threshold="0"), [])
        self.assertEqual(names(threshold="2"), ["B two"])
        self.assertEqual(names(threshold="5.001"), ["B two", "C five", "D just above"])
        self.assertEqual(self.get("inventory/", threshold="100")["summary"]["low_stock"], 4)  # every in-stock active product

    def test_limit_truncates_lists_but_not_counts(self):
        data = self.get("inventory/", limit="1")
        self.assertEqual(len(data["low_stock"]), 1)
        self.assertEqual(data["summary"]["low_stock"], 2)

    def test_stock_at_retail_price_and_units(self):
        summary = self.get("inventory/")["summary"]
        # B 2*100 + C 5*100 + D 5.001*100 + F 12.5*200 ; zero-stock and inactive products add nothing
        self.assertEqual(summary["stock_at_retail_price"], "3700.10")
        self.assertEqual(summary["in_stock_by_unit"], {
            "PCS": {"products": 2, "stock": "7.000"},
            "GOJ": {"products": 2, "stock": "17.501"},
        })

    def test_empty_inventory(self):
        Product.objects.all().delete()
        data = self.get("inventory/")
        self.assertEqual(data["summary"]["active"], 0)
        self.assertEqual(data["summary"]["stock_at_retail_price"], "0.00")
        self.assertEqual((data["low_stock"], data["out_of_stock"]), ([], []))