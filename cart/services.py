from django.db import transaction
from .models import Cart
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from products.models import Product, UnitOfMeasure
from .models import Cart, CartItem




@transaction.atomic
def get_or_create_cart(user):
    cart, created = Cart.objects.get_or_create(
        user=user
    )

    return cart

MAX_CART_ITEMS = 30

@transaction.atomic
def add_item(user, product_id, quantity):
    try:
        quantity = Decimal(str(quantity))
    except (TypeError, ValueError):
        raise ValidationError("Invalid quantity.")

    if not quantity.is_finite() or quantity <= 0:
        raise ValidationError("Quantity must be greater than zero.")

    if quantity.as_tuple().exponent < -3:
        raise ValidationError(
            "Quantity cannot have more than 3 decimal places."
        )

    cart = get_or_create_cart(user)

    try:
        product = Product.objects.get(
            ProductId=product_id,
            is_active=True,
            category__is_active=True,
        )
    except Product.DoesNotExist:
        raise ValidationError("Product is unavailable.")

    if (
        product.unit_of_measure == UnitOfMeasure.PIECE
        and quantity != quantity.to_integral_value()
    ):
        raise ValidationError(
            "Piece-based products require whole-number quantities."
        )

    cart_item = (
        CartItem.objects.select_for_update()
        .filter(cart=cart, product=product)
        .first()
    )

    if cart_item:
        new_quantity = cart_item.quantity + quantity

        if (
            product.unit_of_measure == UnitOfMeasure.PIECE
            and new_quantity != new_quantity.to_integral_value()
        ):
            raise ValidationError(
                "Piece-based products require whole-number quantities."
            )

        cart_item.quantity = new_quantity
        cart_item.save(update_fields=["quantity", "updated_at"])

        return cart_item

    if cart.items.count() >= MAX_CART_ITEMS:
        raise ValidationError(
            "A cart cannot contain more than 30 distinct products."
        )

    return CartItem.objects.create(
        cart=cart,
        product=product,
        quantity=quantity,
    )


@transaction.atomic
def update_item_quantity(user, item_id, quantity):
    try:
        quantity = Decimal(str(quantity))
    except (TypeError, ValueError):
        raise ValidationError("Invalid quantity.")

    if not quantity.is_finite() or quantity <= 0:
        raise ValidationError("Quantity must be greater than zero.")

    if quantity.as_tuple().exponent < -3:
        raise ValidationError(
            "Quantity cannot have more than 3 decimal places."
        )

    try:
        cart_item = (
            CartItem.objects.select_for_update()
            .select_related("product")
            .get(
                CartItemId=item_id,
                cart__user=user,
            )
        )
    except CartItem.DoesNotExist:
        raise ValidationError("Cart item not found.")

    if not cart_item.product.is_sellable:
        raise ValidationError("Product is unavailable.")

    if (
        cart_item.product.unit_of_measure == UnitOfMeasure.PIECE
        and quantity != quantity.to_integral_value()
    ):
        raise ValidationError(
            "Piece-based products require whole-number quantities."
        )

    cart_item.quantity = quantity
    cart_item.save(update_fields=["quantity", "updated_at"])

    return cart_item

@transaction.atomic
def remove_item(user, item_id):
    try:
        cart_item = CartItem.objects.get(
            CartItemId=item_id,
            cart__user=user,
        )
    except CartItem.DoesNotExist:
        raise ValidationError("Cart item not found.")

    cart_item.delete()


@transaction.atomic
def clear_cart(user):
    CartItem.objects.filter(
        cart__user=user
    ).delete()










