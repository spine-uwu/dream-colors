import threading
import time
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

import api.idempotency as idem
from api.models import IdempotencyRecord
from cart.models import CartItem
from orders.models import Order
from orders.services import checkout_order as real_checkout_order
from orders.tests.helpers import (
    add_to_cart, auth_client, make_address, make_admin, make_product, make_user,
)
from payments import services as payment_services
from payments.models import Payment, Refund
from payments.tests.fakes import PaymentTestCase, callback_data

CHECKOUT = "/api/orders/checkout/"
KEY = "order-attempt-0001"


def post(client, url, body, key=None):
    headers = {"HTTP_IDEMPOTENCY_KEY": key} if key is not None else {}
    return client.post(url, body, format="json", **headers)


class CheckoutIdempotencyTests(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.customer = make_user()
        self.client = auth_client(self.customer)
        self.address = make_address(self.customer)
        self.product = make_product(stock="50")
        add_to_cart(self.customer, self.product, 2)

    def checkout(self, key=KEY, client=None, **extra):
        return post(client or self.client, CHECKOUT, {"address_id": self.address.pk, **extra}, key)

    def test_a_retry_returns_the_original_order_instead_of_a_second_one(self):
        first = self.checkout()
        second = self.checkout()
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual((second.status_code, second.json()), (201, first.json()))
        self.assertEqual(second["Idempotent-Replayed"], "true")
        self.assertNotIn("Idempotent-Replayed", first)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(IdempotencyRecord.objects.get().state, "COMPLETED")

    def test_a_replay_runs_nothing_again(self):
        with mock.patch("orders.views.checkout_order", side_effect=real_checkout_order) as service:
            self.checkout(); self.checkout(); self.checkout()
        self.assertEqual(service.call_count, 1)

    def test_without_a_key_nothing_changes(self):
        first = self.checkout(key=None)
        second = self.checkout(key=None)
        self.assertEqual((first.status_code, second.status_code), (201, 400))     # cart already used up
        self.assertFalse(IdempotencyRecord.objects.exists())

    def test_the_same_key_with_a_different_request_is_refused(self):
        self.checkout()
        response = self.checkout(customer_note="please gift wrap")
        self.assertEqual(response.status_code, 422)
        self.assertIn("different request", response.json()["detail"])
        self.assertEqual(Order.objects.count(), 1)

    def test_key_order_inside_the_body_does_not_matter(self):
        first = post(self.client, CHECKOUT, {"address_id": self.address.pk, "customer_note": "hi"}, KEY)
        second = post(self.client, CHECKOUT, {"customer_note": "hi", "address_id": self.address.pk}, KEY)
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(Order.objects.count(), 1)

    def test_keys_belong_to_one_user(self):
        other = make_user()
        add_to_cart(other, self.product, 1)
        other_address = make_address(other)
        mine = self.checkout()
        theirs = post(auth_client(other), CHECKOUT, {"address_id": other_address.pk}, KEY)
        self.assertEqual((mine.status_code, theirs.status_code), (201, 201))
        self.assertNotEqual(mine.json()["order"]["id"], theirs.json()["order"]["id"])
        self.assertNotIn("Idempotent-Replayed", theirs)
        self.assertEqual(Order.objects.count(), 2)

    def test_an_error_releases_the_key_so_it_can_be_retried_after_fixing_the_problem(self):
        CartItem.objects.all().delete()
        failed = self.checkout()
        self.assertEqual(failed.status_code, 400)
        self.assertFalse(IdempotencyRecord.objects.exists())               # errors are not remembered
        add_to_cart(self.customer, self.product, 2)
        retried = self.checkout()                                          # same key, same body
        self.assertEqual(retried.status_code, 201)
        self.assertNotIn("Idempotent-Replayed", retried)

    def test_a_crash_between_the_order_and_its_receipt_leaves_nothing_behind(self):
        """Checkout and the stored response commit together or not at all."""
        crashing = auth_client(self.customer)
        crashing.raise_request_exception = False
        with mock.patch.object(idem, "_complete", side_effect=RuntimeError("server died")):
            response = self.checkout(client=crashing)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(Order.objects.count(), 0)                         # the order was rolled back with it
        self.assertEqual(CartItem.objects.filter(cart__user=self.customer).count(), 1)   # the cart is intact
        self.assertFalse(IdempotencyRecord.objects.exists())
        retry = self.checkout()
        self.assertEqual(retry.status_code, 201)
        self.assertEqual(Order.objects.count(), 1)

    def test_a_request_still_running_gets_409_and_a_dead_one_is_taken_over(self):
        with mock.patch.object(idem, "_fingerprint", return_value="h"):
            IdempotencyRecord.objects.create(
                user=self.customer, scope="checkout", key=KEY, request_hash="h",
                locked_at=timezone.now(), expires_at=timezone.now() + timedelta(hours=1))
            busy = self.checkout()
            self.assertEqual(busy.status_code, 409)
            self.assertEqual(busy["Retry-After"], "1")
            self.assertEqual(Order.objects.count(), 0)

            IdempotencyRecord.objects.update(locked_at=timezone.now() - timedelta(minutes=10))
            taken = self.checkout()
            self.assertEqual(taken.status_code, 201)
            self.assertEqual(Order.objects.count(), 1)
            self.assertEqual(IdempotencyRecord.objects.get().state, "COMPLETED")

    def test_expired_keys_are_forgotten(self):
        first = self.checkout()
        IdempotencyRecord.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        add_to_cart(self.customer, self.product, 1)
        again = self.checkout()                                            # a new order, not a replay
        self.assertEqual(again.status_code, 201)
        self.assertNotEqual(again.json()["order"]["id"], first.json()["order"]["id"])
        self.assertEqual(IdempotencyRecord.objects.count(), 1)

    def test_malformed_keys_are_rejected_before_anything_runs(self):
        for bad in ("short", "x" * 129, "has spaces in it", "semi;colon;key1", ""):
            response = self.checkout(key=bad)
            self.assertEqual(response.status_code, 400, repr(bad))
            self.assertIn("Idempotency-Key", response.json()["detail"])
        self.assertEqual(Order.objects.count(), 0)
        for good in ("a" * 8, "A" * 128, "550e8400-e29b-41d4-a716-446655440000", "order.123:retry_2-x"):
            CartItem.objects.all().delete()
            add_to_cart(self.customer, self.product, 1)
            self.assertEqual(self.checkout(key=good).status_code, 201, good)

    def test_the_stored_response_is_the_exact_json_the_client_first_saw(self):
        first = self.checkout()
        record = IdempotencyRecord.objects.get()
        self.assertEqual(record.response_status, 201)
        self.assertEqual(record.response_body, first.json())
        self.assertIsInstance(record.response_body["order"]["total_amount"], str)    # money stays a string

    def test_login_is_required_so_anonymous_keys_cannot_be_planted(self):
        response = post(APIClient(), CHECKOUT, {"address_id": 1}, KEY)
        self.assertEqual(response.status_code, 401)
        self.assertFalse(IdempotencyRecord.objects.exists())


class ConcurrentCheckoutTests(TransactionTestCase):

    def test_simultaneous_retries_with_one_key_create_exactly_one_order(self):
        cache.clear()
        customer = make_user()
        address = make_address(customer)
        add_to_cart(customer, make_product(stock="50"), 2)
        results = [None] * 6
        barrier = threading.Barrier(6)

        def slow_checkout(*args, **kwargs):
            time.sleep(0.4)                                                # keep the first request busy
            return real_checkout_order(*args, **kwargs)

        def attempt(i):
            try:
                barrier.wait(timeout=10)
                response = post(auth_client(customer), CHECKOUT, {"address_id": address.pk}, KEY)
                results[i] = (response.status_code, response.json())
            finally:
                connection.close()

        with mock.patch("orders.views.checkout_order", side_effect=slow_checkout):
            threads = [threading.Thread(target=attempt, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=60)

        self.assertEqual(Order.objects.count(), 1)
        statuses = [r[0] for r in results]
        self.assertIn(201, statuses)
        self.assertTrue(set(statuses) <= {201, 409}, statuses)
        order_ids = {r[1]["order"]["id"] for r in results if r[0] == 201}
        self.assertEqual(len(order_ids), 1)                                # everyone who got an order got the same one


class PaymentIdempotencyTests(PaymentTestCase):

    def test_starting_a_payment_twice_with_one_key_gives_one_payment(self):
        customer = make_user()
        order = self.online_order(customer, "1000.00")
        client = auth_client(customer)
        body = {"order_id": order.pk}
        first = post(client, "/api/payments/initiate/", body, "pay-attempt-0001")
        second = post(client, "/api/payments/initiate/", body, "pay-attempt-0001")
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(second.json(), first.json())
        self.assertEqual(second["Idempotent-Replayed"], "true")
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(len(self.gateway.session_requests), 1)            # the gateway was asked once
        different = post(client, "/api/payments/initiate/", {"order_id": order.pk + 1}, "pay-attempt-0001")
        self.assertEqual(different.status_code, 422)

    def test_a_failed_attempt_does_not_use_up_the_key(self):
        customer = make_user()
        order = self.online_order(customer, "1000.00")
        client = auth_client(customer)
        from payments.gateways.base import GatewayUnavailable
        self.gateway.session_error = GatewayUnavailable("down")
        down = post(client, "/api/payments/initiate/", {"order_id": order.pk}, "pay-attempt-0002")
        self.assertEqual(down.status_code, 502)
        self.assertFalse(IdempotencyRecord.objects.exists())
        self.gateway.session_error = None
        up = post(client, "/api/payments/initiate/", {"order_id": order.pk}, "pay-attempt-0002")
        self.assertEqual(up.status_code, 201)

    def test_a_refund_retry_never_asks_the_gateway_twice(self):
        admin = make_admin()
        order = self.online_order(make_user(), "1000.00")
        payment = self.started_payment(order)
        self.gateway.pay(payment)
        payment_services.process_gateway_callback("IPN", callback_data(payment))
        client = auth_client(admin)
        url = f"/api/admin/payments/{payment.pk}/refund/"
        first = post(client, url, {"reason": "Item returned"}, "refund-attempt-01")
        second = post(client, url, {"reason": "Item returned"}, "refund-attempt-01")
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(second.json(), first.json())
        self.assertEqual(second["Idempotent-Replayed"], "true")
        self.assertEqual(Refund.objects.count(), 1)
        self.assertEqual(len(self.gateway.refund_calls), 1)
        reused = post(client, url, {"reason": "A different reason"}, "refund-attempt-01")
        self.assertEqual(reused.status_code, 422)


class StorageAndCleanupTests(TestCase):

    def record(self, **fields):
        now = timezone.now()
        defaults = dict(user=make_user(), scope="checkout", key="k" * 10, request_hash="h", locked_at=now,
                        expires_at=now + timedelta(hours=1))
        defaults.update(fields)
        return IdempotencyRecord.objects.create(**defaults)

    def test_a_key_is_unique_per_user_and_scope_in_the_database(self):
        first = self.record()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.record(user=first.user)
        self.record(user=first.user, scope="payment_refund")               # another scope: fine
        self.record()                                                      # another user: fine

    def test_a_completed_record_must_carry_its_response(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.record(state="COMPLETED", response_status=None)

    def test_the_purge_command_deletes_only_expired_keys(self):
        now = timezone.now()
        old = self.record(key="old-key-0001", expires_at=now - timedelta(minutes=1))
        fresh = self.record(key="new-key-0001", expires_at=now + timedelta(hours=1))
        out = StringIO()
        call_command("purge_idempotency_keys", stdout=out)
        self.assertIn("Deleted 1 expired", out.getvalue())
        self.assertEqual(list(IdempotencyRecord.objects.values_list("pk", flat=True)), [fresh.pk])

    @override_settings(IDEMPOTENCY_TTL_HOURS=1, IDEMPOTENCY_LOCK_SECONDS=5)
    def test_lifetimes_follow_settings(self):
        customer = make_user()
        add_to_cart(customer, make_product(stock="9"), 1)
        response = post(auth_client(customer), CHECKOUT, {"address_id": make_address(customer).pk}, KEY)
        self.assertEqual(response.status_code, 201)
        lifetime = IdempotencyRecord.objects.get().expires_at - timezone.now()
        self.assertTrue(timedelta(minutes=58) < lifetime <= timedelta(hours=1), lifetime)


class BrowserAccessTests(TestCase):

    @override_settings(CORS_ALLOWED_ORIGINS=["https://shop.example.com"])
    def test_the_react_app_may_send_the_key_and_read_the_replay_header(self):
        preflight = APIClient().options(
            CHECKOUT, HTTP_ORIGIN="https://shop.example.com", HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization,content-type,idempotency-key")
        self.assertEqual(preflight.status_code, 200)
        self.assertIn("idempotency-key", preflight["Access-Control-Allow-Headers"].lower())
        reply = APIClient().get("/health/", HTTP_ORIGIN="https://shop.example.com")
        exposed = reply["Access-Control-Expose-Headers"].lower()
        self.assertIn("idempotent-replayed", exposed)
        self.assertIn("retry-after", exposed)