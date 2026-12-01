from decimal import Decimal

from django.test import TestCase

from orders.tests.helpers import auth_client, make_admin, make_product, make_user
from products.models import StockMovement
from users.models import User


class StockMovementApiPermissionTests(TestCase):

    def setUp(self):
        self.product = make_product(stock="5")
        self.url = f"/api/admin/products/{self.product.pk}/stock-movements/"
        self.body = {"movement_type": "RECEIPT", "source": "SUPPLIER",
                     "quantity": "5", "reason": "restock from supplier"}

    def test_customer_is_forbidden(self):
        response = auth_client(make_user()).post(self.url, self.body, format="json")
        self.assertEqual(response.status_code, 403)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, Decimal("5.000"))

    def test_admin_role_can_record_movement(self):
        response = auth_client(make_admin()).post(self.url, self.body, format="json")
        self.assertEqual(response.status_code, 201)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, Decimal("10.000"))

    def test_superuser_without_role_is_allowed_consistently(self):
        su = User.objects.create_superuser("root", "root@example.com", "password12345")
        response = auth_client(su).post(self.url, self.body, format="json")
        self.assertEqual(response.status_code, 201)

    def test_restock_type_cannot_be_created_manually(self):
        body = {**self.body, "movement_type": "RESTOCK"}
        response = auth_client(make_admin()).post(self.url, body, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(StockMovement.objects.exists())
