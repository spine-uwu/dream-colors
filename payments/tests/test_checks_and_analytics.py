from decimal import Decimal

from django.test import SimpleTestCase, override_settings

from orders.models import Order
from orders.tests.helpers import auth_client, make_admin, make_user
from payments import services
from payments.checks import payment_configuration
from payments.models import Payment, Refund

from .fakes import PaymentTestCase, callback_data

PRODUCTION = dict(
    DEBUG=False, PAYMENTS_ENABLED=True, SSLCOMMERZ_STORE_ID="live-store", SSLCOMMERZ_STORE_PASSWORD="live-secret",
    SSLCOMMERZ_SANDBOX=False, PAYMENT_PUBLIC_BASE_URL="https://shop.example.com",
    PAYMENT_FRONTEND_RESULT_URL="https://app.example.com/payment/result",
)


def ids(problems):
    return sorted(p.id for p in problems)


class SystemCheckTests(SimpleTestCase):

    def test_nothing_is_checked_while_payments_are_off(self):
        with override_settings(PAYMENTS_ENABLED=False, SSLCOMMERZ_STORE_ID="", DEBUG=False):
            self.assertEqual(payment_configuration(None), [])

    def test_a_correct_production_configuration_is_clean(self):
        with override_settings(**PRODUCTION):
            self.assertEqual(payment_configuration(None), [])

    def test_missing_credentials_are_an_error(self):
        for field in ("SSLCOMMERZ_STORE_ID", "SSLCOMMERZ_STORE_PASSWORD"):
            with override_settings(**{**PRODUCTION, field: ""}):
                self.assertEqual(ids(payment_configuration(None)), ["payments.E001"], field)

    def test_the_sandbox_in_production_is_a_warning(self):
        with override_settings(**{**PRODUCTION, "SSLCOMMERZ_SANDBOX": True}):
            self.assertEqual(ids(payment_configuration(None)), ["payments.W001"])

    def test_non_https_urls_in_production_are_warnings(self):
        with override_settings(**{**PRODUCTION, "PAYMENT_PUBLIC_BASE_URL": "http://shop.example.com"}):
            self.assertEqual(ids(payment_configuration(None)), ["payments.W002"])
        with override_settings(**{**PRODUCTION, "PAYMENT_FRONTEND_RESULT_URL": "http://app.example.com/r"}):
            self.assertEqual(ids(payment_configuration(None)), ["payments.W002"])

    def test_development_may_use_the_sandbox_and_http(self):
        with override_settings(**{**PRODUCTION, "DEBUG": True, "SSLCOMMERZ_SANDBOX": True,
                                  "PAYMENT_PUBLIC_BASE_URL": "http://localhost:8000"}):
            self.assertEqual(payment_configuration(None), [])


class AnalyticsAttentionTests(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.client = auth_client(make_admin())

    def attention(self):
        return self.client.get("/api/admin/analytics/overview/").json()["attention"]

    def paid(self, val_id, **overrides):
        order = self.online_order(make_user(), "1000.00")
        payment = self.started_payment(order)
        self.gateway.pay(payment, val_id=val_id, **overrides)
        services.process_gateway_callback("IPN", callback_data(payment, val_id=val_id))
        payment.refresh_from_db()
        return payment

    def test_nothing_needs_attention_at_first(self):
        attention = self.attention()
        self.assertEqual((attention["payments_awaiting_review"], attention["payments_needing_refund"]), (0, 0))

    def test_risky_payments_await_review_until_cleared(self):
        risky = self.paid("V1", risk_level=1)
        self.paid("V2")
        self.assertEqual(self.attention()["payments_awaiting_review"], 1)
        services.clear_review(risky.pk, make_admin(), "checked")
        self.assertEqual(self.attention()["payments_awaiting_review"], 0)

    def test_money_the_store_must_give_back_is_counted_until_a_refund_is_underway(self):
        cancelled = self.paid("V1")
        Order.objects.filter(pk=cancelled.order_id).update(status="CANCELLED")
        duplicate = self.paid("V2")
        Payment.objects.filter(pk=duplicate.pk).update(status="DUPLICATE")
        self.paid("V3")                                                              # a normal paid order: nothing to refund
        self.assertEqual(self.attention()["payments_needing_refund"], 2)
        services.request_refund(cancelled.pk, "Order cancelled", make_admin())
        self.assertEqual(self.attention()["payments_needing_refund"], 1)
        services.request_refund(duplicate.pk, "Paid twice", make_admin())
        self.assertEqual(self.attention()["payments_needing_refund"], 0)

    def test_a_failed_refund_puts_the_payment_back_on_the_list(self):
        from payments.gateways.base import RefundResult
        cancelled = self.paid("V1")
        Order.objects.filter(pk=cancelled.order_id).update(status="CANCELLED")
        self.gateway.refund_result = RefundResult("failed", error_reason="rejected")
        services.request_refund(cancelled.pk, "Order cancelled", make_admin())
        self.assertEqual(Refund.objects.get().status, "FAILED")
        self.assertEqual(self.attention()["payments_needing_refund"], 1)