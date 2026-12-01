from django.contrib import admin

from .models import (
    Order,
    OrderItem,
    OrderStatusHistory,
    PaymentHistory,
)


class ReadOnlyInlineMixin:
    extra = 0
    can_delete = False

    def get_readonly_fields(self, request, obj=None):
        # Every displayed field is read-only (also covers non-editable
        # ones such as created_at, which cannot be form fields).
        return list(self.fields)

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class OrderItemInline(ReadOnlyInlineMixin, admin.TabularInline):
    model = OrderItem
    fields = [
        "product",
        "product_name",
        "unit_price",
        "quantity",
        "unit",
        "subtotal",
    ]


class OrderStatusHistoryInline(ReadOnlyInlineMixin, admin.TabularInline):
    model = OrderStatusHistory
    fields = [
        "previous_status",
        "new_status",
        "changed_by",
        "note",
        "created_at",
    ]


class PaymentHistoryInline(ReadOnlyInlineMixin, admin.TabularInline):
    model = PaymentHistory
    fields = [
        "previous_status",
        "new_status",
        "changed_by",
        "note",
        "created_at",
    ]


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    """Orders are created by checkout and changed only through services.

    Status, payment status, money fields and snapshots are read-only for
    everyone (superusers included) so that every state change goes
    through the services that deduct/restock inventory and write history.
    Only the internal admin note can be edited here.
    """

    list_display = [
        "order_number",
        "user",
        "status",
        "payment_status",
        "total_amount",
        "created_at",
    ]

    list_filter = [
        "status",
        "payment_status",
        "payment_method",
        "created_at",
    ]

    search_fields = [
        "order_number",
        "user__email",
        "shipping_phone",
    ]

    readonly_fields = [
        field.name
        for field in Order._meta.fields
        if field.name != "admin_note"
    ]

    inlines = [
        OrderItemInline,
        OrderStatusHistoryInline,
        PaymentHistoryInline,
    ]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnlyModelAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(OrderItem)
class OrderItemAdmin(ReadOnlyModelAdmin):
    list_display = [
        "order",
        "product_name",
        "quantity",
        "unit",
        "unit_price",
        "subtotal",
    ]

    search_fields = [
        "order__order_number",
        "product_name",
    ]


@admin.register(OrderStatusHistory)
class OrderStatusHistoryAdmin(ReadOnlyModelAdmin):
    list_display = [
        "order",
        "previous_status",
        "new_status",
        "changed_by",
        "created_at",
    ]


@admin.register(PaymentHistory)
class PaymentHistoryAdmin(ReadOnlyModelAdmin):
    list_display = [
        "order",
        "previous_status",
        "new_status",
        "changed_by",
        "created_at",
    ]
