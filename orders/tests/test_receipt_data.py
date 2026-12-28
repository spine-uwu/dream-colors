"""What a customer's order response must carry for the React app to print a
receipt: when it was paid and a payment reference, and nothing internal."""
import json
from datetime import datetime
from decimal import Decimal

from django.db import connection
from django.test.utils import CaptureQueriesContext

from orders.models import PaymentHistory
from orders.services import transition_order_status, transition_payment_status
from orders.tests.helpers import auth_client, make_admin, make_product, make_user, place_order
from payments import services as payment_services
from payments.gateways.base import RefundStatusResult
from payments.models import Payment
from payments.tests.fakes import PaymentTestCase, callback_data


class ReceiptDataTests(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.customer = make_user()
        self.client = auth_client(self.customer)

    def detail(self, order, client=None):
        response = (client or self.client).get(f"/api/orders/my/{order.pk}/")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def pay_online(self, order, val_id="VAL-1", **overrides):
        payment = self.started_payment(order)
        self.gateway.pay(payment, val_id=val_id, **overrides)
        payment_services.process_gateway_callback("IPN", callback_data(payment, val_id=val_id))
        payment.refresh_from_db()
        return payment

    def test_an_unpaid_order_has_no_payment_details_yet(self):
        for order in (place_order(self.customer), self.online_order(self.customer)):
            data = self.detail(order)
            self.assertEqual((data["paid_at"], data["payment_reference"]), (None, None))

    def test_a_cash_on_delivery_order_shows_when_it_was_marked_paid_but_has_no_reference(self):
        order = place_order(self.customer)
        for status in ("CONFIRMED", "PROCESSING", "SHIPPED", "DELIVERED"):
            transition_order_status(order.pk, status, self.admin)
        transition_payment_status(order.pk, "PAID", self.admin, "cash collected")
        data = self.detail(order)
        self.assertEqual(data["payment_status"], "PAID")
        self.assertIsNone(data["payment_reference"])
        history = PaymentHistory.objects.filter(order=order, new_status="PAID").get()
        from rest_framework import serializers
        self.assertEqual(data["paid_at"], serializers.DateTimeField().to_representation(history.created_at))

    def test_an_online_order_shows_the_paid_time_and_our_own_transaction_id(self):
        order = self.online_order(self.customer)
        payment = self.pay_online(order)
        data = self.detail(order)
        self.assertEqual(data["payment_reference"], payment.tran_id)
        self.assertIsNotNone(data["paid_at"])
        # Same format and time zone as created_at, so the frontend treats them alike.
        paid, created = (datetime.fromisoformat(data[k].replace("Z", "+00:00")) for k in ("paid_at", "created_at"))
        self.assertEqual(paid.utcoffset(), created.utcoffset())
        self.assertEqual(data["paid_at"][-1], data["created_at"][-1])
        self.assertLessEqual(created, paid)

    def test_no_gateway_or_card_details_reach_the_customer(self):
        order = self.online_order(self.customer)
        payment = self.pay_online(order, val_id="VAL-SECRET-1")
        text = json.dumps(self.detail(order))
        for private in (payment.bank_tran_id, "VAL-SECRET-1", "VISA", "Test Bank", payment.val_id, "risk"):
            self.assertNotIn(private, text)
        for key in ("bank_tran_id", "val_id", "card_type", "card_brand", "card_issuer", "store_amount", "risk_level"):
            self.assertNotIn(key, self.detail(order))

    def test_the_reference_is_the_payment_that_actually_settled_the_order(self):
        order = self.online_order(self.customer)
        abandoned = self.started_payment(order)
        payment_services.process_gateway_callback("CANCEL_URL", {"tran_id": abandoned.tran_id})
        self.assertEqual(self.detail(order)["payment_reference"], None)                  # nothing paid yet
        winner = self.pay_online(order, val_id="VAL-WIN")
        self.assertNotEqual(winner.tran_id, abandoned.tran_id)
        self.assertEqual(self.detail(order)["payment_reference"], winner.tran_id)

    def test_a_duplicate_payment_is_never_the_reference(self):
        order = self.online_order(self.customer)
        winner = self.pay_online(order, val_id="VAL-A")
        second = Payment.objects.create(order=order, tran_id="DC-DUPLICATE-ATTEMPT", amount=order.total_amount, status="EXPIRED")
        self.gateway.pay(second, val_id="VAL-B")
        payment_services.process_gateway_callback("IPN", callback_data(second, val_id="VAL-B"))
        second.refresh_from_db()
        self.assertEqual(second.status, "DUPLICATE")
        self.assertEqual(self.detail(order)["payment_reference"], winner.tran_id)

    def test_a_refunded_order_keeps_its_original_payment_details(self):
        order = self.online_order(self.customer)
        payment = self.pay_online(order)
        before = self.detail(order)
        refund = payment_services.request_refund(payment.pk, "Returned", self.admin)
        self.gateway.refund_statuses[refund.refund_ref_id] = RefundStatusResult("refunded")
        payment_services.sync_refund(refund.pk)
        after = self.detail(order)
        self.assertEqual(after["payment_status"], "REFUNDED")
        self.assertEqual((after["paid_at"], after["payment_reference"]), (before["paid_at"], before["payment_reference"]))
        self.assertEqual(after["payment_reference"], payment.tran_id)

    def test_a_receipt_never_claims_payment_the_order_itself_does_not_show(self):
        """Stray records (a corrected mistake, a manual fix) must not print 'paid'."""
        from orders.models import Order
        cash = place_order(self.customer)
        PaymentHistory.objects.create(order=cash, previous_status="UNPAID", new_status="PAID", changed_by=self.admin)
        stray = Payment.objects.create(order=cash, tran_id="DC-STRAY-PAYMENT", amount=cash.total_amount, status="SUCCEEDED")
        data = self.detail(cash)
        self.assertEqual((data["payment_status"], data["paid_at"], data["payment_reference"]), ("UNPAID", None, None))
        online = self.online_order(self.customer)
        self.pay_online(online)
        Order.objects.filter(pk=online.pk).update(payment_status="UNPAID")
        data = self.detail(online)
        self.assertEqual((data["paid_at"], data["payment_reference"]), (None, None))

    def test_a_cash_order_never_shows_an_online_payment_reference(self):
        order = place_order(self.customer)
        for status in ("CONFIRMED", "PROCESSING", "SHIPPED", "DELIVERED"):
            transition_order_status(order.pk, status, self.admin)
        transition_payment_status(order.pk, "PAID", self.admin, "cash collected")
        Payment.objects.create(order=order, tran_id="DC-STRAY-PAYMENT", amount=order.total_amount, status="SUCCEEDED")
        data = self.detail(order)
        self.assertEqual(data["payment_status"], "PAID")
        self.assertIsNotNone(data["paid_at"])
        self.assertIsNone(data["payment_reference"])                      # cash was paid in cash

    def test_the_cost_does_not_grow_with_the_number_of_items(self):
        def queries_for(item_count):
            lines = [(make_product(price="100.00", stock="50"), 1) for _ in range(item_count)]
            order = place_order(make_user(), lines)
            client = auth_client(order.user)
            with CaptureQueriesContext(connection) as queries:
                client.get(f"/api/orders/my/{order.pk}/")
            return len(queries)
        self.assertEqual(queries_for(1), queries_for(6))

    def test_only_the_owner_can_read_it_and_the_list_stays_lean(self):
        order = self.online_order(self.customer)
        self.pay_online(order)
        stranger = auth_client(make_user())
        self.assertEqual(stranger.get(f"/api/orders/my/{order.pk}/").status_code, 404)
        row = self.client.get("/api/orders/my/").json()["results"][0]
        self.assertNotIn("paid_at", row)
        self.assertNotIn("payment_reference", row)

    def test_everything_a_receipt_prints_is_in_the_response(self):
        order = place_order(self.customer, [(make_product(name="Red Saree", price="1500.00", stock="9"), 2)])
        data = self.detail(order)
        for field in ("order_number", "created_at", "status", "payment_method", "payment_status", "subtotal",
                      "delivery_charge", "discount_amount", "total_amount", "shipping_name", "shipping_phone",
                      "shipping_address_details", "shipping_city", "items"):
            self.assertIn(field, data)
        item = data["items"][0]
        self.assertEqual((item["product_name"], item["unit_price"], item["quantity"], item["unit"], item["subtotal"]),
                         ("Red Saree", "1500.00", "2.000", "PCS", "3000.00"))
        self.assertEqual(data["total_amount"], "3000.00")