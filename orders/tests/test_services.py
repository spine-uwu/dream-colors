from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from decimal import Decimal
from orders.models import Order, OrderStatus, OrderStatusHistory
from orders.services import transition_order_status


User = get_user_model()


class OrderStatusTransitionTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username="testcustomer",
            email="customer@example.com",
            password="testpassword123",
            phone_number="01700000000",
        )

        self.order = Order.objects.create(
            order_number="DC-TEST-001",
            user=self.user,
            shipping_name="Test Customer",
            shipping_phone="01700000000",
            shipping_address_details="Test Address",
            shipping_city="Dhaka",
        )

    def test_valid_transition(self):
        self.create_order_item()
        transition_order_status(
            order_id=self.order.pk,
            new_status=OrderStatus.CONFIRMED,
            changed_by=self.user,
        )

        self.order.refresh_from_db()

        self.assertEqual(
            self.order.status,
            OrderStatus.CONFIRMED,
        )

    def test_status_history_is_created(self):
        self.create_order_item()
        transition_order_status(
            order_id=self.order.pk,
            new_status=OrderStatus.CONFIRMED,
            changed_by=self.user,
        )

        history = OrderStatusHistory.objects.get(
            order=self.order
        )

        self.assertEqual(
            history.previous_status,
            OrderStatus.PENDING,
        )
        self.assertEqual(
            history.new_status,
            OrderStatus.CONFIRMED,
        )

    def test_invalid_transition_is_rejected(self):
        with self.assertRaises(ValidationError):
            transition_order_status(
                order_id=self.order.pk,
                new_status=OrderStatus.DELIVERED,
                changed_by=self.user,
            )

    def test_cancellation_requires_reason(self):
        with self.assertRaises(ValidationError):
            transition_order_status(
                order_id=self.order.pk,
                new_status=OrderStatus.CANCELLED,
                changed_by=self.user,
            )

    def test_cancellation_with_reason_succeeds(self):
        transition_order_status(
            order_id=self.order.pk,
            new_status=OrderStatus.CANCELLED,
            changed_by=self.user,
            note="Customer requested cancellation.",
        )

        self.order.refresh_from_db()

        self.assertEqual(
            self.order.status,
            OrderStatus.CANCELLED,
        )
        self.assertIsNotNone(self.order.cancelled_at)



    def test_cancellation_records_reason(self):
        reason = "Customer requested cancellation."

        transition_order_status(
            order_id=self.order.pk,
            new_status=OrderStatus.CANCELLED,
            changed_by=self.user,
            note=reason,
        )

        history = OrderStatusHistory.objects.get(
            order=self.order
        )

        self.assertEqual(history.note, reason)
        self.assertEqual(history.new_status, OrderStatus.CANCELLED)


    def create_order_item(self):
        from products.models import Category, Product, UnitOfMeasure
        from orders.models import OrderItem

        category = Category.objects.create(
            name="Test Category",
            slug="test-category",
        )

        product = Product.objects.create(
            name="Test Dress",
            slug="test-dress",
            category=category,
            price="1500.00",
            unit_of_measure=UnitOfMeasure.PIECE,
            stock_quantity="10.000",
        )

        return OrderItem.objects.create(
            order=self.order,
            product=product,
            product_name=product.name,
            unit_price=product.price,
            quantity="2.000",
            unit=product.unit_of_measure,
            subtotal="3000.00",
        )