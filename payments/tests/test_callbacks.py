from decimal import Decimal
from unittest import mock

from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle

from orders.models import Order, OrderStatus, PaymentHistory
from orders.services import transition_order_status
from orders.tests.helpers import auth_client, make_admin, make_user
from payments import services
from payments.gateways.base import GatewayUnavailable, TransactionResult
from payments.models import Payment, PaymentEvent

from .fakes import PaymentTestCase, callback_data

SUCCESS = "/api/payments/sslcommerz/success/"
FAIL = "/api/payments/sslcommerz/fail/"
CANCEL = "/api/payments/sslcommerz/cancel/"
IPN = "/api/payments/sslcommerz/ipn/"
RESULT = "https://app.test/payment/result"


class CallbackCase(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.customer = make_user()
        self.order = self.online_order(self.customer, "1000.00")
        self.payment = self.started_payment(self.order)
        self.client = APIClient()

    def post(self, url, data=None, **kwargs):
        return self.client.post(url, data if data is not None else callback_data(self.payment), **kwargs)

    def reload(self):
        self.payment.refresh_from_db()
        self.order.refresh_from_db()

    def location(self, response):
        return response["Location"]

    def paid_history(self):
        return PaymentHistory.objects.filter(order=self.order, new_status="PAID").count()


class SuccessFlowTests(CallbackCase):

    def test_the_success_return_credits_the_order_after_verifying_with_the_gateway(self):
        self.gateway.pay(self.payment, risk_level=0)
        response = self.post(SUCCESS)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.location(response), f"{RESULT}?status=success&order={self.order.order_number}")
        self.reload()
        self.assertEqual(self.payment.status, "SUCCEEDED")
        self.assertEqual((self.payment.val_id, self.payment.bank_tran_id), ("VAL-1", "BANK-VAL-1"))
        self.assertEqual((self.payment.card_brand, self.payment.card_issuer, self.payment.risk_level), ("VISA", "Test Bank", 0))
        self.assertEqual(self.payment.store_amount, Decimal("998.00"))
        self.assertIsNotNone(self.payment.completed_at)
        self.assertFalse(self.payment.review_required)
        self.assertEqual(self.order.payment_status, "PAID")
        self.assertEqual(self.gateway.validate_calls, ["VAL-1"])
        entry = PaymentHistory.objects.filter(order=self.order).last()
        self.assertEqual((entry.previous_status, entry.new_status, entry.changed_by), ("UNPAID", "PAID", None))
        self.assertEqual(entry.note, f"Online payment {self.payment.tran_id}")

    def test_the_ipn_does_the_same(self):
        self.gateway.pay(self.payment)
        response = self.post(IPN)
        self.assertEqual((response.status_code, response.json()), (200, {"status": "ok"}))
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))

    def test_redirect_and_ipn_in_either_order_credit_the_order_once(self):
        self.gateway.pay(self.payment)
        for first, second in ((SUCCESS, IPN), (IPN, SUCCESS)):
            Payment.objects.filter(pk=self.payment.pk).update(status="INITIATED", val_id=None, bank_tran_id="")
            Order.objects.filter(pk=self.order.pk).update(payment_status="UNPAID")
            PaymentHistory.objects.filter(order=self.order, new_status="PAID").delete()
            self.gateway.validate_calls.clear()
            self.post(first); self.post(second)
            self.reload()
            self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"), (first, second))
            self.assertEqual(self.paid_history(), 1)
            self.assertEqual(self.gateway.validate_calls, ["VAL-1"])     # the second callback needs no gateway call

    def test_repeating_a_callback_changes_nothing(self):
        self.gateway.pay(self.payment)
        for _ in range(4):
            self.assertEqual(self.post(IPN).status_code, 200)
        self.assertEqual(self.paid_history(), 1)
        self.assertEqual(Payment.objects.count(), 1)

    def test_json_bodies_work_too(self):
        self.gateway.pay(self.payment)
        response = self.post(IPN, callback_data(self.payment), format="json")
        self.assertEqual(response.status_code, 200)
        self.reload()
        self.assertEqual(self.payment.status, "SUCCEEDED")

    def test_the_amount_in_the_callback_is_ignored_only_the_gateways_answer_counts(self):
        self.gateway.pay(self.payment)
        self.post(SUCCESS, callback_data(self.payment, amount="1.00", currency="USD"))
        self.reload()
        self.assertEqual((self.payment.status, self.payment.amount), ("SUCCEEDED", Decimal("1000.00")))

    def test_events_are_logged_without_secrets(self):
        self.gateway.pay(self.payment)
        self.post(SUCCESS, callback_data(self.payment, store_passwd="hunter2", password="x", card_no="425272XXXXXX3456"))
        events = list(PaymentEvent.objects.filter(payment=self.payment))
        self.assertTrue(any(e.outcome == "SUCCEEDED" for e in events))
        logged = [e for e in events if e.outcome.startswith("RESULT_")][0]     # the row that records the callback itself
        self.assertNotIn("store_passwd", logged.payload)
        self.assertNotIn("password", logged.payload)
        self.assertNotIn("hunter2", str(PaymentEvent.objects.values_list("payload", flat=True)))
        self.assertEqual(logged.payload["tran_id"], self.payment.tran_id)

    def test_logged_payloads_are_bounded(self):
        data = {f"field{i}": "x" * 5000 for i in range(200)}
        data["tran_id"] = self.payment.tran_id
        self.post(FAIL, data)
        payload = PaymentEvent.objects.filter(source="FAIL_URL").first().payload
        self.assertLessEqual(len(payload), 80)
        self.assertTrue(all(len(v) <= 300 for v in payload.values()))


class NothingFromTheBrowserIsTrustedTests(CallbackCase):

    def assertNotPaid(self, status="FAILED"):
        self.reload()
        self.assertEqual(self.payment.status, status)
        self.assertEqual(self.order.payment_status, "UNPAID")
        self.assertEqual(self.paid_history(), 0)

    def test_a_forged_success_the_gateway_does_not_know_is_rejected(self):
        response = self.post(SUCCESS, callback_data(self.payment, val_id="FORGED-1"))
        self.assertEqual(self.location(response), f"{RESULT}?status=failed&order={self.order.order_number}")
        self.assertNotPaid()
        self.assertEqual(self.gateway.validate_calls, ["FORGED-1"])

    def test_a_real_validation_id_for_a_different_transaction_is_rejected(self):
        other = self.started_payment(self.online_order(make_user(), "1000.00"))
        self.gateway.pay(other, val_id="OTHERS-VAL")
        self.post(SUCCESS, callback_data(self.payment, val_id="OTHERS-VAL"))
        self.assertNotPaid()
        other.refresh_from_db()
        self.assertEqual(other.status, "INITIATED")            # nobody was credited

    def test_each_mismatch_is_rejected_and_flagged(self):
        cases = {
            "amount": dict(amount=Decimal("999.00"), currency_amount=Decimal("999.00")),
            "currency": dict(currency="USD"),
            "currency type": dict(currency_type="USD"),
            "currency amount": dict(currency_amount=Decimal("1.00")),
            "missing amount": dict(amount=None),
            "transaction id": dict(tran_id="SOMEONE-ELSES"),
            "validation id": dict(val_id="DIFFERENT"),
        }
        for label, overrides in cases.items():
            Payment.objects.filter(pk=self.payment.pk).update(status="INITIATED", review_required=False, failure_reason="")
            self.gateway.pay(self.payment, **overrides)
            self.post(SUCCESS)
            self.reload()
            self.assertEqual(self.payment.status, "FAILED", label)
            self.assertTrue(self.payment.review_required, label)        # money may have moved: a human must look
            self.assertEqual(self.order.payment_status, "UNPAID", label)
            self.assertTrue(self.payment.failure_reason, label)

    def test_the_gateway_saying_invalid_or_failed_is_not_a_payment(self):
        for status in ("INVALID_TRANSACTION", "FAILED", "PENDING", ""):
            Payment.objects.filter(pk=self.payment.pk).update(status="INITIATED")
            self.gateway.pay(self.payment, status=status)
            self.post(SUCCESS)
            self.reload()
            self.assertEqual(self.payment.status, "FAILED", status)
            self.assertFalse(self.payment.review_required, status)      # not suspicious: it just isn't paid
            self.assertEqual(self.order.payment_status, "UNPAID", status)

    def test_a_callback_that_does_not_claim_success_never_reaches_the_gateway(self):
        self.gateway.pay(self.payment)
        self.post(SUCCESS, callback_data(self.payment, status="FAILED"))           # claims failure but carries a val_id
        self.post(SUCCESS, {"tran_id": self.payment.tran_id, "status": "VALID"})   # claims success without a val_id
        self.post(IPN, {"tran_id": self.payment.tran_id})
        self.assertEqual(self.gateway.validate_calls, [])
        self.reload()
        self.assertEqual(self.order.payment_status, "UNPAID")

    def test_an_unknown_transaction_changes_nothing_and_redirects_without_an_order(self):
        count = PaymentEvent.objects.count()
        response = self.post(SUCCESS, callback_data(self.payment, tran_id="DC999-nonexistent"))
        self.assertEqual(self.location(response), f"{RESULT}?status=invalid")
        self.assertEqual(self.gateway.validate_calls, [])
        self.assertEqual(PaymentEvent.objects.count(), count + 1)
        self.assertEqual(PaymentEvent.objects.last().outcome, "UNKNOWN_TRANSACTION")
        self.assertEqual(self.post(IPN, {}).status_code, 200)
        self.assertEqual(self.post(SUCCESS, {"tran_id": "x" * 5000}).status_code, 302)

    def test_a_reused_validation_id_cannot_credit_a_second_payment(self):
        self.gateway.pay(self.payment, val_id="VAL-REUSED")
        self.post(IPN, callback_data(self.payment, val_id="VAL-REUSED"))
        other = self.started_payment(self.online_order(make_user(), "1000.00"))
        # Even if a (misbehaving) gateway attached the same validation id to a second transaction:
        self.gateway.validations["VAL-REUSED"] = TransactionResult(
            status="VALID", tran_id=other.tran_id, val_id="VAL-REUSED", amount=other.amount, currency="BDT",
            currency_type="BDT", currency_amount=other.amount, bank_tran_id="B2")
        self.post(IPN, callback_data(other, val_id="VAL-REUSED"))
        other.refresh_from_db()
        self.assertEqual(other.status, "INITIATED")
        self.assertIsNone(other.val_id)
        self.assertTrue(PaymentEvent.objects.filter(outcome="REPLAY_REJECTED").exists())

    def test_the_signature_is_advisory_it_never_decides(self):
        self.gateway.pay(self.payment)
        self.gateway.signature = False                                  # even a bad signature...
        self.post(SUCCESS)
        self.reload()
        self.assertEqual(self.payment.status, "SUCCEEDED")              # ...does not override the gateway's own validation
        event = PaymentEvent.objects.filter(source="SUCCESS_URL", outcome__startswith="RESULT_").first()
        self.assertIs(event.signature_ok, False)
        self.gateway.signature = True
        Payment.objects.filter(pk=self.payment.pk).update(status="INITIATED", val_id=None)
        self.post(IPN)
        self.assertIs(PaymentEvent.objects.filter(source="IPN", outcome__startswith="RESULT_").first().signature_ok, True)

    def test_the_redirect_target_is_fixed_and_cannot_be_steered(self):
        self.gateway.pay(self.payment)
        response = self.post(SUCCESS, callback_data(self.payment, next="https://evil.example.com", redirect="//evil.com",
                                                    success_url="https://evil.example.com"))
        self.assertTrue(self.location(response).startswith(RESULT + "?"))
        self.assertNotIn("evil", self.location(response))


class GatewayOutageTests(CallbackCase):

    def test_an_outage_leaves_the_payment_pending_and_the_ipn_asks_for_a_retry(self):
        self.gateway.validations["VAL-1"] = GatewayUnavailable("down")
        response = self.post(SUCCESS)
        self.assertEqual(self.location(response), f"{RESULT}?status=pending&order={self.order.order_number}")
        ipn = self.post(IPN)
        self.assertEqual((ipn.status_code, ipn.json()), (503, {"status": "retry"}))
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("INITIATED", "UNPAID"))
        self.assertTrue(PaymentEvent.objects.filter(outcome="GATEWAY_UNAVAILABLE").exists())

    def test_the_retry_succeeds_once_the_gateway_is_back(self):
        self.gateway.validations["VAL-1"] = GatewayUnavailable("down")
        self.post(IPN)
        self.gateway.pay(self.payment)
        self.assertEqual(self.post(IPN).status_code, 200)
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))


class FailCancelTests(CallbackCase):

    def test_fail_and_cancel_returns(self):
        response = self.post(FAIL, {"tran_id": self.payment.tran_id, "status": "FAILED"})
        self.assertEqual(self.location(response), f"{RESULT}?status=failed&order={self.order.order_number}")
        self.reload()
        self.assertEqual(self.payment.status, "FAILED")
        Payment.objects.filter(pk=self.payment.pk).update(status="INITIATED")
        response = self.post(CANCEL, {"tran_id": self.payment.tran_id})
        self.assertEqual(self.location(response), f"{RESULT}?status=cancelled&order={self.order.order_number}")
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("CANCELLED", "UNPAID"))

    def test_ipn_status_values_map_to_outcomes(self):
        for posted, expected in (("FAILED", "FAILED"), ("CANCELLED", "CANCELLED"), ("UNATTEMPTED", "CANCELLED"), ("EXPIRED", "EXPIRED")):
            Payment.objects.filter(pk=self.payment.pk).update(status="INITIATED")
            self.post(IPN, {"tran_id": self.payment.tran_id, "status": posted})
            self.payment.refresh_from_db()
            self.assertEqual(self.payment.status, expected, posted)

    def test_a_fail_or_cancel_signal_can_never_undo_a_paid_payment(self):
        self.gateway.pay(self.payment)
        self.post(IPN)
        for url in (FAIL, CANCEL):
            response = self.post(url, {"tran_id": self.payment.tran_id, "status": "FAILED"})
            self.assertIn("status=success", self.location(response))
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))

    def test_a_forged_fail_signal_cannot_stop_a_genuine_payment_arriving_later(self):
        self.post(FAIL, {"tran_id": self.payment.tran_id})                  # anyone could send this
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).status, "FAILED")
        self.gateway.pay(self.payment)
        self.post(IPN)                                                       # the real, verified payment
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))


class AwkwardOrderingTests(CallbackCase):

    def test_a_late_payment_on_an_expired_or_superseded_attempt_is_honoured(self):
        self.gateway.pay(self.payment)
        newer, _ = services.initiate_payment(self.customer, self.order.pk)        # supersedes the first attempt
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).status, "EXPIRED")
        self.post(IPN)                                                            # the customer paid in the old tab
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))

    def test_paying_twice_records_the_second_as_a_duplicate_to_refund(self):
        self.gateway.pay(self.payment, val_id="VAL-A")
        self.post(IPN, callback_data(self.payment, val_id="VAL-A"))
        second = Payment.objects.create(order=self.order, tran_id="DC-SECOND-ATTEMPT", amount=self.order.total_amount,
                                        status="EXPIRED")
        self.gateway.pay(second, val_id="VAL-B")
        self.post(IPN, callback_data(second, val_id="VAL-B"))
        second.refresh_from_db()
        self.reload()
        self.assertEqual(second.status, "DUPLICATE")
        self.assertEqual(second.bank_tran_id, "BANK-VAL-B")                       # kept, so it can be refunded
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))
        self.assertEqual(self.paid_history(), 1)                                  # the order was credited once
        self.assertTrue(PaymentEvent.objects.filter(payment=second, detail__contains="refund needed").exists())

    def test_the_database_itself_refuses_two_succeeded_payments_for_one_order(self):
        from django.db import IntegrityError, transaction
        Payment.objects.filter(pk=self.payment.pk).update(status="SUCCEEDED")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Payment.objects.create(order=self.order, tran_id="DC-X", amount=Decimal("1.00"), status="SUCCEEDED")

    def test_a_payment_arriving_after_the_order_was_cancelled_is_recorded_so_it_can_be_refunded(self):
        admin = make_admin()
        transition_order_status(self.order.pk, "CANCELLED", admin, "customer called")
        self.gateway.pay(self.payment)
        self.post(IPN)
        self.reload()
        self.assertEqual((self.order.status, self.order.payment_status, self.payment.status), ("CANCELLED", "PAID", "SUCCEEDED"))


class RiskyPaymentTests(CallbackCase):

    def test_a_risky_payment_is_accepted_but_holds_the_order_for_review(self):
        admin = make_admin()
        self.gateway.pay(self.payment, risk_level=1, risk_title="Risky")
        self.post(IPN)
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))
        self.assertTrue(self.payment.review_required)
        self.assertEqual((self.payment.risk_level, self.payment.risk_title), (1, "Risky"))
        client = auth_client(admin)
        response = client.patch(f"/api/orders/admin/{self.order.pk}/status/", {"status": "CONFIRMED"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("risky", str(response.json()["status"]).lower())
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "PENDING")

    def test_confirming_works_after_an_admin_clears_the_review(self):
        admin = make_admin()
        self.gateway.pay(self.payment, risk_level=1)
        self.post(IPN)
        services.clear_review(self.payment.pk, admin, "Called the customer; genuine.")
        response = auth_client(admin).patch(f"/api/orders/admin/{self.order.pk}/status/", {"status": "CONFIRMED"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)

    def test_safe_payments_and_unpaid_online_orders_confirm_normally(self):
        admin = make_admin()
        self.assertEqual(auth_client(admin).patch(f"/api/orders/admin/{self.order.pk}/status/", {"status": "CONFIRMED"},
                                                  format="json").status_code, 200)          # unpaid online order: no payment needed to confirm


class HttpSurfaceTests(CallbackCase):

    def test_get_requests_are_not_accepted(self):
        for url in (SUCCESS, FAIL, CANCEL, IPN):
            self.assertEqual(self.client.get(url, callback_data(self.payment)).status_code, 405, url)
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).status, "INITIATED")

    def test_no_login_is_needed_and_bad_credentials_do_not_matter(self):
        self.gateway.pay(self.payment)
        self.client.credentials(HTTP_AUTHORIZATION="Token garbage")
        self.assertEqual(self.post(IPN).status_code, 200)

    def test_malformed_bodies_never_cause_a_server_error(self):
        for body in ([1, 2], "text", None, {"tran_id": ["a"]}, {"tran_id": {"x": 1}}, {"tran_id": None, "status": None}):
            for url in (SUCCESS, FAIL, CANCEL, IPN):
                response = self.client.post(url, body, format="json")
                self.assertIn(response.status_code, (200, 302), (url, body))

    def test_callbacks_are_rate_limited_per_ip(self):
        rates = {"anon": "1000/min", "user": "1000/min", "login": "1000/min", "login_user": "1000/min",
                 "register": "1000/min", "payment_initiate": "1000/min", "payment_callback": "2/min"}
        with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", rates):
            codes = [self.client.post(IPN, {}, REMOTE_ADDR="10.9.9.9").status_code for _ in range(4)]
            other_ip = self.client.post(IPN, {}, REMOTE_ADDR="10.9.9.10").status_code
        self.assertEqual(codes, [200, 200, 429, 429])
        self.assertEqual(other_ip, 200)