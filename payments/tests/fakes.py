"""A fake payment gateway and a base test case for the payments app."""
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, TransactionTestCase, override_settings

from orders.tests.helpers import make_product, make_user, place_order
from payments.gateways.base import (
    GatewayError, GatewayUnavailable, RefundResult, RefundStatusResult,
    SessionResult, TransactionResult,
)
from payments.models import Payment

PAYMENT_SETTINGS = dict(
    PAYMENTS_ENABLED=True,
    SSLCOMMERZ_STORE_ID="teststore",
    SSLCOMMERZ_STORE_PASSWORD="test-secret-password",
    SSLCOMMERZ_SANDBOX=True,
    PAYMENT_PUBLIC_BASE_URL="https://shop.test",
    PAYMENT_FRONTEND_RESULT_URL="https://app.test/payment/result",
    PAYMENT_ATTEMPT_EXPIRY_MINUTES=60,
)


class FakeGateway:
    """Stands in for SSLCommerz. Configure it, then inspect what was called."""

    def __init__(self):
        self.session_requests = []
        self.session_error = None
        self.validations = {}          # val_id -> TransactionResult | Exception
        self.validate_calls = []
        self.query_results = {}        # tran_id -> list[TransactionResult] | Exception
        self.refund_calls = []
        self.refund_result = RefundResult("success", "REFREF1")
        self.refund_error = None
        self.refund_statuses = {}      # refund_ref_id -> RefundStatusResult | Exception
        self.refund_status_calls = []
        self.signature = None

    # --- gateway interface -------------------------------------------------

    def create_session(self, request):
        if self.session_error:
            raise self.session_error

        self.session_requests.append(request)

        return SessionResult(
            session_key=f"SK-{request.tran_id}",
            redirect_url=f"https://sandbox.sslcommerz.com/gwprocess/v4/gw.php?Q=PAY&SESSIONKEY=SK-{request.tran_id}",
        )

    def validate_payment(self, val_id):
        self.validate_calls.append(val_id)
        outcome = self.validations.get(
            val_id, TransactionResult(status="INVALID_TRANSACTION")
        )

        if isinstance(outcome, Exception):
            raise outcome

        return outcome

    def query_transactions(self, tran_id):
        outcome = self.query_results.get(tran_id, [])

        if isinstance(outcome, Exception):
            raise outcome

        return outcome

    def initiate_refund(self, **kwargs):
        self.refund_calls.append(kwargs)

        if self.refund_error:
            raise self.refund_error

        return self.refund_result

    def refund_status(self, refund_ref_id):
        self.refund_status_calls.append(refund_ref_id)
        outcome = self.refund_statuses.get(
            refund_ref_id, RefundStatusResult("processing")
        )

        if isinstance(outcome, Exception):
            raise outcome

        return outcome

    def signature_matches(self, data):
        return self.signature

    # --- helpers for tests -------------------------------------------------

    def pay(self, payment, val_id="VAL-1", **overrides):
        """Make the gateway report this payment as genuinely paid."""
        fields = dict(
            status="VALID",
            tran_id=payment.tran_id,
            val_id=val_id,
            amount=payment.amount,
            currency="BDT",
            currency_type="BDT",
            currency_amount=payment.amount,
            bank_tran_id=f"BANK-{val_id}",
            store_amount=payment.amount - Decimal("2.00"),
            card_type="VISA-Dutch Bangla",
            card_brand="VISA",
            card_issuer="Test Bank",
            risk_level=0,
            risk_title="Safe",
        )
        fields.update(overrides)
        self.validations[val_id] = TransactionResult(**fields)

        return val_id


def callback_data(payment, val_id="VAL-1", status="VALID", **extra):
    """What the gateway's POST to our callback URLs looks like."""
    data = {
        "status": status,
        "tran_id": payment.tran_id,
        "val_id": val_id,
        "amount": str(payment.amount),
        "currency": "BDT",
        "bank_tran_id": f"BANK-{val_id}",
        "card_type": "VISA-Dutch Bangla",
        "risk_level": "0",
    }
    data.update(extra)

    return data


class PaymentCaseMixin:
    """Switches payments on, installs a FakeGateway and clears throttles."""

    def setUpPayments(self):
        cache.clear()
        self.addCleanup(cache.clear)

        override = override_settings(**PAYMENT_SETTINGS)
        override.enable()
        self.addCleanup(override.disable)

        self.gateway = FakeGateway()
        patcher = mock.patch("payments.gateways.get_gateway", return_value=self.gateway)
        patcher.start()
        self.addCleanup(patcher.stop)

    def online_order(self, user=None, total="1000.00"):
        price = Decimal(total) / 2
        product = make_product(price=str(price), stock="100")

        return place_order(user or make_user(), [(product, 2)], payment_method="ONLINE")

    def started_payment(self, order=None, user=None):
        """An INITIATED payment created through the real service."""
        from payments import services

        order = order or self.online_order(user)
        payment, _ = services.initiate_payment(order.user, order.pk)

        return payment


class PaymentTestCase(PaymentCaseMixin, TestCase):
    def setUp(self):
        self.setUpPayments()


class PaymentTransactionTestCase(PaymentCaseMixin, TransactionTestCase):
    def setUp(self):
        self.setUpPayments()