
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from products.models import (
    Category,
    Product,
    StockMovement,
    UnitOfMeasure,
)
from products.services.inventory import InventoryService


class InventoryServiceTests(TestCase):

    def setUp(self):
        self.category = Category.objects.create(
            name="Test Category",
            slug="test-category",
        )

        self.product = Product.objects.create(
            name="Test Dress",
            slug="test-dress",
            category=self.category,
            price=Decimal("1500.00"),
            unit_of_measure=UnitOfMeasure.PIECE,
            stock_quantity=Decimal("10.000"),
        )

    def test_receipt_increases_stock(self):
        movement = InventoryService.record_movement(
            product_id=self.product.ProductId,
            movement_type=StockMovement.MovementType.RECEIPT,
            quantity=Decimal("5"),
            source=StockMovement.Source.SUPPLIER,
            reason="Initial stock receipt",
        )

        self.product.refresh_from_db()

        self.assertEqual(
            self.product.stock_quantity,
            Decimal("15.000"),
        )
        self.assertEqual(
            movement.quantity_change,
            Decimal("5.000"),
        )

    def test_sale_decreases_stock(self):
        movement = InventoryService.record_movement(
            product_id=self.product.ProductId,
            movement_type=StockMovement.MovementType.SALE,
            quantity=Decimal("3"),
            source=StockMovement.Source.WEBSITE,
            reason="Website order sale",
        )

        self.product.refresh_from_db()

        self.assertEqual(
            self.product.stock_quantity,
            Decimal("7.000"),
        )
        self.assertEqual(
            movement.quantity_change,
            Decimal("-3.000"),
        )

    def test_insufficient_stock_is_rejected(self):
        with self.assertRaises(ValidationError):
            InventoryService.record_movement(
                product_id=self.product.ProductId,
                movement_type=StockMovement.MovementType.SALE,
                quantity=Decimal("15"),
                source=StockMovement.Source.WEBSITE,
                reason="Test insufficient stock",
            )

        self.product.refresh_from_db()

        self.assertEqual(
            self.product.stock_quantity,
            Decimal("10.000"),
        )

        self.assertEqual(
            StockMovement.objects.count(),
            0,
        )

    def test_pcs_rejects_fractional_quantity(self):
        with self.assertRaises(ValidationError):
            InventoryService.record_movement(
                product_id=self.product.ProductId,
                movement_type=StockMovement.MovementType.RECEIPT,
                quantity=Decimal("2.5"),
                source=StockMovement.Source.SUPPLIER,
                reason="Invalid fractional PCS receipt",
            )

        self.product.refresh_from_db()

        self.assertEqual(
            self.product.stock_quantity,
            Decimal("10.000"),
        )

    def test_duplicate_source_reference_is_rejected(self):
        arguments = {
            "product_id": self.product.ProductId,
            "movement_type": StockMovement.MovementType.RECEIPT,
            "quantity": Decimal("5"),
            "source": StockMovement.Source.WEBSITE,
            "reason": "Order stock movement",
            "source_reference": "test-order-item-1-sale",
        }

        InventoryService.record_movement(**arguments)

        with self.assertRaises(ValidationError):
            InventoryService.record_movement(**arguments)

        self.product.refresh_from_db()

        self.assertEqual(
            self.product.stock_quantity,
            Decimal("15.000"),
        )

        self.assertEqual(
            StockMovement.objects.count(),
            1,
        )
