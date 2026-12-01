from rest_framework import serializers

from .models import Payment, PaymentEvent, Refund


class PaymentInitiateSerializer(serializers.Serializer):
    order_id = serializers.IntegerField(min_value=1)


class CustomerPaymentSerializer(serializers.ModelSerializer):
    """What a customer may see about their own payment: no gateway details."""

    order_id = serializers.IntegerField(read_only=True)
    order_number = serializers.CharField(source="order.order_number", read_only=True)

    class Meta:
        model = Payment
        fields = [
            "tran_id", "status", "amount", "currency",
            "order_id", "order_number", "created_at", "completed_at",
        ]
        read_only_fields = fields


class PaymentEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentEvent
        fields = [
            "id", "source", "outcome", "detail", "signature_ok",
            "payload", "created_at",
        ]
        read_only_fields = fields


class RefundSerializer(serializers.ModelSerializer):
    requested_by_username = serializers.CharField(
        source="requested_by.username", default=None, read_only=True
    )

    class Meta:
        model = Refund
        fields = [
            "id", "payment_id", "amount", "reason", "status",
            "refund_trans_id", "refund_ref_id", "error_reason",
            "requested_by_username", "created_at", "completed_at",
        ]
        read_only_fields = fields


class AdminPaymentSerializer(serializers.ModelSerializer):
    order_id = serializers.IntegerField(read_only=True)
    order_number = serializers.CharField(source="order.order_number", read_only=True)
    reviewed_by_username = serializers.CharField(
        source="reviewed_by.username", default=None, read_only=True
    )

    class Meta:
        model = Payment
        fields = [
            "id", "order_id", "order_number", "tran_id", "provider",
            "amount", "currency", "status", "val_id", "bank_tran_id",
            "card_type", "card_brand", "card_issuer", "store_amount",
            "risk_level", "risk_title", "review_required",
            "reviewed_by_username", "reviewed_at", "review_note",
            "failure_reason", "created_at", "completed_at",
        ]
        read_only_fields = fields


class AdminPaymentDetailSerializer(AdminPaymentSerializer):
    events = serializers.SerializerMethodField()
    refunds = RefundSerializer(many=True, read_only=True)

    class Meta(AdminPaymentSerializer.Meta):
        fields = AdminPaymentSerializer.Meta.fields + ["events", "refunds"]
        read_only_fields = fields

    def get_events(self, payment):
        events = list(payment.events.all())[-50:]

        return PaymentEventSerializer(events, many=True).data


class RefundRequestSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class ClearReviewSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=255)