from decimal import Decimal

from django.db import IntegrityError, transaction
from rest_framework.test import APIClient

from orders.models import Order, PaymentHistory
from orders.tests.helpers import auth_client, make_admin, make_user
from payments import services
from payments.gateways.base import GatewayError, GatewayUnavailable, RefundResult, RefundStatusResult
from payments.models import Payment, PaymentEvent, Refund
from users.models import User

from .fakes import PaymentTestCase, callback_data


class RefundCase(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.admin_user = make_admin()
        self.admin = auth_client(self.admin_user)
        self.customer = make_user()
        self.order = self.online_order(self.customer, "1000.00")
        self.payment = self.paid(self.order)

    def paid(self, order, val_id="VAL-1", **overrides):
        payment = self.started_payment(order)
        self.gateway.pay(payment, val_id=val_id, **overrides)
        services.process_gateway_callback("IPN", callback_data(payment, val_id=val_id))
        payment.refresh_from_db()
        return payment

    def refund(self, payment=None, reason="Customer returned the dress", client=None, **extra):
        payment = payment or self.payment
        return (client or self.admin).post(f"/api/admin/payments/{payment.pk}/refund/", {"reason": reason, **extra}, format="json")

    def sync(self, refund_id, client=None):
        return (client or self.admin).post(f"/api/admin/refunds/{refund_id}/sync/")

    def sync_to(self, status):
        """Make the gateway report the (only) refund with this status, then refresh it."""
        refund = Refund.objects.get()
        self.gateway.refund_statuses[refund.refund_ref_id] = RefundStatusResult(status)
        return self.sync(refund.pk)


class RequestRefundTests(RefundCase):

    def test_a_full_refund_is_requested_through_the_gateway(self):
        response = self.refund()
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        self.assertEqual((data["status"], data["amount"], data["refund_ref_id"], data["requested_by_username"]),
                         ("PROCESSING", "1000.00", "REFREF1", self.admin_user.username))
        call = self.gateway.refund_calls[0]
        self.assertEqual((call["bank_tran_id"], call["amount"], call["reason"], call["reference"]),
                         ("BANK-VAL-1", Decimal("1000.00"), "Customer returned the dress", self.payment.tran_id))
        self.assertRegex(call["refund_trans_id"], r"^RF\d+-[0-9a-f]{14}$")
        self.assertLessEqual(len(call["refund_trans_id"]), 30)
        # Money has not come back yet: nothing is marked refunded until the gateway confirms.
        self.payment.refresh_from_db(); self.order.refresh_from_db()
        self.assertEqual((self.payment.status, self.order.payment_status), ("SUCCEEDED", "PAID"))

    def test_the_amount_is_always_the_whole_payment(self):
        self.refund(amount="1.00")
        self.assertEqual(self.gateway.refund_calls[0]["amount"], Decimal("1000.00"))
        self.assertEqual(Refund.objects.get().amount, Decimal("1000.00"))

    def test_a_reason_is_required(self):
        for reason in ("", "   ", None):
            self.assertEqual(self.refund(reason=reason).status_code, 400, reason)
        self.assertEqual(self.refund(reason="x" * 256).status_code, 400)
        self.assertEqual(self.admin.post(f"/api/admin/payments/{self.payment.pk}/refund/", {}, format="json").status_code, 400)
        self.assertFalse(Refund.objects.exists())
        self.assertEqual(self.gateway.refund_calls, [])

    def test_only_admins_can_refund(self):
        seller = auth_client(make_user(role=User.Role.SELLER))
        for client, expected in ((APIClient(), 401), (auth_client(self.customer), 403), (seller, 403)):
            self.assertEqual(self.refund(client=client).status_code, expected)
        su = User.objects.create_superuser("root", "root@example.com", "Root-Pass-48201")
        self.assertEqual(self.refund(client=auth_client(su)).status_code, 201)
        self.assertEqual(Refund.objects.count(), 1)

    def test_only_paid_payments_can_be_refunded(self):
        for status in ("INITIATED", "FAILED", "CANCELLED", "EXPIRED", "REFUNDED"):
            other = Payment.objects.create(order=self.order, tran_id=f"DC-{status}", amount=Decimal("5.00"), status=status, bank_tran_id="B")
            self.assertEqual(self.refund(other).status_code, 400, status)
        self.assertEqual(self.refund(Payment(pk=999999)).status_code, 404)
        self.assertEqual(self.gateway.refund_calls, [])

    def test_a_payment_without_a_gateway_reference_cannot_be_refunded(self):
        Payment.objects.filter(pk=self.payment.pk).update(bank_tran_id="")
        self.assertEqual(self.refund().status_code, 400)

    def test_a_payment_cannot_be_refunded_twice(self):
        self.assertEqual(self.refund().status_code, 201)
        self.assertEqual(self.refund().status_code, 400)                       # while processing
        self.sync_to("refunded")
        self.assertEqual(self.refund().status_code, 400)                       # and after it is refunded
        self.assertEqual(Refund.objects.count(), 1)
        self.assertEqual(len(self.gateway.refund_calls), 1)

    def test_the_database_refuses_two_live_refunds_for_one_payment(self):
        Refund.objects.create(payment=self.payment, amount=Decimal("1.00"), reason="a", refund_trans_id="RF-A", status="PROCESSING")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Refund.objects.create(payment=self.payment, amount=Decimal("1.00"), reason="b", refund_trans_id="RF-B", status="INITIATED")
        Refund.objects.filter(refund_trans_id="RF-A").update(status="FAILED")
        Refund.objects.create(payment=self.payment, amount=Decimal("1.00"), reason="b", refund_trans_id="RF-B", status="INITIATED")


class RefundLifecycleTests(RefundCase):

    def test_confirmation_marks_the_payment_and_the_order_refunded(self):
        self.refund(reason="Item returned")
        response = self.sync_to("refunded")
        self.assertEqual(response.json()["status"], "REFUNDED")
        self.payment.refresh_from_db(); self.order.refresh_from_db()
        self.assertEqual((self.payment.status, self.order.payment_status), ("REFUNDED", "REFUNDED"))
        entry = PaymentHistory.objects.filter(order=self.order).last()
        self.assertEqual((entry.previous_status, entry.new_status, entry.note, entry.changed_by),
                         ("PAID", "REFUNDED", "Item returned", self.admin_user))
        self.assertIsNotNone(Refund.objects.get().completed_at)
        self.assertTrue(PaymentEvent.objects.filter(outcome="REFUNDED").exists())

    def test_still_processing_changes_nothing(self):
        self.refund()
        response = self.sync_to("processing")
        self.assertEqual(response.json()["status"], "PROCESSING")
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "PAID")

    def test_a_cancelled_refund_fails_and_can_be_requested_again(self):
        self.refund()
        self.gateway.refund_statuses["REFREF1"] = RefundStatusResult("cancelled", "Bank rejected")
        response = self.sync(Refund.objects.get().pk)
        self.assertEqual((response.json()["status"], response.json()["error_reason"]), ("FAILED", "Bank rejected"))
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, "PAID")
        self.gateway.refund_result = RefundResult("success", "REFREF2")
        self.assertEqual(self.refund().status_code, 201)
        self.assertEqual(Refund.objects.filter(status="PROCESSING").count(), 1)

    def test_syncing_a_finished_refund_is_harmless(self):
        self.refund(); self.sync_to("refunded")
        before = len(self.gateway.refund_status_calls)
        self.assertEqual(self.sync(Refund.objects.get().pk).json()["status"], "REFUNDED")
        self.assertEqual(len(self.gateway.refund_status_calls), before)
        self.assertEqual(PaymentHistory.objects.filter(order=self.order, new_status="REFUNDED").count(), 1)

    def test_a_gateway_outage_while_polling_changes_nothing(self):
        self.refund()
        self.gateway.refund_statuses["REFREF1"] = GatewayUnavailable("down")
        self.assertEqual(self.sync(Refund.objects.get().pk).json()["status"], "PROCESSING")


class GatewayProblemTests(RefundCase):

    def test_if_the_gateway_cannot_be_reached_the_refund_waits_and_is_resent_with_the_same_id(self):
        self.gateway.refund_error = GatewayUnavailable("timeout")
        response = self.refund()
        self.assertEqual((response.status_code, response.json()["status"]), (201, "INITIATED"))
        self.assertIn("try again", response.json()["error_reason"])
        self.gateway.refund_error = None
        response = self.sync(Refund.objects.get().pk)
        self.assertEqual((response.json()["status"], response.json()["refund_ref_id"]), ("PROCESSING", "REFREF1"))
        first, second = self.gateway.refund_calls
        self.assertEqual(first["refund_trans_id"], second["refund_trans_id"])      # safe to repeat: no double refund

    def test_a_rejected_refund_fails_and_can_be_retried_as_a_new_request(self):
        self.gateway.refund_error = GatewayError("The gateway did not accept the refund request: INVALID_REQUEST")
        response = self.refund()
        self.assertEqual(response.json()["status"], "FAILED")
        self.assertIn("INVALID_REQUEST", response.json()["error_reason"])
        self.gateway.refund_error = None
        self.assertEqual(self.refund().json()["status"], "PROCESSING")
        self.assertEqual(Refund.objects.count(), 2)
        first, second = self.gateway.refund_calls
        self.assertNotEqual(first["refund_trans_id"], second["refund_trans_id"])    # a new request is a new refund

    def test_a_gateway_failed_status_is_recorded_with_its_reason(self):
        self.gateway.refund_result = RefundResult("failed", error_reason="Refund amount exceeds balance")
        response = self.refund()
        self.assertEqual((response.json()["status"], response.json()["error_reason"]), ("FAILED", "Refund amount exceeds balance"))


class DuplicateAndManualRulesTests(RefundCase):

    def test_refunding_a_duplicate_payment_leaves_the_order_paid(self):
        second = Payment.objects.create(order=self.order, tran_id="DC-DUP", amount=self.order.total_amount, status="EXPIRED")
        self.gateway.pay(second, val_id="VAL-2")
        services.process_gateway_callback("IPN", callback_data(second, val_id="VAL-2"))
        second.refresh_from_db()
        self.assertEqual(second.status, "DUPLICATE")
        self.assertEqual(self.refund(second).status_code, 201)
        refund = Refund.objects.get(payment=second)
        self.gateway.refund_statuses[refund.refund_ref_id] = RefundStatusResult("refunded")
        self.sync(refund.pk)
        second.refresh_from_db(); self.payment.refresh_from_db(); self.order.refresh_from_db()
        self.assertEqual((second.status, self.payment.status, self.order.payment_status), ("REFUNDED", "SUCCEEDED", "PAID"))

    def test_admins_cannot_mark_an_online_payment_paid_or_refunded_by_hand(self):
        unpaid = self.online_order(make_user(), "500.00")
        for order, target in ((unpaid, "PAID"), (self.order, "REFUNDED")):
            response = self.admin.patch(f"/api/orders/admin/{order.pk}/payment/",
                                        {"payment_status": target, "note": "manual"}, format="json")
            self.assertEqual(response.status_code, 400, target)
            self.assertIn("payment gateway", str(response.json()))
        unpaid.refresh_from_db(); self.order.refresh_from_db()
        self.assertEqual((unpaid.payment_status, self.order.payment_status), ("UNPAID", "PAID"))

    def test_cash_on_delivery_payments_are_still_handled_by_hand(self):
        from orders.tests.helpers import place_order
        from orders.services import transition_order_status
        cod = place_order(make_user())
        for status in ("CONFIRMED", "PROCESSING", "SHIPPED", "DELIVERED"):
            transition_order_status(cod.pk, status, self.admin_user)
        response = self.admin.patch(f"/api/orders/admin/{cod.pk}/payment/", {"payment_status": "PAID"}, format="json")
        self.assertEqual(response.status_code, 200)