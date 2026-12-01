
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from users.models import User
from products.models import Category, Product, UnitOfMeasure
from cart.models import Cart, CartItem
from cart.services import (
    get_or_create_cart,
    add_item,
    update_item_quantity,
    remove_item,
    clear_cart,
)


class CartServiceTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username="cartcustomer",
            email="cart@example.com",
            password="testpassword123",
            phone_number="01711111111",
        )

        self.category = Category.objects.create(
            name="Cart Category",
            slug="cart-category",
        )

        self.product = Product.objects.create(
            name="Cart Dress",
            slug="cart-dress",
            category=self.category,
            price="1500.00",
            unit_of_measure=UnitOfMeasure.PIECE,
            stock_quantity="20.000",
        )

    def test_get_or_create_cart(self):
        cart = get_or_create_cart(self.user)

        self.assertEqual(cart.user, self.user)
        self.assertEqual(Cart.objects.count(), 1)

        same_cart = get_or_create_cart(self.user)

        self.assertEqual(cart.pk, same_cart.pk)
        self.assertEqual(Cart.objects.count(), 1)

    def test_add_item(self):
        cart_item = add_item(
            user=self.user,
            product_id=self.product.ProductId,
            quantity=2,
        )

        self.assertEqual(cart_item.quantity, Decimal("2"))
        self.assertEqual(CartItem.objects.count(), 1)

    def test_add_existing_product_increases_quantity(self):
        add_item(self.user, self.product.ProductId, 2)
        add_item(self.user, self.product.ProductId, 3)

        cart_item = CartItem.objects.get(
            cart__user=self.user,
            product=self.product,
        )

        self.assertEqual(cart_item.quantity, Decimal("5"))
        self.assertEqual(CartItem.objects.count(), 1)


    def test_add_item_rejects_zero_quantity(self):
        with self.assertRaises(ValidationError):
            add_item(self.user, self.product.ProductId, 0)

    def test_add_item_rejects_negative_quantity(self):
        with self.assertRaises(ValidationError):
            add_item(self.user, self.product.ProductId, -2)

    def test_add_item_rejects_fractional_piece_quantity(self):
        with self.assertRaises(ValidationError):
            add_item(self.user, self.product.ProductId, "1.5")

    def test_add_item_rejects_more_than_three_decimal_places(self):
        goj_product = Product.objects.create(
            name="Cart GoJ Dress",
            slug="cart-goj-dress",
            category=self.category,
            price="2000.00",
            unit_of_measure=UnitOfMeasure.GOJ,
            stock_quantity="20.000",
        )

        with self.assertRaises(ValidationError):
            add_item(self.user, goj_product.ProductId, "1.1234")

    def test_add_item_rejects_inactive_product(self):
        self.product.is_active = False
        self.product.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            add_item(self.user, self.product.ProductId, 1)


    def test_update_item_quantity(self):
        cart_item = add_item(
            self.user,
            self.product.ProductId,
            2,
        )

        updated_item = update_item_quantity(
            self.user,
            cart_item.CartItemId,
            5,
        )

        self.assertEqual(
            updated_item.quantity,
            Decimal("5"),
        )

    def test_update_item_rejects_invalid_quantity(self):
        cart_item = add_item(
            self.user,
            self.product.ProductId,
            2,
        )

        with self.assertRaises(ValidationError):
            update_item_quantity(
                self.user,
                cart_item.CartItemId,
                "1.5",
            )

    def test_remove_item(self):
        cart_item = add_item(
            self.user,
            self.product.ProductId,
            2,
        )

        remove_item(
            self.user,
            cart_item.CartItemId,
        )

        self.assertEqual(CartItem.objects.count(), 0)

    def test_remove_item_rejects_another_users_item(self):
        cart_item = add_item(
            self.user,
            self.product.ProductId,
            2,
        )

        another_user = User.objects.create_user(
            username="anothercustomer",
            email="another@example.com",
            password="testpassword123",
            phone_number="01722222222",
        )

        with self.assertRaises(ValidationError):
            remove_item(
                another_user,
                cart_item.CartItemId,
            )

        self.assertEqual(CartItem.objects.count(), 1)

    def test_clear_cart(self):
        add_item(self.user, self.product.ProductId, 2)

        another_product = Product.objects.create(
            name="Another Dress",
            slug="another-dress",
            category=self.category,
            price="1800.00",
            unit_of_measure=UnitOfMeasure.PIECE,
            stock_quantity="10.000",
        )

        add_item(self.user, another_product.ProductId, 1)

        clear_cart(self.user)

        self.assertEqual(CartItem.objects.count(), 0)
        self.assertEqual(Cart.objects.count(), 1)

    def test_cart_maximum_distinct_products(self):
        # Add 30 distinct products.
        for index in range(30):
            product = Product.objects.create(
                name=f"Limit Dress {index}",
                slug=f"limit-dress-{index}",
                category=self.category,
                price="1500.00",
                unit_of_measure=UnitOfMeasure.PIECE,
                stock_quantity="20.000",
            )

            add_item(
                self.user,
                product.ProductId,
                1,
            )

        self.assertEqual(CartItem.objects.count(), 30)

        # Increasing an existing product's quantity is allowed.
        first_item = CartItem.objects.first()

        add_item(
            self.user,
            first_item.product.ProductId,
            2,
        )

        self.assertEqual(CartItem.objects.count(), 30)

        # A 31st distinct product must be rejected.
        extra_product = Product.objects.create(
            name="Extra Dress",
            slug="extra-dress",
            category=self.category,
            price="2000.00",
            unit_of_measure=UnitOfMeasure.PIECE,
            stock_quantity="10.000",
        )

        with self.assertRaises(ValidationError):
            add_item(
                self.user,
                extra_product.ProductId,
                1,
            )

        self.assertEqual(CartItem.objects.count(), 30)













