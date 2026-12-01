
import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Floor

from users.models import UserAddress
from products.models import Product, UnitOfMeasure


# ==========================================================
# ENUMS
# ==========================================================

class OrderStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    CONFIRMED = "CONFIRMED", "Confirmed"
    PROCESSING = "PROCESSING", "Processing"
    SHIPPED = "SHIPPED", "Shipped"
    DELIVERED = "DELIVERED", "Delivered"
    CANCELLED = "CANCELLED", "Cancelled"


class PaymentMethod(models.TextChoices):
    COD = "COD", "Cash on Delivery"
    ONLINE = "ONLINE", "Online payment (SSLCommerz)"


class PaymentStatus(models.TextChoices):
    UNPAID = "UNPAID", "Unpaid"
    PAID = "PAID", "Paid"
    REFUNDED = "REFUNDED", "Refunded"


# ==========================================================
# ORDER
# ==========================================================

class Order(models.Model):

    # Identification
    order_number = models.CharField(
        max_length=30,
        unique=True
    )

    tracking_token = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False
    )

    # Customer
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="orders"
    )

    # Order status
    status = models.CharField(
        max_length=20,
        choices=OrderStatus.choices,
        default=OrderStatus.PENDING
    )

    # Payment
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.COD
    )

    payment_status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.UNPAID
    )

    # Financial information
    subtotal = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0
    )

    delivery_charge = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )

    discount_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0
    )

    discount_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0
    )

    total_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0
    )

    # Original saved address reference
    shipping_address = models.ForeignKey(
        UserAddress,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders"
    )

    # Delivery address snapshots
    shipping_name = models.CharField(max_length=150)
    shipping_phone = models.CharField(max_length=20)
    shipping_label = models.CharField(max_length=50, blank=True)
    shipping_address_details = models.TextField()
    shipping_city = models.CharField(max_length=100)

    # Notes
    customer_note = models.TextField(blank=True)
    admin_note = models.TextField(blank=True)

    # Delivery information
    estimated_delivery_date = models.DateField(
        null=True,
        blank=True
    )

    courier_name = models.CharField(
        max_length=100,
        blank=True
    )

    courier_tracking_number = models.CharField(
        max_length=100,
        blank=True
    )

    shipped_at = models.DateTimeField(
        null=True,
        blank=True
    )

    delivered_at = models.DateTimeField(
        null=True,
        blank=True
    )

    cancelled_at = models.DateTimeField(
        null=True,
        blank=True
    )

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.order_number

    class Meta:
        ordering = ["-created_at", "-pk"]

        constraints = [
            models.CheckConstraint(
                condition=Q(subtotal__gte=0),
                name="order_subtotal_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(delivery_charge__gte=0),
                name="order_delivery_charge_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(discount_percentage__gte=0)
                & Q(discount_percentage__lte=100),
                name="order_discount_percentage_valid"
            ),
            models.CheckConstraint(
                condition=Q(discount_amount__gte=0),
                name="order_discount_amount_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(discount_amount__lte=F("subtotal")),
                name="order_discount_not_exceed_subtotal"
            ),
            models.CheckConstraint(
                condition=Q(total_amount__gte=0),
                name="order_total_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(
                    total_amount=(
                        F("subtotal")
                        + F("delivery_charge")
                        - F("discount_amount")
                    )
                ),
                name="order_total_matches_components"
            ),
            models.CheckConstraint(
                condition=Q(status__in=OrderStatus.values),
                name="order_valid_status"
            ),
            models.CheckConstraint(
                condition=Q(payment_method__in=PaymentMethod.values),
                name="order_valid_payment_method"
            ),
            models.CheckConstraint(
                condition=Q(payment_status__in=PaymentStatus.values),
                name="order_valid_payment_status"
            ),
        ]

        indexes = [
            models.Index(
                fields=["user", "status"],
                name="order_user_status_idx"
            ),
            models.Index(
                fields=["status", "-created_at"],
                name="order_status_created_idx"
            ),
            models.Index(
                fields=["created_at"],
                name="order_created_idx"
            ),
        ]


# ==========================================================
# ORDER ITEM
# ==========================================================

class OrderItem(models.Model):

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items"
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="order_items"
    )

    # Product snapshots
    product_name = models.CharField(max_length=150)

    unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3
    )

    unit = models.CharField(
        max_length=3,
        choices=UnitOfMeasure.choices
    )

    subtotal = models.DecimalField(
        max_digits=12,
        decimal_places=2
    )

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.product_name} - {self.order.order_number}"

    class Meta:
        ordering = ["created_at", "pk"]

        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gt=0),
                name="order_item_quantity_positive"
            ),
            models.CheckConstraint(
                condition=Q(unit_price__gte=0),
                name="order_item_price_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(subtotal__gte=0),
                name="order_item_subtotal_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(unit__in=UnitOfMeasure.values),
                name="order_item_valid_unit"
            ),
            models.CheckConstraint(
                condition=(
                    Q(unit=UnitOfMeasure.GOJ)
                    | Q(quantity=Floor(F("quantity")))
                ),
                name="order_item_pcs_quantity_whole"
            ),
            models.UniqueConstraint(
                fields=["order", "product"],
                name="unique_product_per_order"
            ),
        ]


# ==========================================================
# ORDER STATUS HISTORY
# ==========================================================

class OrderStatusHistory(models.Model):

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="status_history"
    )

    previous_status = models.CharField(
        max_length=20,
        choices=OrderStatus.choices,
        null=True,
        blank=True
    )

    new_status = models.CharField(
        max_length=20,
        choices=OrderStatus.choices
    )

    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_status_changes"
    )

    note = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return (
            f"{self.order.order_number}: "
            f"{self.previous_status} -> {self.new_status}"
        )

    class Meta:
        ordering = ["created_at", "pk"]

        constraints = [
            models.CheckConstraint(
                condition=Q(new_status__in=OrderStatus.values),
                name="order_history_valid_new_status"
            ),
            models.CheckConstraint(
                condition=(
                    Q(previous_status__isnull=True)
                    | Q(previous_status__in=OrderStatus.values)
                ),
                name="order_history_valid_previous_status"
            ),
        ]

# ==========================================================
# Payment History
# ==========================================================

class PaymentHistory(models.Model):
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="payment_history"
    )
    previous_status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        null=True,
        blank=True
    )
    new_status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices
    )
    changed_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payment_status_changes"
    )
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return f"{self.order.order_number}: {self.new_status}"


