from decimal import Decimal

from django.test import TestCase

from orders.tests.helpers import auth_client, make_admin, make_product
from products.models import StockMovement


class StockApiTests(TestCase):

    def setUp(self):
        self.admin_user = make_admin()
        self.client = auth_client(self.admin_user)
        self.product = make_product(stock="10")
        self.url = f"/api/admin/products/{self.product.pk}/stock-movements/"
        self.history = f"/api/admin/products/{self.product.pk}/stock-history/"

    def post(self, **extra):
        body = {"movement_type": "RECEIPT", "source": "SUPPLIER",
                "quantity": "5", "reason": "delivery", **extra}
        return self.client.post(self.url, body, format="json")

    def stock(self):
        self.product.refresh_from_db()
        return self.product.stock_quantity

    def test_receipt_and_return_increase_stock(self):
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(self.stock(), Decimal("15.000"))
        self.post(movement_type="RETURN", source="MANUAL", quantity="2")
        self.assertEqual(self.stock(), Decimal("17.000"))

    def test_sale_and_damage_decrease_stock(self):
        self.post(movement_type="SALE", source="FACEBOOK", quantity="3")
        self.post(movement_type="DAMAGE", source="MANUAL", quantity="2")
        self.assertEqual(self.stock(), Decimal("5.000"))

    def test_adjustment_sets_absolute_level_and_records_change(self):
        response = self.post(movement_type="ADJUSTMENT", source="MANUAL", quantity="7")
        movement = response.json()["movement"]
        self.assertEqual(self.stock(), Decimal("7.000"))
        self.assertEqual(Decimal(movement["quantity_change"]), Decimal("-3.000"))
        self.assertEqual(Decimal(movement["previous_quantity"]), Decimal("10.000"))

    def test_selling_more_than_stock_is_400_and_changes_nothing(self):
        response = self.post(movement_type="SALE", source="FACEBOOK", quantity="11")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.stock(), Decimal("10.000"))
        self.assertFalse(StockMovement.objects.exists())

    def test_selling_exactly_all_stock_gives_zero(self):
        self.post(movement_type="SALE", source="FACEBOOK", quantity="10")
        self.assertEqual(self.stock(), Decimal("0.000"))

    def test_adjusting_to_zero_is_a_clean_400_use_a_sale_instead(self):
        response = self.post(movement_type="ADJUSTMENT", source="MANUAL", quantity="0")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.stock(), Decimal("10.000"))

    def test_invalid_quantities_are_400(self):
        for quantity in ("0", "-1", "abc", "1.5", "0.0001", "99999999999999"):
            response = self.post(quantity=quantity)
            self.assertEqual(response.status_code, 400, quantity)
        self.assertEqual(self.stock(), Decimal("10.000"))

    def test_goj_accepts_three_decimals_not_four(self):
        goj = make_product(stock="1", unit="GOJ")
        url = f"/api/admin/products/{goj.pk}/stock-movements/"
        ok = self.client.post(url, {"movement_type": "RECEIPT", "source": "SUPPLIER", "quantity": "2.125", "reason": "r"}, format="json")
        bad = self.client.post(url, {"movement_type": "RECEIPT", "source": "SUPPLIER", "quantity": "2.1255", "reason": "r"}, format="json")
        self.assertEqual((ok.status_code, bad.status_code), (201, 400))
        goj.refresh_from_db()
        self.assertEqual(goj.stock_quantity, Decimal("3.125"))

    def test_validation_of_type_source_and_reason(self):
        for extra in ({"movement_type": "NOPE"}, {"source": "NOPE"}, {"reason": ""},
                      {"reason": "   "}, {"reason": "x" * 256}, {"movement_type": "RESTOCK"}):
            self.assertEqual(self.post(**extra).status_code, 400, extra)
        missing = self.client.post(self.url, {"movement_type": "RECEIPT"}, format="json")
        self.assertEqual(missing.status_code, 400)

    def test_duplicate_source_reference_is_rejected_once_processed(self):
        first = self.post(source_reference="INV-1")
        second = self.post(source_reference="INV-1")
        self.assertEqual((first.status_code, second.status_code), (201, 400))
        self.assertEqual(self.stock(), Decimal("15.000"))
        # same reference under a different source is a different event
        self.assertEqual(self.post(source="MANUAL", source_reference="INV-1").status_code, 201)

    def test_unknown_product_is_404(self):
        response = self.client.post("/api/admin/products/999999/stock-movements/",
                                    {"movement_type": "RECEIPT", "source": "MANUAL", "quantity": "1", "reason": "r"}, format="json")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get("/api/admin/products/999999/stock-history/").status_code, 404)

    def test_movement_records_the_admin_user(self):
        self.post()
        self.assertEqual(StockMovement.objects.get().created_by, self.admin_user)

    def test_history_newest_first_paginated_with_user(self):
        for qty in ("1", "2", "3"):
            self.post(quantity=qty, reason=f"r{qty}")
        data = self.client.get(self.history, {"page_size": 2}).json()
        self.assertEqual(data["count"], 3)
        self.assertEqual(len(data["results"]), 2)
        self.assertEqual([r["reason"] for r in data["results"]], ["r3", "r2"])
        self.assertEqual(data["results"][0]["created_by_username"], self.admin_user.username)

    def test_history_is_scoped_to_the_product(self):
        self.post()
        other = make_product(stock="1")
        data = self.client.get(f"/api/admin/products/{other.pk}/stock-history/").json()
        self.assertEqual(data["count"], 0)