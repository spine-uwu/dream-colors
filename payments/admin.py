from django.contrib import admin

from .models import Payment, PaymentEvent, Refund


class ReadOnlyAdmin(admin.ModelAdmin):
    """Money records change only through the payment services."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdmin):
    list_display = ("tran_id", "order", "amount", "status", "review_required", "created_at")
    list_filter = ("status", "review_required", "provider")
    search_fields = ("tran_id", "order__order_number", "bank_tran_id", "val_id")


@admin.register(PaymentEvent)
class PaymentEventAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "source", "outcome", "tran_id")
    list_filter = ("source", "outcome")
    search_fields = ("tran_id",)


@admin.register(Refund)
class RefundAdmin(ReadOnlyAdmin):
    list_display = ("refund_trans_id", "payment", "amount", "status", "created_at")
    list_filter = ("status",)
    search_fields = ("refund_trans_id", "refund_ref_id", "payment__tran_id")