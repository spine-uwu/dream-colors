
import logging
import uuid
from decimal import Decimal, ROUND_HALF_UP
from payments.models import Payment
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from payments import rules
from cart.models import Cart, CartItem
from products.models import Product, StockMovement
from products.services.inventory import InventoryService
from users.models import UserAddress

from .models import (
    Order,
    OrderItem,
    OrderStatus,
    OrderStatusHistory,
    PaymentMethod,
    PaymentStatus,
    PaymentHistory
)

logger = logging.getLogger(__name__)

# Stock is deducted at CONFIRMED and the goods are still in the warehouse
# until SHIPPED, so cancelling from these states gives the stock back.
# Cancelling a SHIPPED order is different: goods have left, so stock is
# only restored by a manual RETURN after inspection.
RESTOCK_ON_CANCEL_STATUSES = {
    OrderStatus.CONFIRMED,
    OrderStatus.PROCESSING,
}


def _sale_reference(order, item):
    return f"website-order-{order.pk}-item-{item.pk}-sale"


def _restock_reference(order, item):
    return f"website-order-{order.pk}-item-{item.pk}-restock"


def _restock_cancelled_order(order, changed_by):
    """Return deducted stock to inventory for a cancelled, unshipped order.

    Only items with a recorded SALE movement are restocked, so an order
    that was confirmed without a deduction (e.g. edited directly in the
    database) can never inflate stock.
    """
    items = list(order.items.order_by("product_id", "pk"))

    sold_references = set(
        StockMovement.objects.filter(
            source=StockMovement.Source.WEBSITE,
            movement_type=StockMovement.MovementType.SALE,
            source_reference__in=[
                _sale_reference(order, item) for item in items
            ],
        ).values_list("source_reference", flat=True)
    )

    for item in items:
        if _sale_reference(order, item) not in sold_references:
            logger.warning(
                "Order %s item %s has no SALE movement; not restocking.",
                order.order_number,
                item.pk,
            )
            continue

        InventoryService.record_movement(
            product_id=item.product_id,
            movement_type=StockMovement.MovementType.RESTOCK,
            quantity=item.quantity,
            source=StockMovement.Source.WEBSITE,
            reason=(
                f"Website order {order.order_number} cancelled "
                "before shipment"
            ),
            created_by=changed_by,
            source_reference=_restock_reference(order, item),
        )


ALLOWED_TRANSITIONS = {
    OrderStatus.PENDING: {
        OrderStatus.CONFIRMED,
        OrderStatus.CANCELLED,
    },
    OrderStatus.CONFIRMED: {
        OrderStatus.PROCESSING,
        OrderStatus.CANCELLED,
    },
    OrderStatus.PROCESSING: {
        OrderStatus.SHIPPED,
        OrderStatus.CANCELLED,
    },
    OrderStatus.SHIPPED: {
        OrderStatus.DELIVERED,
        OrderStatus.CANCELLED,
    },
    OrderStatus.DELIVERED: set(),
    OrderStatus.CANCELLED: set(),
}


@transaction.atomic
def transition_order_status(
    order_id,
    new_status,
    changed_by=None,
    note="",
):
    order = Order.objects.select_for_update().get(pk=order_id)

    if new_status not in OrderStatus.values:
        raise ValidationError({
            "status": "Invalid order status."
        })

    if new_status not in ALLOWED_TRANSITIONS[order.status]:
        raise ValidationError({
            "status": (
                f"Cannot transition order from "
                f"{order.status} to {new_status}."
            )
        })

    note = (note or "").strip()
    if new_status == OrderStatus.CANCELLED and not note:
        raise ValidationError({
            "note": "A cancellation reason is required."
        })

    if new_status == OrderStatus.CONFIRMED:
        

        if Payment.objects.filter(
            order_id=order.pk, review_required=True
        ).exists():
            raise ValidationError({
                "status": (
                    "A payment on this order was flagged as risky and needs "
                    "admin review before the order can be confirmed."
                )
            })

    # Deduct inventory only when an order is confirmed.
    if new_status == OrderStatus.CONFIRMED:
        # Lock products in a consistent order to avoid deadlocks between
        # concurrent confirmations.
        items = list(
            order.items.select_related("product").order_by(
                "product_id", "pk"
            )
        )

        if not items:
            raise ValidationError(
                "Cannot confirm an order without items."
            )

        for item in items:
            if item.unit != item.product.unit_of_measure:
                raise ValidationError(
                    f"The unit of measure for "
                    f"{item.product.name} has changed."
                )

            InventoryService.record_movement(
                product_id=item.product_id,
                movement_type=StockMovement.MovementType.SALE,
                quantity=item.quantity,
                source=StockMovement.Source.WEBSITE,
                reason=(
                    f"Website order {order.order_number} confirmed"
                ),
                created_by=changed_by,
                source_reference=_sale_reference(order, item),
            )

    if (
        new_status == OrderStatus.CANCELLED
        and order.status in RESTOCK_ON_CANCEL_STATUSES
    ):
        _restock_cancelled_order(order, changed_by)

    previous_status = order.status
    current_time = timezone.now()

    order.status = new_status
    update_fields = ["status", "updated_at"]

    if new_status == OrderStatus.SHIPPED:
        order.shipped_at = current_time
        update_fields.append("shipped_at")

    elif new_status == OrderStatus.DELIVERED:
        order.delivered_at = current_time
        update_fields.append("delivered_at")

    elif new_status == OrderStatus.CANCELLED:
        order.cancelled_at = current_time
        update_fields.append("cancelled_at")

    order.save(update_fields=update_fields)

    OrderStatusHistory.objects.create(
        order=order,
        previous_status=previous_status,
        new_status=new_status,
        changed_by=changed_by,
        note=note,
    )

    return order


@transaction.atomic
def checkout_order(
    user,
    address_id,
    cart_item_ids=None,
    customer_note="",
    payment_method=PaymentMethod.COD,
):
    if payment_method not in PaymentMethod.values:
        raise ValidationError({
            "payment_method": "Invalid payment method."
        })

    # 1. Lock the customer's cart.
    try:
        cart = Cart.objects.select_for_update().get(user=user)
    except Cart.DoesNotExist:
        raise ValidationError({
            "cart": "Your cart is empty."
        })

    # 2. Validate address ownership.
    address = UserAddress.objects.filter(
        pk=address_id,
        user=user,
    ).first()

    if address is None:
        raise ValidationError({
            "address_id": "Invalid shipping address."
        })

    if not address.phone_number:
        raise ValidationError({
            "address_id": (
                "This address has no phone number. "
                "Add one to the address before placing an order."
            )
        })

    # 3. Lock selected cart items.
    cart_items_query = CartItem.objects.select_for_update().filter(
        cart=cart
    )

    if cart_item_ids is not None:
        cart_items_query = cart_items_query.filter(
            pk__in=cart_item_ids
        )

    cart_items = list(cart_items_query.order_by("pk"))

    if (
        cart_item_ids is not None
        and len(cart_items) != len(set(cart_item_ids))
    ):
        raise ValidationError({
            "cart_item_ids": "One or more cart items are invalid."
        })

    if not cart_items:
        raise ValidationError(
            "Your cart has no items to checkout."
        )

    # 4. Lock product rows and retrieve fresh product data.
    product_ids = [item.product_id for item in cart_items]

    products = (
        Product.objects
        .select_for_update(of=("self",))
        .select_related("category")
        .filter(pk__in=product_ids)
        .order_by("pk")
    )

    product_map = {
        product.pk: product
        for product in products
    }

    # 5. Validate products and calculate order totals.
    subtotal = Decimal("0.00")
    order_items_data = []

    for cart_item in cart_items:
        product = product_map.get(cart_item.product_id)

        if product is None:
            raise ValidationError(
                "A product in your cart no longer exists."
            )

        if not product.is_sellable:
            raise ValidationError({
                "cart_item_ids": (
                    f"{product.name} is no longer available."
                )
            })

        quantity = cart_item.quantity

        if quantity <= 0:
            raise ValidationError(
                f"Invalid quantity for {product.name}."
            )

        if product.unit_of_measure == "PCS":
            if quantity != quantity.to_integral_value():
                raise ValidationError(
                    f"{product.name} must be purchased "
                    "in whole pieces."
                )

        if quantity > product.stock_quantity:
            raise ValidationError({
                "cart_item_ids": (
                    f"Insufficient stock for {product.name}."
                )
            })

        line_subtotal = (
            product.price * quantity
        ).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )

        subtotal += line_subtotal

        order_items_data.append({
            "product": product,
            "product_name": product.name,
            "unit_price": product.price,
            "quantity": quantity,
            "unit": product.unit_of_measure,
            "subtotal": line_subtotal,
        })

    # 6. Calculate final amount.
    delivery_charge = Decimal("0.00")
    discount_percentage = Decimal("0.00")
    discount_amount = Decimal("0.00")

    total_amount = (
        subtotal + delivery_charge - discount_amount
    )

    if payment_method == PaymentMethod.ONLINE:
        problem = rules.online_payment_problem(total_amount)

        if problem:
            raise ValidationError({"payment_method": problem})

    # 7. Generate a unique order number.
    order_number = (
        f"DC-{timezone.now().strftime('%Y%m%d')}-"
        f"{uuid.uuid4().hex[:10].upper()}"
    )

    # 8. Create the order.
    shipping_name = (
        f"{user.first_name} {user.last_name}".strip()
        or user.username
    )

    order = Order.objects.create(
        order_number=order_number,
        user=user,
        status=OrderStatus.PENDING,
        payment_method=payment_method,
        payment_status=PaymentStatus.UNPAID,
        subtotal=subtotal,
        delivery_charge=delivery_charge,
        discount_percentage=discount_percentage,
        discount_amount=discount_amount,
        total_amount=total_amount,
        shipping_address=address,
        shipping_name=shipping_name,
        shipping_phone=address.phone_number,
        shipping_address_details=address.address_details,
        shipping_city=address.city,
        customer_note=customer_note,
    )

    # 9. Create order item snapshots.
    OrderItem.objects.bulk_create([
        OrderItem(
            order=order,
            product=data["product"],
            product_name=data["product_name"],
            unit_price=data["unit_price"],
            quantity=data["quantity"],
            unit=data["unit"],
            subtotal=data["subtotal"],
        )
        for data in order_items_data
    ])

    # 10. Record initial order status.
    OrderStatusHistory.objects.create(
        order=order,
        previous_status=None,
        new_status=OrderStatus.PENDING,
        changed_by=user,
        note="Order placed by customer.",
    )

    PaymentHistory.objects.create(
        order=order,
        previous_status=None,
        new_status=PaymentStatus.UNPAID,
        changed_by=None,
        note="Payment status initialized at checkout.",
    )

    # 11. Remove only purchased cart items.
    CartItem.objects.filter(
        pk__in=[item.pk for item in cart_items]
    ).delete()

    return order


@transaction.atomic
def transition_payment_status(
    order_id,
    new_status,
    changed_by=None,
    note="",
    via_gateway=False,
):
    order = (
        Order.objects
        .select_for_update()
        .get(pk=order_id)
    )

    # Online payments are marked PAID/REFUNDED only by the payments app,
    # after the gateway has confirmed the money moved. Admins refund them
    # through the refund endpoint, never by editing the status.
    if order.payment_method == PaymentMethod.ONLINE and not via_gateway:
        raise ValidationError({
            "payment_status": (
                "Online payments are updated by the payment gateway. "
                "Use the payment refund endpoint to refund."
            )
        })

    if new_status not in PaymentStatus.values:
        raise ValidationError({
            "payment_status": "Invalid payment status."
        })

    current_status = order.payment_status

    allowed_transitions = {
        PaymentStatus.UNPAID: [PaymentStatus.PAID],
        PaymentStatus.PAID: [PaymentStatus.REFUNDED],
        PaymentStatus.REFUNDED: [],
    }

    if new_status not in allowed_transitions[current_status]:
        raise ValidationError({
            "payment_status": (
                f"Payment cannot transition from {current_status} "
                f"to {new_status}."
            )
        })

    if (
        new_status == PaymentStatus.PAID
        and order.payment_method == PaymentMethod.COD
        and order.status != OrderStatus.DELIVERED
    ):
        raise ValidationError({
            "payment_status": (
                "COD payment can only be marked PAID after delivery."
            )
        })

    note = (note or "").strip()

    if new_status == PaymentStatus.REFUNDED and not note:
        raise ValidationError({
            "note": (
                "A reason is required when marking a payment "
                "as refunded."
            )
        })

    order.payment_status = new_status
    order.save(update_fields=["payment_status", "updated_at"])

    PaymentHistory.objects.create(
        order=order,
        previous_status=current_status,
        new_status=new_status,
        changed_by=changed_by,
        note=note,
    )

    return order

