"""Payment rules. Views stay thin; everything that moves money lives here.

Principles
----------
* The browser is never trusted. A success is accepted only after the
gateway's server-to-server Validation API confirms it AND the transaction
ID, amount and currency match what we stored when the payment started.
* Callbacks are idempotent: the redirect and the IPN can both arrive, in
any order or twice, and the order is credited once.
* External calls happen outside database transactions; state changes happen
inside short transactions with row locks.
* A gateway outage leaves a payment pending; retrying is always safe.
"""
import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from orders.models import Order, OrderStatus, PaymentMethod, PaymentStatus
from orders.services import transition_payment_status

from . import gateways, rules
from .exceptions import PaymentGatewayError, PaymentsUnavailable
from .gateways.base import GatewayError, GatewayUnavailable, SessionRequest
from .models import Payment, PaymentEvent, Refund

logger = logging.getLogger(__name__)

SUCCESS = "success"
FAILED = "failed"
CANCELLED = "cancelled"
PENDING = "pending"
INVALID = "invalid"

# Payments whose money is accounted for; callbacks for them change nothing.
SETTLED = (
    Payment.Status.SUCCEEDED,
    Payment.Status.DUPLICATE,
    Payment.Status.REFUNDED,
)
# Attempts that a verified success may still turn into a payment.
OPEN = (
    Payment.Status.INITIATED,
    Payment.Status.EXPIRED,
    Payment.Status.FAILED,
    Payment.Status.CANCELLED,
)
PAYABLE_ORDER_STATUSES = (
    OrderStatus.PENDING, OrderStatus.CONFIRMED, OrderStatus.PROCESSING,
)

_SENSITIVE_KEYS = {"store_passwd", "store_password", "password"}
_MAX_PAYLOAD_FIELDS = 80


@dataclass(frozen=True)
class CallbackResult:
    outcome: str
    payment: Payment | None = None


# ----------------------------------------------------------------------
# audit log
# ----------------------------------------------------------------------

def _clean_payload(data):
    cleaned = {}

    for key, value in list(data.items())[:_MAX_PAYLOAD_FIELDS]:
        key = str(key)[:60]

        if key.lower() in _SENSITIVE_KEYS:
            continue

        cleaned[key] = str(value)[:300]

    return cleaned


def _log(source, outcome, *, payment=None, tran_id="", detail="",
        payload=None, signature_ok=None, remote_addr=None):
    return PaymentEvent.objects.create(
        payment=payment,
        tran_id=(payment.tran_id if payment else tran_id)[:64],
        source=source,
        outcome=outcome[:40],
        detail=detail[:255],
        payload=_clean_payload(payload or {}),
        signature_ok=signature_ok,
        remote_addr=remote_addr or None,
    )


def _outcome_for(payment):
    if payment.status in SETTLED:
        return SUCCESS

    if payment.status == Payment.Status.CANCELLED:
        return CANCELLED

    if payment.status in (Payment.Status.FAILED, Payment.Status.EXPIRED):
        return FAILED

    return PENDING


# ----------------------------------------------------------------------
# starting a payment
# ----------------------------------------------------------------------

def _new_tran_id(order):
    return f"DC{order.pk}-{uuid.uuid4().hex[:14]}"


def _callback_url(name):
    return f"{settings.PAYMENT_PUBLIC_BASE_URL}/api/payments/sslcommerz/{name}/"


def initiate_payment(user, order_id):
    """Start an online payment for the customer's own order.

    Returns (payment, redirect_url). Raises Order.DoesNotExist (also for
    other people's orders), ValidationError, PaymentsUnavailable or
    PaymentGatewayError.
    """
    if not rules.payments_available():
        raise PaymentsUnavailable("Online payment is not available right now.")

    with transaction.atomic():
        order = (
            Order.objects.select_for_update()
            .select_related("user")
            .get(pk=order_id, user=user)
        )

        if order.payment_method != PaymentMethod.ONLINE:
            raise ValidationError(
                {"order_id": "This order is not set up for online payment."}
            )

        if order.payment_status != PaymentStatus.UNPAID:
            raise ValidationError({"order_id": "This order is already paid."})

        if order.status not in PAYABLE_ORDER_STATUSES:
            raise ValidationError(
                {"order_id": "This order can no longer be paid."}
            )

        if Payment.objects.filter(
            order=order, status=Payment.Status.SUCCEEDED
        ).exists():
            raise ValidationError({"order_id": "This order is already paid."})

        problem = rules.online_payment_problem(order.total_amount)

        if problem:
            raise ValidationError({"order_id": problem})

        # Older unpaid attempts are superseded. A late success on one of
        # them is still honoured (see confirm_payment).
        Payment.objects.filter(
            order=order, status=Payment.Status.INITIATED
        ).update(
            status=Payment.Status.EXPIRED,
            failure_reason="Replaced by a newer payment attempt.",
        )

        payment = Payment.objects.create(
            order=order,
            tran_id=_new_tran_id(order),
            amount=order.total_amount,
            currency=rules.CURRENCY,
            initiated_by=user,
        )

    names = ", ".join(i.product_name for i in order.items.all())

    request = SessionRequest(
        tran_id=payment.tran_id,
        amount=payment.amount,
        currency=payment.currency,
        customer_name=order.shipping_name,
        customer_email=order.user.email,
        customer_phone=order.shipping_phone,
        address=order.shipping_address_details,
        city=order.shipping_city,
        postcode=settings.PAYMENT_CUSTOMER_POSTCODE,
        num_items=order.items.count(),
        product_name=names or order.order_number,
        success_url=_callback_url("success"),
        fail_url=_callback_url("fail"),
        cancel_url=_callback_url("cancel"),
        ipn_url=_callback_url("ipn"),
        reference_a=order.order_number,
        reference_b=str(payment.pk),
    )

    try:
        session = gateways.get_gateway().create_session(request)
    except GatewayError as exc:
        Payment.objects.filter(pk=payment.pk).update(
            status=Payment.Status.FAILED,
            failure_reason="The gateway could not start the payment.",
        )
        _log(PaymentEvent.Source.INITIATE, "GATEWAY_ERROR",
            payment=payment, detail=str(exc))
        raise PaymentGatewayError(str(exc)) from None

    Payment.objects.filter(pk=payment.pk).update(session_key=session.session_key)
    payment.refresh_from_db()
    _log(PaymentEvent.Source.INITIATE, "STARTED", payment=payment)

    return payment, session.redirect_url


# ----------------------------------------------------------------------
# confirming payments
# ----------------------------------------------------------------------

def _validation_problem(payment, result, val_id):
    """Why a gateway answer does not prove this payment, or None."""
    if not result.is_paid:
        return f"gateway status {result.status or 'unknown'}"

    if result.tran_id != payment.tran_id:
        return "transaction id mismatch"

    if result.val_id and result.val_id != val_id:
        return "validation id mismatch"

    if result.amount is None or result.amount != payment.amount:
        return "amount mismatch"

    if result.currency != payment.currency or result.currency_type != payment.currency:
        return "currency mismatch"

    if result.currency_amount is not None and result.currency_amount != payment.amount:
        return "currency amount mismatch"

    return None


def _store_result(payment, result, val_id):
    payment.val_id = val_id
    payment.bank_tran_id = result.bank_tran_id
    payment.card_type = result.card_type
    payment.card_brand = result.card_brand
    payment.card_issuer = result.card_issuer
    payment.store_amount = result.store_amount
    payment.risk_level = result.risk_level
    payment.risk_title = result.risk_title
    payment.completed_at = timezone.now()
    payment.failure_reason = ""


def _apply_success(payment_id, result, val_id, source, remote_addr):
    try:
        with transaction.atomic():
            payment = Payment.objects.select_for_update().get(pk=payment_id)

            if payment.status in SETTLED:
                return _outcome_for(payment)

            order = Order.objects.select_for_update().get(pk=payment.order_id)

            already_paid = (
                order.payment_status != PaymentStatus.UNPAID
                or Payment.objects.filter(
                    order=order, status=Payment.Status.SUCCEEDED
                ).exclude(pk=payment.pk).exists()
            )

            _store_result(payment, result, val_id)

            # SSLCommerz: risk level 1 means "hold the service".
            if result.risk_level == 1:
                payment.review_required = True

            payment.status = (
                Payment.Status.DUPLICATE if already_paid
                else Payment.Status.SUCCEEDED
            )
            payment.save()

            if not already_paid:
                transition_payment_status(
                    order.pk,
                    PaymentStatus.PAID,
                    changed_by=None,
                    note=f"Online payment {payment.tran_id}",
                    via_gateway=True,
                )
    except IntegrityError:
        # The same validation id is already attached to another payment.
        payment = Payment.objects.get(pk=payment_id)
        _log(source, "REPLAY_REJECTED", payment=payment, remote_addr=remote_addr,
            detail="validation id already used")
        return INVALID

    detail = (
        "paid again; refund needed" if payment.status == Payment.Status.DUPLICATE
        else ("risky; held for review" if payment.review_required else "")
    )
    _log(source, payment.status, payment=payment, detail=detail,
        remote_addr=remote_addr)

    return SUCCESS


def confirm_payment(payment_id, val_id, source=PaymentEvent.Source.IPN,
                    remote_addr=None):
    """Ask the gateway whether this payment really happened; apply the answer."""
    payment = Payment.objects.get(pk=payment_id)

    # Already accounted for: no gateway call, nothing to change.
    if payment.status in SETTLED:
        return SUCCESS

    try:
        result = gateways.get_gateway().validate_payment(val_id)
    except GatewayError as exc:
        _log(source, "GATEWAY_UNAVAILABLE", payment=payment,
            detail=str(exc), remote_addr=remote_addr)
        return PENDING

    problem = _validation_problem(payment, result, val_id)

    if problem:
        _reject(payment, problem, source, remote_addr,
                suspicious=result.is_paid)
        return FAILED

    return _apply_success(payment.pk, result, val_id, source, remote_addr)


def _reject(payment, problem, source, remote_addr, suspicious):
    """The gateway's answer did not prove the payment."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)

        if payment.status in OPEN:
            payment.status = Payment.Status.FAILED
            payment.failure_reason = problem[:255]

            # The gateway says it is paid but the details disagree with
            # ours: money may have moved, so a human must look.
            if suspicious:
                payment.review_required = True

            payment.save()

    _log(source, "REJECTED", payment=payment, detail=problem,
        remote_addr=remote_addr)


def _close_attempt(payment, status, reason):
    """Informational fail/cancel signal; never overrides a settled payment."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)

        if payment.status == Payment.Status.INITIATED:
            payment.status = status
            payment.failure_reason = reason[:255]
            payment.completed_at = timezone.now()
            payment.save()

    return _outcome_for(payment)


def process_gateway_callback(source, data, remote_addr=None):
    """Handle a success/fail/cancel return or an IPN from the gateway."""
    tran_id = str(data.get("tran_id") or "")[:60]
    posted_status = str(data.get("status") or "").upper()
    val_id = str(data.get("val_id") or "")[:60]

    payment = (
        Payment.objects.select_related("order").filter(tran_id=tran_id).first()
        if tran_id else None
    )

    try:
        signature_ok = gateways.get_gateway().signature_matches(data)
    except Exception:  # advisory only
        signature_ok = None

    if payment is None:
        _log(source, "UNKNOWN_TRANSACTION", tran_id=tran_id, payload=data,
            signature_ok=signature_ok, remote_addr=remote_addr)
        return CallbackResult(INVALID, None)

    Source = PaymentEvent.Source

    if (
        source in (Source.SUCCESS_URL, Source.IPN)
        and val_id
        and posted_status in ("VALID", "VALIDATED")
    ):
        outcome = confirm_payment(payment.pk, val_id, source, remote_addr)
        _log(source, f"RESULT_{outcome.upper()}", payment=payment,
            payload=data, signature_ok=signature_ok, remote_addr=remote_addr)
    elif source == Source.FAIL_URL or posted_status == "FAILED":
        outcome = _close_attempt(payment, Payment.Status.FAILED,
                                "The gateway reported the payment as failed.")
        _log(source, f"RESULT_{outcome.upper()}", payment=payment,
            payload=data, signature_ok=signature_ok, remote_addr=remote_addr)
    elif source == Source.CANCEL_URL or posted_status in ("CANCELLED", "UNATTEMPTED"):
        outcome = _close_attempt(payment, Payment.Status.CANCELLED,
                                "The customer cancelled the payment.")
        _log(source, f"RESULT_{outcome.upper()}", payment=payment,
            payload=data, signature_ok=signature_ok, remote_addr=remote_addr)
    elif posted_status == "EXPIRED":
        outcome = _close_attempt(payment, Payment.Status.EXPIRED,
                                "The gateway session expired.")
        _log(source, f"RESULT_{outcome.upper()}", payment=payment,
            payload=data, signature_ok=signature_ok, remote_addr=remote_addr)
    else:
        outcome = INVALID if payment.status not in SETTLED else SUCCESS
        _log(source, "IGNORED", payment=payment, detail="unrecognised callback",
            payload=data, signature_ok=signature_ok, remote_addr=remote_addr)

    payment.refresh_from_db()

    return CallbackResult(outcome, payment)


# ----------------------------------------------------------------------
# reconciliation (recovering lost callbacks)
# ----------------------------------------------------------------------

def sync_payment(payment_id, source=PaymentEvent.Source.RECONCILE):
    """Ask the gateway what happened to a payment and apply it."""
    payment = Payment.objects.get(pk=payment_id)

    if payment.status in SETTLED:
        return SUCCESS

    try:
        attempts = gateways.get_gateway().query_transactions(payment.tran_id)
    except GatewayError as exc:
        _log(source, "GATEWAY_UNAVAILABLE", payment=payment, detail=str(exc))
        return PENDING

    for attempt in attempts:
        if attempt.is_paid and attempt.val_id:
            return confirm_payment(payment.pk, attempt.val_id, source)

    cutoff = timezone.now() - timedelta(
        minutes=settings.PAYMENT_ATTEMPT_EXPIRY_MINUTES
    )

    if payment.status == Payment.Status.INITIATED and payment.created_at < cutoff:
        outcome = _close_attempt(payment, Payment.Status.EXPIRED,
                                "Not paid within the allowed time.")
        _log(source, "EXPIRED", payment=payment)
        return outcome

    _log(source, "NOT_PAID_YET", payment=payment)

    return _outcome_for(Payment.objects.get(pk=payment.pk))


def reconcile(older_than_minutes=10, max_age_days=7):
    """Check unfinished payments and refunds; returns counts."""
    now = timezone.now()
    newest = now - timedelta(minutes=older_than_minutes)
    oldest = now - timedelta(days=max_age_days)

    counts = {"payments": 0, "refunds": 0, "settled": 0}

    candidates = Payment.objects.filter(
        status__in=(Payment.Status.INITIATED, Payment.Status.EXPIRED),
        created_at__lt=newest,
        created_at__gte=oldest,
    ).order_by("pk")

    for payment in candidates:
        counts["payments"] += 1

        if sync_payment(payment.pk) == SUCCESS:
            counts["settled"] += 1

    pending_refunds = Refund.objects.filter(
        status__in=(Refund.Status.INITIATED, Refund.Status.PROCESSING)
    ).order_by("pk")

    for refund in pending_refunds:
        counts["refunds"] += 1
        sync_refund(refund.pk)

    return counts


# ----------------------------------------------------------------------
# risk review
# ----------------------------------------------------------------------

def clear_review(payment_id, admin, note):
    note = (note or "").strip()

    if not note:
        raise ValidationError({"note": "A note is required to clear a review."})

    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)

        if not payment.review_required:
            raise ValidationError("This payment is not waiting for review.")

        payment.review_required = False
        payment.reviewed_by = admin
        payment.reviewed_at = timezone.now()
        payment.review_note = note[:255]
        payment.save()

    _log(PaymentEvent.Source.REVIEW, "REVIEW_CLEARED", payment=payment,
        detail=f"by {admin.username}: {note}")

    return payment


# ----------------------------------------------------------------------
# refunds
# ----------------------------------------------------------------------

def _new_refund_trans_id(payment):
    return f"RF{payment.pk}-{uuid.uuid4().hex[:14]}"


def request_refund(payment_id, reason, admin):
    """Refund the whole payment through the gateway."""
    reason = (reason or "").strip()

    if not reason:
        raise ValidationError({"reason": "A refund reason is required."})

    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)

        if payment.status not in (Payment.Status.SUCCEEDED, Payment.Status.DUPLICATE):
            raise ValidationError(
                "Only a paid payment can be refunded."
            )

        if not payment.bank_tran_id:
            raise ValidationError(
                "This payment has no gateway transaction reference yet."
            )

        if Refund.objects.filter(
            payment=payment,
            status__in=(Refund.Status.INITIATED, Refund.Status.PROCESSING,
                        Refund.Status.REFUNDED),
        ).exists():
            raise ValidationError("A refund for this payment already exists.")

        refund = Refund.objects.create(
            payment=payment,
            amount=payment.amount,
            reason=reason[:255],
            refund_trans_id=_new_refund_trans_id(payment),
            requested_by=admin,
        )

    _send_refund(refund.pk)

    return Refund.objects.get(pk=refund.pk)


def _send_refund(refund_id):
    """Send (or safely re-send) the refund request to the gateway."""
    refund = Refund.objects.select_related("payment").get(pk=refund_id)

    try:
        result = gateways.get_gateway().initiate_refund(
            bank_tran_id=refund.payment.bank_tran_id,
            amount=refund.amount,
            reason=refund.reason,
            refund_trans_id=refund.refund_trans_id,
            reference=refund.payment.tran_id,
        )
    except GatewayUnavailable as exc:
        # We cannot know whether it arrived. Keep INITIATED; re-sending the
        # same refund_trans_id later is safe.
        Refund.objects.filter(pk=refund.pk).update(
            error_reason="The gateway could not be reached; try again."
        )
        _log(PaymentEvent.Source.REFUND, "GATEWAY_UNAVAILABLE",
            payment=refund.payment, detail=str(exc))
        return

    except GatewayError as exc:
        Refund.objects.filter(pk=refund.pk).update(
            status=Refund.Status.FAILED, error_reason=str(exc)[:255]
        )
        _log(PaymentEvent.Source.REFUND, "REFUND_REJECTED",
            payment=refund.payment, detail=str(exc))
        return

    if result.status in ("success", "processing"):
        Refund.objects.filter(pk=refund.pk).update(
            status=Refund.Status.PROCESSING,
            refund_ref_id=result.refund_ref_id,
            error_reason="",
        )
        _log(PaymentEvent.Source.REFUND, "REFUND_ACCEPTED", payment=refund.payment)
    else:
        Refund.objects.filter(pk=refund.pk).update(
            status=Refund.Status.FAILED,
            error_reason=(result.error_reason or "The gateway rejected the refund.")[:255],
        )
        _log(PaymentEvent.Source.REFUND, "REFUND_REJECTED",
            payment=refund.payment, detail=result.error_reason)


def _complete_refund(refund_id):
    with transaction.atomic():
        refund = Refund.objects.select_for_update().get(pk=refund_id)

        if refund.status == Refund.Status.REFUNDED:
            return

        payment = Payment.objects.select_for_update().get(pk=refund.payment_id)
        counted = payment.status == Payment.Status.SUCCEEDED

        refund.status = Refund.Status.REFUNDED
        refund.completed_at = timezone.now()
        refund.error_reason = ""
        refund.save()

        payment.status = Payment.Status.REFUNDED
        payment.save()

        # Only the payment that was counted for the order changes it;
        # refunding a duplicate leaves the order paid.
        if counted:
            transition_payment_status(
                payment.order_id,
                PaymentStatus.REFUNDED,
                changed_by=refund.requested_by,
                note=refund.reason,
                via_gateway=True,
            )

    _log(PaymentEvent.Source.REFUND, "REFUNDED", payment=payment)


def sync_refund(refund_id):
    """Resend a refund the gateway never acknowledged, or poll its status."""
    refund = Refund.objects.get(pk=refund_id)

    if refund.status in (Refund.Status.REFUNDED, Refund.Status.FAILED):
        return Refund.objects.get(pk=refund_id)

    if not refund.refund_ref_id:
        _send_refund(refund.pk)
        return Refund.objects.get(pk=refund_id)

    try:
        result = gateways.get_gateway().refund_status(refund.refund_ref_id)
    except GatewayError as exc:
        _log(PaymentEvent.Source.REFUND, "GATEWAY_UNAVAILABLE",
            payment=refund.payment, detail=str(exc))
        return refund

    if result.status == "refunded":
        _complete_refund(refund.pk)
    elif result.status == "cancelled":
        Refund.objects.filter(pk=refund.pk).update(
            status=Refund.Status.FAILED,
            error_reason=(result.error_reason or "The refund was cancelled.")[:255],
        )
        _log(PaymentEvent.Source.REFUND, "REFUND_CANCELLED", payment=refund.payment)

    return Refund.objects.get(pk=refund_id)
