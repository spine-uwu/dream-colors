"""Shared factories for order/payment tests (not collected as tests)."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from cart.models import Cart, CartItem
from orders.services import checkout_order
from products.models import Category, Product, UnitOfMeasure
from users.models import UserAddress

User = get_user_model()

_counter = {"n": 0}


def _next():
    _counter["n"] += 1
    return _counter["n"]


def make_user(role=User.Role.CUSTOMER, **extra):
    n = _next()
    return User.objects.create_user(
        username=extra.pop("username", f"user{n}"),
        email=extra.pop("email", f"user{n}@example.com"),
        password="password12345",
        role=role,
        **extra,
    )


def make_admin():
    return make_user(role=User.Role.ADMIN)


def make_category():
    n = _next()
    return Category.objects.create(name=f"Cat {n}", slug=f"cat-{n}")


def make_product(price="1500.00", stock="10", unit=UnitOfMeasure.PIECE,
                 active=True, name=None):
    n = _next()
    return Product.objects.create(
        name=name or f"Dress {n}",
        slug=f"dress-{n}",
        category=make_category(),
        price=Decimal(price),
        unit_of_measure=unit,
        stock_quantity=Decimal(stock),
        is_active=active,
    )


def make_address(user, phone="01712345678", city="Dhaka"):
    return UserAddress.objects.create(
        user=user,
        address_details="House 1, Road 2",
        city=city,
        phone_number=phone,
    )


def add_to_cart(user, product, quantity):
    cart, _ = Cart.objects.get_or_create(user=user)
    return CartItem.objects.create(
        cart=cart, product=product, quantity=Decimal(str(quantity))
    )


def place_order(user=None, lines=None, payment_method="COD"):
    """Place a real order through checkout. lines = [(product, qty), ...]."""
    user = user or make_user()
    lines = lines or [(make_product(), 2)]
    address = make_address(user)
    for product, qty in lines:
        add_to_cart(user, product, qty)
    return checkout_order(
        user=user, address_id=address.pk, payment_method=payment_method
    )


def auth_client(user):
    token, _ = Token.objects.get_or_create(user=user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
    return client
