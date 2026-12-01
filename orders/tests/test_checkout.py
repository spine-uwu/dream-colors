from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from cart.models import Cart, CartItem
from orders.models import (
    Order, OrderItem, OrderStatus, OrderStatusHistory,
    PaymentHistory, PaymentStatus,
)
from orders.services import checkout_order
from products.models import StockMovement, UnitOfMeasure

from .helpers import (
    add_to_cart, make_address, make_product, make_user, place_order,
)


class CheckoutServiceTests(TestCase):

    def setUp(self):
        self.user = make_user()
        self.address = make_address(self.user)

    def test_creates_pending_unpaid_cod_order(self):
        product = make_product(price="1500.00")
        add_to_cart(self.user, product, 2)

        order = checkout_order(self.user, self.address.pk, customer_note="Hi")

        self.assertEqual(order.status, OrderStatus.PENDING)
        self.assertEqual(order.payment_status, PaymentStatus.UNPAID)
        self.assertEqual(order.payment_method, "COD")
        self.assertEqual(order.subtotal, Decimal("3000.00"))
        self.assertEqual(order.total_amount, Decimal("3000.00"))
        self.assertEqual(order.customer_note, "Hi")
        self.assertTrue(order.order_number.startswith("DC-"))

    def test_item_and_shipping_snapshots(self):
        product = make_product(price="999.50", name="Snapshot Dress")
        add_to_cart(self.user, product, 1)
        order = checkout_order(self.user, self.address.pk)

        item = order.items.get()
        self.assertEqual(item.product_name, "Snapshot Dress")
        self.assertEqual(item.unit_price, Decimal("999.50"))
        self.assertEqual(order.shipping_phone, "01712345678")
        self.assertEqual(order.shipping_city, "Dhaka")
        self.assertEqual(order.shipping_address_details, "House 1, Road 2")

        # Later edits must not rewrite history.
        product.name, product.price = "Renamed", Decimal("1.00")
        product.save()
        self.address.city = "Chattogram"
        self.address.phone_number = "01999999999"
        self.address.save()
        item.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(item.product_name, "Snapshot Dress")
        self.assertEqual(item.unit_price, Decimal("999.50"))
        self.assertEqual(order.shipping_city, "Dhaka")
        self.assertEqual(order.shipping_phone, "01712345678")

    def test_initial_status_and_payment_history_written(self):
        add_to_cart(self.user, make_product(), 1)
        order = checkout_order(self.user, self.address.pk)

        status = OrderStatusHistory.objects.get(order=order)
        self.assertIsNone(status.previous_status)
        self.assertEqual(status.new_status, OrderStatus.PENDING)
        self.assertEqual(status.changed_by, self.user)

        pay = PaymentHistory.objects.get(order=order)
        self.assertIsNone(pay.previous_status)
        self.assertEqual(pay.new_status, PaymentStatus.UNPAID)

    def test_checkout_does_not_deduct_or_reserve_stock(self):
        product = make_product(stock="5")
        add_to_cart(self.user, product, 3)
        checkout_order(self.user, self.address.pk)

        product.refresh_from_db()
        self.assertEqual(product.stock_quantity, Decimal("5.000"))
        self.assertFalse(StockMovement.objects.exists())

    def test_only_selected_cart_items_are_purchased_and_removed(self):
        a, b = make_product(), make_product()
        item_a = add_to_cart(self.user, a, 1)
        item_b = add_to_cart(self.user, b, 1)

        order = checkout_order(
            self.user, self.address.pk, cart_item_ids=[item_a.pk]
        )

        self.assertEqual(order.items.count(), 1)
        self.assertEqual(order.items.get().product, a)
        self.assertFalse(CartItem.objects.filter(pk=item_a.pk).exists())
        self.assertTrue(CartItem.objects.filter(pk=item_b.pk).exists())

    def test_without_ids_all_cart_items_are_purchased(self):
        add_to_cart(self.user, make_product(), 1)
        add_to_cart(self.user, make_product(), 1)
        order = checkout_order(self.user, self.address.pk)
        self.assertEqual(order.items.count(), 2)
        self.assertEqual(CartItem.objects.filter(cart__user=self.user).count(), 0)

    def test_goj_decimal_pricing_rounds_half_up(self):
        product = make_product(price="333.33", stock="10", unit=UnitOfMeasure.GOJ)
        add_to_cart(self.user, product, "1.505")
        order = checkout_order(self.user, self.address.pk)
        # 333.33 * 1.505 = 501.66165 -> 501.66
        self.assertEqual(order.items.get().subtotal, Decimal("501.66"))
        self.assertEqual(order.total_amount, Decimal("501.66"))

    def test_subtotal_is_sum_of_line_subtotals(self):
        add_to_cart(self.user, make_product(price="10.01"), 3)
        add_to_cart(self.user, make_product(price="0.10"), 7)
        order = checkout_order(self.user, self.address.pk)
        self.assertEqual(order.subtotal, Decimal("30.03") + Decimal("0.70"))

    # ----- rejections (each must leave no trace) -----

    def _assert_rejected(self, key=None, **kwargs):
        orders_before = Order.objects.count()
        with self.assertRaises(ValidationError) as ctx:
            checkout_order(self.user, kwargs.pop("address_id", self.address.pk), **kwargs)
        if key:
            self.assertIn(key, ctx.exception.message_dict)
        self.assertEqual(Order.objects.count(), orders_before)
        return ctx.exception

    def test_empty_cart_is_rejected(self):
        self._assert_rejected()

    def test_cart_never_created_is_rejected(self):
        Cart.objects.filter(user=self.user).delete()
        self._assert_rejected()

    def test_other_users_address_is_rejected(self):
        add_to_cart(self.user, make_product(), 1)
        other = make_address(make_user())
        self._assert_rejected("address_id", address_id=other.pk)
        self.assertEqual(CartItem.objects.filter(cart__user=self.user).count(), 1)

    def test_nonexistent_address_is_rejected(self):
        add_to_cart(self.user, make_product(), 1)
        self._assert_rejected("address_id", address_id=999999)

    def test_address_without_phone_is_rejected(self):
        add_to_cart(self.user, make_product(), 1)
        legacy = make_address(self.user, phone="")
        self._assert_rejected("address_id", address_id=legacy.pk)

    def test_other_users_cart_item_is_rejected(self):
        add_to_cart(self.user, make_product(), 1)
        other_item = add_to_cart(make_user(), make_product(), 1)
        self._assert_rejected("cart_item_ids", cart_item_ids=[other_item.pk])
        self.assertTrue(CartItem.objects.filter(pk=other_item.pk).exists())

    def test_mix_of_valid_and_foreign_item_is_rejected_entirely(self):
        mine = add_to_cart(self.user, make_product(), 1)
        other_item = add_to_cart(make_user(), make_product(), 1)
        self._assert_rejected(
            "cart_item_ids", cart_item_ids=[mine.pk, other_item.pk]
        )
        self.assertTrue(CartItem.objects.filter(pk=mine.pk).exists())

    def test_inactive_product_is_rejected(self):
        add_to_cart(self.user, make_product(active=False), 1)
        self._assert_rejected("cart_item_ids")

    def test_insufficient_stock_is_rejected_and_cart_kept(self):
        add_to_cart(self.user, make_product(stock="1"), 2)
        self._assert_rejected("cart_item_ids")
        self.assertEqual(CartItem.objects.filter(cart__user=self.user).count(), 1)

    def test_exact_stock_is_allowed(self):
        add_to_cart(self.user, make_product(stock="2"), 2)
        self.assertEqual(checkout_order(self.user, self.address.pk).items.count(), 1)

    def test_one_bad_line_rolls_back_whole_checkout(self):
        add_to_cart(self.user, make_product(stock="5"), 1)
        add_to_cart(self.user, make_product(stock="0"), 1)
        self._assert_rejected("cart_item_ids")
        self.assertFalse(OrderItem.objects.exists())
        self.assertEqual(CartItem.objects.filter(cart__user=self.user).count(), 2)

    def test_order_numbers_are_unique(self):
        numbers = {place_order().order_number for _ in range(5)}
        self.assertEqual(len(numbers), 5)
