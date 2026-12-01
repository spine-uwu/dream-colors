from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from orders.tests.helpers import auth_client, make_admin, make_user
from payments import services
from payments.gateways.base import GatewayUnavailable, RefundStatusResult, TransactionResult
from payments.models import Payment, PaymentEvent, Refund

from .fakes import PaymentTestCase, callback_data


class ReconcileCase(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.order = self.online_order(make_user(), "1000.00")
        self.payment = self.started_payment(self.order)

    def age(self, minutes=0, days=0, payment=None):
        payment = payment or self.payment
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(minutes=minutes, days=days))

    def run_command(self, *args):
        out = StringIO()
        call_command("reconcile_payments", *args, stdout=out)
        return out.getvalue()

    def paid_at_gateway(self, payment=None, val_id="VAL-LOST"):
        payment = payment or self.payment
        self.gateway.pay(payment, val_id=val_id)
        self.gateway.query_results[payment.tran_id] = [
            TransactionResult(status="FAILED", tran_id=payment.tran_id),
            TransactionResult(status="VALID", tran_id=payment.tran_id, val_id=val_id, amount=payment.amount),
        ]

    def reload(self):
        self.payment.refresh_from_db(); self.order.refresh_from_db()


class ReconcilePaymentTests(ReconcileCase):

    def test_a_payment_whose_callbacks_never_arrived_is_recovered(self):
        self.paid_at_gateway()
        self.age(minutes=30)
        output = self.run_command()
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))
        self.assertEqual(self.payment.val_id, "VAL-LOST")
        self.assertIn("1 payment(s)", output)
        self.assertIn("1 settled", output)

    def test_fresh_attempts_are_left_alone(self):
        self.paid_at_gateway()
        self.age(minutes=3)
        self.run_command()
        self.reload()
        self.assertEqual(self.payment.status, "INITIATED")
        self.assertEqual(self.gateway.validate_calls, [])

    def test_an_unpaid_attempt_older_than_the_limit_expires(self):
        self.age(minutes=61)
        self.run_command()
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("EXPIRED", "UNPAID"))
        self.assertTrue(PaymentEvent.objects.filter(outcome="EXPIRED").exists())

    def test_an_unpaid_attempt_inside_the_limit_keeps_waiting(self):
        self.age(minutes=30)
        self.run_command()
        self.reload()
        self.assertEqual(self.payment.status, "INITIATED")
        self.assertTrue(PaymentEvent.objects.filter(outcome="NOT_PAID_YET").exists())

    def test_the_expiry_time_is_configurable(self):
        self.age(minutes=20)
        with override_settings(PAYMENT_ATTEMPT_EXPIRY_MINUTES=15):
            self.run_command()
        self.reload()
        self.assertEqual(self.payment.status, "EXPIRED")

    def test_a_payment_made_after_the_attempt_expired_is_still_recovered(self):
        self.age(minutes=120)
        self.run_command()
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).status, "EXPIRED")
        self.paid_at_gateway()
        self.run_command()
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))

    def test_very_old_attempts_are_ignored(self):
        self.paid_at_gateway()
        self.age(days=8)
        self.run_command()
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).status, "INITIATED")
        self.assertEqual(self.gateway.validate_calls, [])

    def test_a_gateway_outage_is_survived_and_retried_next_time(self):
        self.age(minutes=30)
        self.gateway.query_results[self.payment.tran_id] = GatewayUnavailable("down")
        self.run_command()
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).status, "INITIATED")
        self.paid_at_gateway()
        self.run_command()
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).status, "SUCCEEDED")

    def test_running_it_repeatedly_is_harmless(self):
        self.paid_at_gateway()
        self.age(minutes=30)
        for _ in range(3):
            self.run_command()
        from orders.models import PaymentHistory
        self.assertEqual(PaymentHistory.objects.filter(order=self.order, new_status="PAID").count(), 1)

    def test_it_never_credits_what_the_gateway_does_not_confirm(self):
        self.age(minutes=30)
        self.gateway.query_results[self.payment.tran_id] = [TransactionResult(status="FAILED", tran_id=self.payment.tran_id)]
        self.run_command()
        self.reload()
        self.assertEqual(self.order.payment_status, "UNPAID")

    def test_it_does_nothing_when_payments_are_switched_off(self):
        self.paid_at_gateway()
        self.age(minutes=30)
        with override_settings(PAYMENTS_ENABLED=False):
            output = self.run_command()
        self.assertIn("not enabled", output)
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).status, "INITIATED")
        self.assertEqual(self.gateway.validate_calls, [])


class ReconcileRefundTests(ReconcileCase):

    def test_processing_refunds_are_checked_and_completed(self):
        self.paid_at_gateway()
        services.sync_payment(self.payment.pk)
        refund = services.request_refund(self.payment.pk, "Returned", make_admin())
        self.assertEqual(refund.status, "PROCESSING")
        self.gateway.refund_statuses[refund.refund_ref_id] = RefundStatusResult("refunded")
        output = self.run_command()
        self.assertIn("1 refund(s)", output)
        self.reload()
        self.assertEqual((self.payment.status, self.order.payment_status), ("REFUNDED", "REFUNDED"))

    def test_an_unacknowledged_refund_is_resent_with_the_same_id(self):
        from payments.gateways.base import GatewayUnavailable as Down
        self.paid_at_gateway()
        services.sync_payment(self.payment.pk)
        self.gateway.refund_error = Down("timeout")
        refund = services.request_refund(self.payment.pk, "Returned", make_admin())
        self.assertEqual(refund.status, "INITIATED")
        self.gateway.refund_error = None
        self.run_command()
        self.assertEqual(Refund.objects.get().status, "PROCESSING")
        ids = {call["refund_trans_id"] for call in self.gateway.refund_calls}
        self.assertEqual(len(ids), 1)


class AdminSyncEndpointTests(ReconcileCase):

    def test_an_admin_can_refresh_one_payment_right_now(self):
        self.paid_at_gateway()
        client = auth_client(make_admin())
        response = client.post(f"/api/admin/payments/{self.payment.pk}/sync/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "SUCCEEDED")
        self.assertTrue(PaymentEvent.objects.filter(source="ADMIN_SYNC").exists())
        self.assertEqual(client.post("/api/admin/payments/999999/sync/").status_code, 404)