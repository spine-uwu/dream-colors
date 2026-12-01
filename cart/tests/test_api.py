from rest_framework.test import APITestCase
from rest_framework.authtoken.models import Token
from decimal import Decimal
from users.models import User
from products.models import Category, Product, UnitOfMeasure
from cart.models import Cart, CartItem


class CartAPITests(APITestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username="cartcustomer",
            email="cart@example.com",
            password="testpassword123",
            phone_number="01711111111",
        )

        self.token = Token.objects.create(user=self.user)

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Token {self.token.key}"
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

    def test_get_cart(self):
        response = self.client.get("/api/cart/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("CartId", response.data)
        self.assertEqual(response.data["items"], [])
        self.assertEqual(response.data["total_items"], 0)
        self.assertEqual(response.data["total_quantity"], Decimal("0"))
        self.assertEqual(response.data["total_amount"], Decimal("0"))

    def test_add_item_to_cart(self):
        response = self.client.post(
            "/api/cart/items/",
            {
                "product_id": self.product.ProductId,
                "quantity": "2",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response.data["message"],
            "Product added to cart successfully.",
        )

        self.assertTrue(
            CartItem.objects.filter(
                cart__user=self.user,
                product=self.product,
                quantity=Decimal("2"),
            ).exists()
        )

    def test_update_cart_item_quantity(self):
        cart = Cart.objects.create(user=self.user)

        cart_item = CartItem.objects.create(
            cart=cart,
            product=self.product,
            quantity=Decimal("2"),
        )

        response = self.client.patch(
            f"/api/cart/items/{cart_item.CartItemId}/",
            {"quantity": "5"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["quantity"], "5.000")

        cart_item.refresh_from_db()
        self.assertEqual(cart_item.quantity, Decimal("5"))


    def test_remove_cart_item(self):
        cart = Cart.objects.create(user=self.user)

        cart_item = CartItem.objects.create(
            cart=cart,
            product=self.product,
            quantity=Decimal("2"),
        )

        response = self.client.delete(
            f"/api/cart/items/{cart_item.CartItemId}/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["message"],
            "Cart item removed successfully.",
        )

        self.assertFalse(
            CartItem.objects.filter(
                CartItemId=cart_item.CartItemId
            ).exists()
        )

    def test_clear_cart(self):
        cart = Cart.objects.create(user=self.user)

        CartItem.objects.create(
            cart=cart,
            product=self.product,
            quantity=Decimal("2"),
        )

        response = self.client.delete("/api/cart/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["message"],
            "Cart cleared successfully.",
        )

        self.assertFalse(
            CartItem.objects.filter(cart=cart).exists()
        )

        # The Cart itself should still exist.
        self.assertTrue(
            Cart.objects.filter(user=self.user).exists()
        )

    def test_unauthenticated_user_cannot_access_cart(self):
        self.client.credentials()

        responses = [
            self.client.get("/api/cart/"),
            self.client.post(
                "/api/cart/items/",
                {
                    "product_id": self.product.ProductId,
                    "quantity": "2",
                },
                format="json",
            ),
            self.client.patch(
                "/api/cart/items/1/",
                {"quantity": "5"},
                format="json",
            ),
            self.client.delete("/api/cart/items/1/"),
            self.client.delete("/api/cart/"),
        ]

        for response in responses:
            self.assertEqual(response.status_code, 401)

    def test_add_item_rejects_invalid_quantities(self):
        invalid_quantities = [
            "0",
            "-2",
            "1.5",
            "1.1234",
        ]

        for quantity in invalid_quantities:
            with self.subTest(quantity=quantity):
                response = self.client.post(
                    "/api/cart/items/",
                    {
                        "product_id": self.product.ProductId,
                        "quantity": quantity,
                    },
                    format="json",
                )

                self.assertEqual(response.status_code, 400)

        self.assertFalse(
            CartItem.objects.filter(
                cart__user=self.user
            ).exists()
        )

    def test_add_inactive_product_to_cart(self):
        self.product.is_active = False
        self.product.save(update_fields=["is_active"])

        response = self.client.post(
            "/api/cart/items/",
            {
                "product_id": self.product.ProductId,
                "quantity": "2",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)

        self.assertFalse(
            CartItem.objects.filter(
                cart__user=self.user
            ).exists()
        )

    def test_user_cannot_modify_another_users_cart_item(self):
        another_user = User.objects.create_user(
            username="anothercustomer",
            email="another@example.com",
            password="testpassword123",
            phone_number="01722222222",
        )

        another_cart = Cart.objects.create(
            user=another_user
        )

        another_item = CartItem.objects.create(
            cart=another_cart,
            product=self.product,
            quantity=Decimal("2"),
        )

        # Attempt to update another customer's item.
        update_response = self.client.patch(
            f"/api/cart/items/{another_item.CartItemId}/",
            {"quantity": "5"},
            format="json",
        )

        self.assertEqual(update_response.status_code, 400)

        another_item.refresh_from_db()
        self.assertEqual(another_item.quantity, Decimal("2"))

        # Attempt to delete another customer's item.
        delete_response = self.client.delete(
            f"/api/cart/items/{another_item.CartItemId}/"
        )

        self.assertEqual(delete_response.status_code, 400)

        self.assertTrue(
            CartItem.objects.filter(
                CartItemId=another_item.CartItemId
            ).exists()
        )

