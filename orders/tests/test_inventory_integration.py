from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from orders.models import (
    Order,
    OrderItem,
    OrderStatus,
    OrderStatusHistory,
)
from orders.services import transition_order_status

from products.models import (
    Category,
    Product,
    StockMovement,
    UnitOfMeasure,
)


User = get_user_model()


class OrderInventoryIntegrationTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username="testcustomer",
            email="customer@example.com",
            password="testpassword123",
            phone_number="01700000000",
        )

        self.category = Category.objects.create(
            name="Test Category",
            slug="test-category",
        )

        self.order = Order.objects.create(
            order_number="DC-TEST-001",
            user=self.user,
            shipping_name="Test Customer",
            shipping_phone="01700000000",
            shipping_address_details="Test Address",
            shipping_city="Dhaka",
        )

        self.product_a = self.create_product(
            name="Test Dress A",
            slug="test-dress-a",
            stock="10",
        )

        self.product_b = self.create_product(
            name="Test Dress B",
            slug="test-dress-b",
            stock="5",
        )

    def create_product(self, *, name, slug, stock):
        return Product.objects.create(
            name=name,
            slug=slug,
            category=self.category,
            price=Decimal("1500.00"),
            unit_of_measure=UnitOfMeasure.PIECE,
            stock_quantity=Decimal(stock),
        )

    def add_order_item(self, product, quantity):
        quantity = Decimal(str(quantity))
        unit_price = product.price

        return OrderItem.objects.create(
            order=self.order,
            product=product,
            product_name=product.name,
            unit_price=unit_price,
            quantity=quantity,
            unit=product.unit_of_measure,
            subtotal=quantity * unit_price,
        )

    def test_confirmation_deducts_all_product_stock(self):
        self.add_order_item(self.product_a, 2)
        self.add_order_item(self.product_b, 3)

        transition_order_status(
            order_id=self.order.pk,
            new_status=OrderStatus.CONFIRMED,
            changed_by=self.user,
        )

        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(
            self.order.status,
            OrderStatus.CONFIRMED,
        )

        self.assertEqual(
            self.product_a.stock_quantity,
            Decimal("8.000"),
        )

        self.assertEqual(
            self.product_b.stock_quantity,
            Decimal("2.000"),
        )

    def test_confirmation_creates_stock_movement_records(self):
        self.add_order_item(self.product_a, 2)
        self.add_order_item(self.product_b, 3)

        transition_order_status(
            order_id=self.order.pk,
            new_status=OrderStatus.CONFIRMED,
            changed_by=self.user,
        )

        movements = StockMovement.objects.filter(
            source=StockMovement.Source.WEBSITE,
            movement_type=StockMovement.MovementType.SALE,
        )

        self.assertEqual(movements.count(), 2)

        self.assertEqual(
            movements.filter(
                source_reference__contains=(
                    f"website-order-{self.order.pk}-"
                )
            ).count(),
            2,
        )

    def test_insufficient_stock_rolls_back_everything(self):
        self.add_order_item(self.product_a, 2)
        self.add_order_item(self.product_b, 10)

        # Ensure product A is processed before product B.
        OrderItem.objects.filter(
            product=self.product_a
        ).update(created_at="2026-01-01T00:00:00Z")

        OrderItem.objects.filter(
            product=self.product_b
        ).update(created_at="2026-01-02T00:00:00Z")

        with self.assertRaises(ValidationError):
            transition_order_status(
                order_id=self.order.pk,
                new_status=OrderStatus.CONFIRMED,
                changed_by=self.user,
            )

        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.order.refresh_from_db()

        # Neither product should lose stock.
        self.assertEqual(
            self.product_a.stock_quantity,
            Decimal("10.000"),
        )

        self.assertEqual(
            self.product_b.stock_quantity,
            Decimal("5.000"),
        )

        # No partial ledger entries should remain.
        self.assertEqual(
            StockMovement.objects.count(),
            0,
        )

        # The order must remain pending.
        self.assertEqual(
            self.order.status,
            OrderStatus.PENDING,
        )

        self.assertEqual(
            OrderStatusHistory.objects.filter(
                order=self.order
            ).count(),
            0,
        )

    def test_already_confirmed_order_cannot_deduct_stock_again(self):
        self.add_order_item(self.product_a, 2)

        transition_order_status(
            order_id=self.order.pk,
            new_status=OrderStatus.CONFIRMED,
            changed_by=self.user,
        )

        with self.assertRaises(ValidationError):
            transition_order_status(
                order_id=self.order.pk,
                new_status=OrderStatus.CONFIRMED,
                changed_by=self.user,
            )

        self.product_a.refresh_from_db()

        self.assertEqual(
            self.product_a.stock_quantity,
            Decimal("8.000"),
        )

        self.assertEqual(
            StockMovement.objects.count(),
            1,
        )
