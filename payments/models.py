from django.conf import settings
from django.db import models
from django.db.models import Q

from orders.models import Order


class Payment(models.Model):
    """One attempt to pay an order through the gateway.

    An order can have several attempts, but at most one SUCCEEDED payment.
    Money captured a second time is kept as DUPLICATE so it can be refunded.
    """

    class Provider(models.TextChoices):
        SSLCOMMERZ = "SSLCOMMERZ", "SSLCommerz"

    class Status(models.TextChoices):
        INITIATED = "INITIATED", "Waiting for the customer"
        SUCCEEDED = "SUCCEEDED", "Paid"
        FAILED = "FAILED", "Failed"
        CANCELLED = "CANCELLED", "Cancelled by the customer"
        EXPIRED = "EXPIRED", "Not paid in time"
        DUPLICATE = "DUPLICATE", "Paid again (needs a refund)"
        REFUNDED = "REFUNDED", "Refunded"

    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, related_name="payments"
    )
    provider = models.CharField(
        max_length=20, choices=Provider.choices, default=Provider.SSLCOMMERZ
    )
    # Our unique reference sent to the gateway.
    tran_id = models.CharField(max_length=30, unique=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="BDT")
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.INITIATED
    )

    # Gateway data, filled in after the gateway confirms the payment.
    session_key = models.CharField(max_length=100, blank=True)
    val_id = models.CharField(max_length=60, null=True, blank=True, unique=True)
    bank_tran_id = models.CharField(max_length=80, blank=True)
    card_type = models.CharField(max_length=100, blank=True)
    card_brand = models.CharField(max_length=100, blank=True)
    card_issuer = models.CharField(max_length=150, blank=True)
    store_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    risk_level = models.SmallIntegerField(null=True, blank=True)
    risk_title = models.CharField(max_length=60, blank=True)

    # A risky payment holds the order until an admin reviews it.
    review_required = models.BooleanField(default=False)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=255, blank=True)

    failure_reason = models.CharField(max_length=255, blank=True)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["order", "status"], name="payment_order_status_idx"),
            models.Index(fields=["status", "created_at"], name="payment_status_created_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0), name="payment_amount_positive"
            ),
            models.CheckConstraint(
                condition=Q(status__in=[
                    "INITIATED", "SUCCEEDED", "FAILED", "CANCELLED",
                    "EXPIRED", "DUPLICATE", "REFUNDED",
                ]),
                name="payment_valid_status",
            ),
            # The database itself refuses to count two payments for one order.
            models.UniqueConstraint(
                fields=["order"],
                condition=Q(status="SUCCEEDED"),
                name="payment_one_succeeded_per_order",
            ),
        ]

    def __str__(self):
        return f"{self.tran_id} ({self.status})"


class PaymentEvent(models.Model):
    """Append-only log of everything the gateway told us or we asked it."""

    class Source(models.TextChoices):
        INITIATE = "INITIATE", "Payment started"
        SUCCESS_URL = "SUCCESS_URL", "Browser return: success"
        FAIL_URL = "FAIL_URL", "Browser return: failed"
        CANCEL_URL = "CANCEL_URL", "Browser return: cancelled"
        IPN = "IPN", "Gateway notification"
        RECONCILE = "RECONCILE", "Automatic reconciliation"
        ADMIN_SYNC = "ADMIN_SYNC", "Admin refresh"
        REVIEW = "REVIEW", "Risk review"
        REFUND = "REFUND", "Refund"

    payment = models.ForeignKey(
        Payment, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="events",
    )
    tran_id = models.CharField(max_length=64, blank=True, db_index=True)
    source = models.CharField(max_length=20, choices=Source.choices)
    outcome = models.CharField(max_length=40)
    detail = models.CharField(max_length=255, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    signature_ok = models.BooleanField(null=True, blank=True)
    remote_addr = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return f"{self.source} {self.outcome} {self.tran_id}"


class Refund(models.Model):
    """A full refund of one payment, tracked until the gateway confirms it."""

    class Status(models.TextChoices):
        INITIATED = "INITIATED", "Requested"
        PROCESSING = "PROCESSING", "Accepted by the gateway"
        REFUNDED = "REFUNDED", "Refunded"
        FAILED = "FAILED", "Failed"

    payment = models.ForeignKey(
        Payment, on_delete=models.PROTECT, related_name="refunds"
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=255)
    # Sent to the gateway as refund_trans_id; re-sending it is safe.
    refund_trans_id = models.CharField(max_length=30, unique=True)
    refund_ref_id = models.CharField(max_length=60, blank=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.INITIATED
    )
    error_reason = models.CharField(max_length=255, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0), name="refund_amount_positive"
            ),
            models.CheckConstraint(
                condition=Q(status__in=[
                    "INITIATED", "PROCESSING", "REFUNDED", "FAILED",
                ]),
                name="refund_valid_status",
            ),
            # Never two live refunds for the same payment.
            models.UniqueConstraint(
                fields=["payment"],
                condition=Q(status__in=["INITIATED", "PROCESSING", "REFUNDED"]),
                name="refund_one_active_per_payment",
            ),
        ]

    def __str__(self):
        return f"{self.refund_trans_id} ({self.status})"