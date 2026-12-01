from decimal import Decimal
from unittest import mock

from django.core.exceptions import ValidationError
from django.test import TestCase

from orders.models import OrderStatus, OrderStatusHistory
from orders.services import transition_order_status
from products.models import StockMovement, UnitOfMeasure

from .helpers import make_admin, make_product, place_order, make_user


def move(order, status, admin, note=""):
    return transition_order_status(order.pk, status, changed_by=admin, note=note)


class CancelRestockTests(TestCase):

    def setUp(self):
        self.admin = make_admin()
        self.product = make_product(stock="10")
        self.order = place_order(lines=[(self.product, 3)])

    def stock(self):
        self.product.refresh_from_db()
        return self.product.stock_quantity

    def restocks(self):
        return StockMovement.objects.filter(
            movement_type=StockMovement.MovementType.RESTOCK
        )

    def test_cancel_pending_changes_no_stock(self):
        move(self.order, OrderStatus.CANCELLED, self.admin, "changed mind")
        self.assertEqual(self.stock(), Decimal("10.000"))
        self.assertFalse(StockMovement.objects.exists())

    def test_confirm_deducts_then_cancel_restores(self):
        move(self.order, OrderStatus.CONFIRMED, self.admin)
        self.assertEqual(self.stock(), Decimal("7.000"))

        move(self.order, OrderStatus.CANCELLED, self.admin, "customer asked")
        self.assertEqual(self.stock(), Decimal("10.000"))

        movement = self.restocks().get()
        self.assertEqual(movement.quantity, Decimal("3.000"))
        self.assertEqual(movement.source, StockMovement.Source.WEBSITE)
        self.assertEqual(movement.created_by, self.admin)
        self.assertIn(self.order.order_number, movement.reason)

    def test_cancel_from_processing_restores(self):
        move(self.order, OrderStatus.CONFIRMED, self.admin)
        move(self.order, OrderStatus.PROCESSING, self.admin)
        move(self.order, OrderStatus.CANCELLED, self.admin, "out of courier")
        self.assertEqual(self.stock(), Decimal("10.000"))

    def test_cancel_from_shipped_does_not_restock(self):
        move(self.order, OrderStatus.CONFIRMED, self.admin)
        move(self.order, OrderStatus.PROCESSING, self.admin)
        move(self.order, OrderStatus.SHIPPED, self.admin)
        move(self.order, OrderStatus.CANCELLED, self.admin, "lost in transit")
        # Goods left the warehouse: only a manual RETURN after inspection
        # may bring stock back.
        self.assertEqual(self.stock(), Decimal("7.000"))
        self.assertFalse(self.restocks().exists())

    def test_cancel_requires_reason_and_changes_nothing_without_it(self):
        move(self.order, OrderStatus.CONFIRMED, self.admin)
        for bad in ("", "   "):
            with self.assertRaises(ValidationError):
                move(self.order, OrderStatus.CANCELLED, self.admin, bad)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.CONFIRMED)
        self.assertEqual(self.stock(), Decimal("7.000"))

    def test_cancelled_order_is_terminal_and_cannot_restock_twice(self):
        move(self.order, OrderStatus.CONFIRMED, self.admin)
        move(self.order, OrderStatus.CANCELLED, self.admin, "x")
        with self.assertRaises(ValidationError):
            move(self.order, OrderStatus.CANCELLED, self.admin, "again")
        with self.assertRaises(ValidationError):
            move(self.order, OrderStatus.CONFIRMED, self.admin)
        self.assertEqual(self.stock(), Decimal("10.000"))
        self.assertEqual(self.restocks().count(), 1)

    def test_multi_item_order_restocks_every_item(self):
        goj = make_product(stock="20", unit=UnitOfMeasure.GOJ)
        order = place_order(lines=[(self.product, 2), (goj, "4.250")])
        move(order, OrderStatus.CONFIRMED, self.admin)
        goj.refresh_from_db()
        self.assertEqual(goj.stock_quantity, Decimal("15.750"))

        move(order, OrderStatus.CANCELLED, self.admin, "x")
        goj.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(goj.stock_quantity, Decimal("20.000"))
        self.assertEqual(self.product.stock_quantity, Decimal("10.000"))
        self.assertEqual(self.restocks().count(), 2)

    def test_order_confirmed_without_deduction_never_inflates_stock(self):
        """Order #2 scenario: status was forced to CONFIRMED with no SALE."""
        from orders.models import Order
        Order.objects.filter(pk=self.order.pk).update(status=OrderStatus.CONFIRMED)

        move(self.order, OrderStatus.CANCELLED, self.admin, "cleanup")

        self.assertEqual(self.stock(), Decimal("10.000"))
        self.assertFalse(self.restocks().exists())

    def test_failed_restock_rolls_back_cancellation(self):
        move(self.order, OrderStatus.CONFIRMED, self.admin)
        with mock.patch(
            "orders.services.InventoryService.record_movement",
            side_effect=ValidationError("boom"),
        ):
            with self.assertRaises(ValidationError):
                move(self.order, OrderStatus.CANCELLED, self.admin, "x")

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.CONFIRMED)
        self.assertIsNone(self.order.cancelled_at)
        self.assertFalse(
            OrderStatusHistory.objects.filter(
                order=self.order, new_status=OrderStatus.CANCELLED
            ).exists()
        )

    def test_cancel_records_history_and_timestamp(self):
        move(self.order, OrderStatus.CONFIRMED, self.admin)
        move(self.order, OrderStatus.CANCELLED, self.admin, "  reason  ")
        self.order.refresh_from_db()
        self.assertIsNotNone(self.order.cancelled_at)
        history = OrderStatusHistory.objects.filter(order=self.order).last()
        self.assertEqual(history.new_status, OrderStatus.CANCELLED)
        self.assertEqual(history.note, "reason")
        self.assertEqual(history.changed_by, self.admin)


class ConfirmationTests(TestCase):

    def setUp(self):
        self.admin = make_admin()

    def test_confirm_with_insufficient_stock_rejected_atomically(self):
        a, b = make_product(stock="5"), make_product(stock="5")
        order = place_order(lines=[(a, 2), (b, 3)])
        # Someone else drains b between checkout and confirmation.
        b.stock_quantity = Decimal("1")
        b.save()

        with self.assertRaises(ValidationError):
            move(order, OrderStatus.CONFIRMED, self.admin)

        a.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(a.stock_quantity, Decimal("5.000"))  # rolled back
        self.assertEqual(order.status, OrderStatus.PENDING)
        self.assertFalse(StockMovement.objects.exists())

    def test_invalid_status_value_rejected(self):
        order = place_order()
        with self.assertRaises(ValidationError):
            move(order, "BOGUS", self.admin)

    def test_unknown_order_raises_does_not_exist(self):
        from orders.models import Order
        with self.assertRaises(Order.DoesNotExist):
            move(type("O", (), {"pk": 999999}), OrderStatus.CONFIRMED, self.admin)

    def test_cannot_skip_states(self):
        order = place_order()
        for target in (OrderStatus.PROCESSING, OrderStatus.SHIPPED, OrderStatus.DELIVERED):
            with self.assertRaises(ValidationError):
                move(order, target, self.admin)

    def test_full_lifecycle_sets_timestamps(self):
        order = place_order()
        for s in (OrderStatus.CONFIRMED, OrderStatus.PROCESSING,
                  OrderStatus.SHIPPED, OrderStatus.DELIVERED):
            move(order, s, self.admin)
        order.refresh_from_db()
        self.assertIsNotNone(order.shipped_at)
        self.assertIsNotNone(order.delivered_at)
        self.assertIsNone(order.cancelled_at)
        self.assertEqual(order.status_history.count(), 5)  # pending + 4

    def test_delivered_is_terminal(self):
        order = place_order()
        for s in (OrderStatus.CONFIRMED, OrderStatus.PROCESSING,
                  OrderStatus.SHIPPED, OrderStatus.DELIVERED):
            move(order, s, self.admin)
        with self.assertRaises(ValidationError):
            move(order, OrderStatus.CANCELLED, self.admin, "too late")
