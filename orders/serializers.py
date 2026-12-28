from rest_framework import serializers
from .models import (
    Order,
    OrderItem,
    OrderStatus,
    OrderStatusHistory,
    PaymentHistory,
    PaymentMethod,
    PaymentStatus,
)


class CheckoutSerializer(serializers.Serializer):
    address_id = serializers.IntegerField(min_value=1)

    payment_method = serializers.ChoiceField(
        choices=PaymentMethod.choices,
        required=False,
        default=PaymentMethod.COD,
    )
    cart_item_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=False,
    )
    customer_note = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=1000,
    )

    def validate_cart_item_ids(self, value):
        if len(value) != len(set(value)):
            raise serializers.ValidationError(
                "Duplicate cart item IDs are not allowed."
            )

        return value


class OrderStatusUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=OrderStatus.choices
    )

    note = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=1000,
    )


class AdminOrderItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderItem
        fields = [
            "id",
            "product_id",
            "product_name",
            "unit_price",
            "quantity",
            "unit",
            "subtotal",
        ]


class AdminOrderListSerializer(serializers.ModelSerializer):
    customer_username = serializers.CharField(
        source="user.username",
        read_only=True,
    )

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "customer_username",
            "status",
            "payment_method",
            "payment_status",
            "total_amount",
            "created_at",
        ]


class AdminOrderDetailSerializer(serializers.ModelSerializer):
    customer_username = serializers.CharField(
        source="user.username",
        read_only=True,
    )

    customer_email = serializers.EmailField(
        source="user.email",
        read_only=True,
    )

    items = AdminOrderItemSerializer(
        many=True,
        read_only=True,
    )

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "customer_username",
            "customer_email",
            "status",
            "payment_method",
            "payment_status",
            "subtotal",
            "delivery_charge",
            "discount_percentage",
            "discount_amount",
            "total_amount",
            "shipping_name",
            "shipping_phone",
            "shipping_label",
            "shipping_address_details",
            "shipping_city",
            "customer_note",
            "admin_note",
            "estimated_delivery_date",
            "shipped_at",
            "delivered_at",
            "cancelled_at",
            "items",
            "created_at",
            "updated_at",
        ]


class OrderStatusHistorySerializer(serializers.ModelSerializer):
    changed_by_username = serializers.SerializerMethodField()

    class Meta:
        model = OrderStatusHistory
        fields = [
            "id",
            "previous_status",
            "new_status",
            "changed_by_username",
            "note",
            "created_at",
        ]

    def get_changed_by_username(self, obj):
        if obj.changed_by is None:
            return None

        return obj.changed_by.username



class PaymentStatusUpdateSerializer(serializers.Serializer):
    payment_status = serializers.ChoiceField(
        choices=PaymentStatus.choices
    )
    note = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=1000
    )


class PaymentHistorySerializer(serializers.ModelSerializer):
    changed_by_username = serializers.SerializerMethodField()

    class Meta:
        model = PaymentHistory
        fields = [
            "id",
            "previous_status",
            "new_status",
            "changed_by_username",
            "note",
            "created_at",
        ]

    def get_changed_by_username(self, obj):
        if obj.changed_by:
            return obj.changed_by.username
        return None



# ==========================================================
# CUSTOMER-FACING (own orders). Deliberately excludes admin_note,
# status-change authors/notes, stock and any internal data.
# ==========================================================

class CustomerOrderItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderItem
        fields = [
            "product_id",
            "product_name",
            "unit_price",
            "quantity",
            "unit",
            "subtotal",
        ]


class CustomerStatusEventSerializer(serializers.ModelSerializer):
    status = serializers.CharField(source="new_status", read_only=True)

    class Meta:
        model = OrderStatusHistory
        fields = ["status", "created_at"]


class CustomerOrderListSerializer(serializers.ModelSerializer):
    item_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "status",
            "payment_method",
            "payment_status",
            "total_amount",
            "item_count",
            "created_at",
        ]


class CustomerOrderDetailSerializer(serializers.ModelSerializer):
    items = CustomerOrderItemSerializer(many=True, read_only=True)
    timeline = CustomerStatusEventSerializer(
        source="status_history",
        many=True,
        read_only=True,
    )
    # For the printed receipt: when the order was paid and the reference the
    # customer can quote. Both are null until the order is paid.
    paid_at = serializers.SerializerMethodField()
    payment_reference = serializers.SerializerMethodField()

    def get_paid_at(self, order):
        if order.payment_status not in ("PAID", "REFUNDED"):
            return None

        paid = (
            order.payment_history
            .filter(new_status="PAID")
            .order_by("-created_at", "-pk")
            .values_list("created_at", flat=True)
            .first()
        )

        # Same format and time zone as created_at.
        return None if paid is None else serializers.DateTimeField().to_representation(paid)

    def get_payment_reference(self, order):
        """Our own transaction id of the payment that settled this order.

        Never the gateway's references or any card detail."""
        if order.payment_method != "ONLINE" or order.payment_status not in ("PAID", "REFUNDED"):
            return None

        return (
            order.payments
            .filter(status__in=("SUCCEEDED", "REFUNDED"))
            .order_by("-completed_at", "-pk")
            .values_list("tran_id", flat=True)
            .first()
        )
    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "status",
            "payment_method",
            "payment_status",
            "paid_at",
            "payment_reference",
            "subtotal",
            "delivery_charge",
            "discount_percentage",
            "discount_amount",
            "total_amount",
            "shipping_name",
            "shipping_phone",
            "shipping_address_details",
            "shipping_city",
            "customer_note",
            "estimated_delivery_date",
            "courier_name",
            "courier_tracking_number",
            "shipped_at",
            "delivered_at",
            "cancelled_at",
            "items",
            "timeline",
            "created_at",
        ]