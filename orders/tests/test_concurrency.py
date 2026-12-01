"""Race-condition tests. Real threads, real PostgreSQL row locks."""
import threading
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TransactionTestCase

from cart.models import CartItem
from orders.models import Order, OrderItem, OrderStatus, PaymentHistory, PaymentStatus
from orders.services import (
    checkout_order, transition_order_status, transition_payment_status,
)
from products.models import StockMovement

from .helpers import (
    add_to_cart, make_address, make_admin, make_product, make_user, place_order,
)


def run_parallel(*funcs):
    """Run callables simultaneously; return [('ok', value) | ('err', exc), ...]."""
    barrier = threading.Barrier(len(funcs))
    results = [None] * len(funcs)

    def worker(index, func):
        try:
            barrier.wait(timeout=15)
            results[index] = ("ok", func())
        except Exception as exc:  # noqa: BLE001 - we assert on the type
            results[index] = ("err", exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i, f)) for i, f in enumerate(funcs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive(), "thread hung (possible deadlock)"
    return results


def oks(results):
    return [r for r in results if r[0] == "ok"]


def errs(results):
    return [r[1] for r in results if r[0] == "err"]


class ConcurrentConfirmationTests(TransactionTestCase):

    def setUp(self):
        self.admin = make_admin()

    def test_two_orders_competing_for_last_unit_only_one_wins(self):
        product = make_product(stock="1")
        order_a = place_order(lines=[(product, 1)])
        order_b = place_order(lines=[(product, 1)])

        results = run_parallel(
            lambda: transition_order_status(order_a.pk, OrderStatus.CONFIRMED, self.admin),
            lambda: transition_order_status(order_b.pk, OrderStatus.CONFIRMED, self.admin),
        )

        self.assertEqual(len(oks(results)), 1)
        self.assertEqual(len(errs(results)), 1)
        self.assertIsInstance(errs(results)[0], ValidationError)
        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, Decimal("0.000"))
        self.assertEqual(StockMovement.objects.filter(movement_type="SALE").count(), 1)
        statuses = sorted(Order.objects.values_list("status", flat=True))
        self.assertEqual(statuses, [OrderStatus.CONFIRMED, OrderStatus.PENDING])

    def test_same_order_confirmed_twice_deducts_once(self):
        product = make_product(stock="10")
        order = place_order(lines=[(product, 4)])

        results = run_parallel(
            lambda: transition_order_status(order.pk, OrderStatus.CONFIRMED, self.admin),
            lambda: transition_order_status(order.pk, OrderStatus.CONFIRMED, self.admin),
            lambda: transition_order_status(order.pk, OrderStatus.CONFIRMED, self.admin),
        )

        self.assertEqual(len(oks(results)), 1)
        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, Decimal("6.000"))
        self.assertEqual(StockMovement.objects.filter(movement_type="SALE").count(), 1)
        self.assertEqual(order.status_history.filter(new_status="CONFIRMED").count(), 1)

    def test_same_non_inventory_transition_is_applied_once(self):
        """The order-row lock (not the inventory ledger) protects these."""
        order = place_order()
        transition_order_status(order.pk, OrderStatus.CONFIRMED, self.admin)

        results = run_parallel(
            *[lambda: transition_order_status(order.pk, OrderStatus.PROCESSING, self.admin)
              for _ in range(4)]
        )

        self.assertEqual(len(oks(results)), 1)
        for error in errs(results):
            self.assertIsInstance(error, ValidationError)
        self.assertEqual(order.status_history.filter(new_status="PROCESSING").count(), 1)

    def test_opposite_item_orders_do_not_deadlock(self):
        p1, p2 = make_product(stock="100"), make_product(stock="100")
        for _ in range(5):
            user_a, user_b = make_user(), make_user()
            order_a = place_order(user_a, [(p1, 1), (p2, 1)])
            order_b = place_order(user_b, [(p2, 1), (p1, 1)])
            results = run_parallel(
                lambda a=order_a: transition_order_status(a.pk, OrderStatus.CONFIRMED, self.admin),
                lambda b=order_b: transition_order_status(b.pk, OrderStatus.CONFIRMED, self.admin),
            )
            self.assertEqual(errs(results), [])
        p1.refresh_from_db(); p2.refresh_from_db()
        self.assertEqual(p1.stock_quantity, Decimal("90.000"))
        self.assertEqual(p2.stock_quantity, Decimal("90.000"))

    def test_confirm_racing_cancel_keeps_stock_consistent(self):
        for _ in range(5):
            product = make_product(stock="10")
            order = place_order(lines=[(product, 3)])
            run_parallel(
                lambda: transition_order_status(order.pk, OrderStatus.CONFIRMED, self.admin),
                lambda: transition_order_status(order.pk, OrderStatus.CANCELLED, self.admin, "race"),
            )
            order.refresh_from_db()
            product.refresh_from_db()
            sales = StockMovement.objects.filter(product=product, movement_type="SALE").count()
            restocks = StockMovement.objects.filter(product=product, movement_type="RESTOCK").count()
            self.assertEqual(sales, restocks if order.status == OrderStatus.CANCELLED else sales)
            if order.status == OrderStatus.CANCELLED:
                self.assertEqual(product.stock_quantity, Decimal("10.000"))
                self.assertEqual(sales, restocks)
            else:
                self.assertEqual(order.status, OrderStatus.CONFIRMED)
                self.assertEqual(product.stock_quantity, Decimal("7.000"))
                self.assertEqual(restocks, 0)


class ConcurrentCheckoutAndPaymentTests(TransactionTestCase):

    def test_double_submit_checkout_creates_exactly_one_order(self):
        user = make_user()
        address = make_address(user)
        add_to_cart(user, make_product(stock="10"), 2)

        results = run_parallel(
            lambda: checkout_order(user, address.pk),
            lambda: checkout_order(user, address.pk),
        )

        self.assertEqual(len(oks(results)), 1)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(OrderItem.objects.count(), 1)
        self.assertEqual(CartItem.objects.count(), 0)

    def test_concurrent_payment_marking_records_once(self):
        admin = make_admin()
        order = place_order()
        for s in ("CONFIRMED", "PROCESSING", "SHIPPED", "DELIVERED"):
            transition_order_status(order.pk, s, changed_by=admin)

        results = run_parallel(
            lambda: transition_payment_status(order.pk, PaymentStatus.PAID, admin),
            lambda: transition_payment_status(order.pk, PaymentStatus.PAID, admin),
        )

        self.assertEqual(len(oks(results)), 1)
        self.assertEqual(
            PaymentHistory.objects.filter(order=order, new_status=PaymentStatus.PAID).count(), 1
        )
