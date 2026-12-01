from decimal import Decimal
from unittest import mock

from django.test import override_settings
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle

from orders.models import Order, OrderStatus, PaymentStatus
from orders.tests.helpers import (
    add_to_cart, auth_client, make_address, make_admin, make_product, make_user,
)
from payments.gateways.base import GatewayError, GatewayUnavailable
from payments.models import Payment, PaymentEvent

from .fakes import PaymentTestCase

URL = "/api/payments/initiate/"


class InitiatePaymentTests(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.customer = make_user(first_name="Nadia", last_name="Rahman")
        self.order = self.online_order(self.customer, "1000.00")
        self.client = auth_client(self.customer)

    def start(self, order=None, client=None):
        return (client or self.client).post(URL, {"order_id": (order or self.order).pk}, format="json")

    def test_starts_a_payment_and_returns_the_gateway_page(self):
        response = self.start()
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        payment = Payment.objects.get()
        self.assertEqual((payment.status, payment.amount, payment.currency), ("INITIATED", Decimal("1000.00"), "BDT"))
        self.assertEqual((data["payment_id"], data["tran_id"], data["status"], data["amount"]),
                         (payment.pk, payment.tran_id, "INITIATED", "1000.00"))
        self.assertTrue(data["redirect_url"].startswith("https://sandbox.sslcommerz.com/"))
        self.assertTrue(payment.tran_id.startswith(f"DC{self.order.pk}-"))
        self.assertLessEqual(len(payment.tran_id), 30)
        self.assertEqual(payment.session_key, f"SK-{payment.tran_id}")
        self.assertEqual(payment.initiated_by, self.customer)

    def test_the_gateway_gets_the_orders_own_data_and_our_callback_urls(self):
        self.start()
        request = self.gateway.session_requests[0]
        self.assertEqual(request.amount, Decimal("1000.00"))
        self.assertEqual((request.currency, request.reference_a), ("BDT", self.order.order_number))
        self.assertEqual((request.customer_email, request.customer_phone), (self.customer.email, "01712345678"))
        self.assertEqual((request.city, request.address), ("Dhaka", "House 1, Road 2"))
        self.assertEqual(request.num_items, 1)
        self.assertEqual(request.success_url, "https://shop.test/api/payments/sslcommerz/success/")
        self.assertEqual(request.fail_url, "https://shop.test/api/payments/sslcommerz/fail/")
        self.assertEqual(request.cancel_url, "https://shop.test/api/payments/sslcommerz/cancel/")
        self.assertEqual(request.ipn_url, "https://shop.test/api/payments/sslcommerz/ipn/")
        self.assertEqual(request.reference_b, str(Payment.objects.get().pk))

    def test_the_amount_cannot_be_chosen_by_the_client(self):
        response = self.client.post(URL, {"order_id": self.order.pk, "amount": "1.00", "total_amount": "1.00"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Payment.objects.get().amount, Decimal("1000.00"))
        self.assertEqual(self.gateway.session_requests[0].amount, Decimal("1000.00"))

    def test_the_start_is_logged(self):
        self.start()
        event = PaymentEvent.objects.get()
        self.assertEqual((event.source, event.outcome), ("INITIATE", "STARTED"))

    def test_someone_elses_order_is_404_and_the_gateway_is_never_called(self):
        stranger = auth_client(make_user())
        self.assertEqual(self.start(client=stranger).status_code, 404)
        self.assertEqual(self.start(order=Order(pk=999999)).status_code, 404)
        self.assertFalse(Payment.objects.exists())
        self.assertEqual(self.gateway.session_requests, [])

    def test_requires_login_and_valid_input(self):
        self.assertEqual(APIClient().post(URL, {"order_id": self.order.pk}, format="json").status_code, 401)
        for body in ({}, {"order_id": 0}, {"order_id": "abc"}, {"order_id": -3}, {"order_id": None}):
            self.assertEqual(self.client.post(URL, body, format="json").status_code, 400, body)

    def test_cash_on_delivery_orders_cannot_be_paid_online(self):
        from orders.tests.helpers import place_order
        cod = place_order(self.customer)
        response = self.start(cod)
        self.assertEqual(response.status_code, 400)
        self.assertIn("order_id", response.json())
        self.assertFalse(Payment.objects.exists())

    def test_an_already_paid_order_is_rejected(self):
        Order.objects.filter(pk=self.order.pk).update(payment_status=PaymentStatus.PAID)
        self.assertEqual(self.start().status_code, 400)
        Order.objects.filter(pk=self.order.pk).update(payment_status=PaymentStatus.REFUNDED)
        self.assertEqual(self.start().status_code, 400)

    def test_only_open_orders_can_be_paid(self):
        for status, allowed in (("PENDING", True), ("CONFIRMED", True), ("PROCESSING", True),
                                ("SHIPPED", False), ("DELIVERED", False), ("CANCELLED", False)):
            Order.objects.filter(pk=self.order.pk).update(status=status)
            response = self.start()
            self.assertEqual(response.status_code, 201 if allowed else 400, status)

    def test_amount_limits(self):
        for total, allowed in (("9.99", False), ("10.00", True), ("500000.00", True), ("500000.01", False)):
            money = Decimal(total)
            Order.objects.filter(pk=self.order.pk).update(
                subtotal=money, total_amount=money, delivery_charge=Decimal("0"),
                discount_amount=Decimal("0"), discount_percentage=Decimal("0"))
            response = self.start()
            self.assertEqual(response.status_code, 201 if allowed else 400, total)

    def test_payments_switched_off_is_503_and_touches_nothing(self):
        with override_settings(PAYMENTS_ENABLED=False):
            response = self.start()
        self.assertEqual(response.status_code, 503)
        with override_settings(SSLCOMMERZ_STORE_PASSWORD=""):
            self.assertEqual(self.start().status_code, 503)
        self.assertFalse(Payment.objects.exists())
        self.assertEqual(self.gateway.session_requests, [])

    def test_a_gateway_refusal_fails_the_attempt_without_leaking_details(self):
        self.gateway.session_error = GatewayError("Store Credential Error store_passwd=hunter2")
        response = self.start()
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("hunter2", response.content.decode())
        self.assertNotIn("Credential", response.content.decode())
        payment = Payment.objects.get()
        self.assertEqual(payment.status, "FAILED")
        self.assertEqual(PaymentEvent.objects.get().outcome, "GATEWAY_ERROR")
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, PaymentStatus.UNPAID)

    def test_the_customer_can_try_again_after_a_gateway_problem(self):
        self.gateway.session_error = GatewayUnavailable("down")
        self.assertEqual(self.start().status_code, 502)
        self.gateway.session_error = None
        self.assertEqual(self.start().status_code, 201)
        self.assertEqual(sorted(Payment.objects.values_list("status", flat=True)), ["FAILED", "INITIATED"])

    def test_a_new_attempt_supersedes_the_previous_unpaid_one(self):
        first = self.start().json()["payment_id"]
        second = self.start().json()["payment_id"]
        self.assertNotEqual(first, second)
        self.assertEqual(Payment.objects.get(pk=first).status, "EXPIRED")
        self.assertEqual(Payment.objects.get(pk=second).status, "INITIATED")
        self.assertEqual(len({p.tran_id for p in Payment.objects.all()}), 2)

    def test_attempts_are_throttled_per_user(self):
        rates = {"anon": "1000/min", "user": "1000/min", "login": "1000/min", "login_user": "1000/min",
                 "register": "1000/min", "payment_initiate": "2/hour", "payment_callback": "1000/min"}
        with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", rates):
            codes = [self.start().status_code for _ in range(3)]
            other = self.start(order=self.online_order(make_user()), client=auth_client(make_user())).status_code
        self.assertEqual(codes, [201, 201, 429])
        self.assertEqual(other, 404)   # a different user is not throttled (their request fails on ownership instead)


class MyPaymentViewTests(PaymentTestCase):

    def test_customers_see_only_their_own_payments_without_gateway_details(self):
        customer = make_user()
        payment = self.started_payment(user=customer)
        client = auth_client(customer)
        data = client.get(f"/api/payments/{payment.tran_id}/").json()
        self.assertEqual(set(data), {"tran_id", "status", "amount", "currency", "order_id", "order_number", "created_at", "completed_at"})
        self.assertEqual((data["status"], data["amount"]), ("INITIATED", "1000.00"))
        self.assertEqual(auth_client(make_user()).get(f"/api/payments/{payment.tran_id}/").status_code, 404)
        self.assertEqual(client.get("/api/payments/NO-SUCH-ID/").status_code, 404)
        self.assertEqual(APIClient().get(f"/api/payments/{payment.tran_id}/").status_code, 401)


class OnlineCheckoutTests(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.customer = make_user()
        self.address = make_address(self.customer)
        self.client = auth_client(self.customer)

    def checkout(self, price="500.00", qty=2, **extra):
        from cart.models import CartItem
        CartItem.objects.filter(cart__user=self.customer).delete()   # a refused checkout keeps its cart
        add_to_cart(self.customer, make_product(price=price, stock="100"), qty)
        return self.client.post("/api/orders/checkout/", {"address_id": self.address.pk, **extra}, format="json")

    def test_online_orders_start_pending_and_unpaid(self):
        response = self.checkout(payment_method="ONLINE")
        self.assertEqual(response.status_code, 201, response.content)
        order = response.json()["order"]
        self.assertEqual((order["payment_method"], order["payment_status"], order["status"]), ("ONLINE", "UNPAID", "PENDING"))

    def test_cash_on_delivery_is_still_the_default(self):
        order = self.checkout().json()["order"]
        self.assertEqual(order["payment_method"], "COD")

    def test_unknown_methods_are_rejected(self):
        for method in ("BITCOIN", "", "cod ", 5):
            response = self.checkout(payment_method=method)
            self.assertEqual(response.status_code, 400, method)

    def test_online_is_refused_when_payments_are_off(self):
        with override_settings(PAYMENTS_ENABLED=False):
            response = self.checkout(payment_method="ONLINE")
            self.assertEqual(response.status_code, 400)
            self.assertIn("payment_method", response.json())
            self.assertEqual(self.checkout().status_code, 201)       # COD unaffected

    def test_online_amount_limits_are_enforced_at_checkout(self):
        self.assertEqual(self.checkout(price="2.00", qty=2, payment_method="ONLINE").status_code, 400)       # 4.00
        self.assertEqual(self.checkout(price="300000.00", qty=2, payment_method="ONLINE").status_code, 400)  # 600000
        self.assertEqual(self.checkout(price="5.00", qty=2, payment_method="ONLINE").status_code, 201)       # 10.00
        self.assertEqual(Order.objects.filter(payment_method="ONLINE").count(), 1)

    def test_a_refused_checkout_leaves_the_cart_alone(self):
        from cart.models import CartItem
        self.checkout(price="2.00", qty=2, payment_method="ONLINE")
        self.assertEqual(CartItem.objects.filter(cart__user=self.customer).count(), 1)
        self.assertFalse(Order.objects.exists())