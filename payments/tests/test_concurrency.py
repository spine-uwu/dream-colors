"""Races between callbacks, retries and admins, on real PostgreSQL."""
import threading

from django.core.exceptions import ValidationError
from django.db import connection

from orders.models import PaymentHistory
from orders.tests.helpers import make_admin, make_user
from payments import services
from payments.models import Payment, Refund

from .fakes import PaymentTransactionTestCase, callback_data


def run_parallel(*funcs):
    barrier = threading.Barrier(len(funcs))
    results = [None] * len(funcs)

    def worker(index, func):
        try:
            barrier.wait(timeout=15)
            results[index] = ("ok", func())
        except Exception as exc:  # noqa: BLE001
            results[index] = ("err", exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i, f)) for i, f in enumerate(funcs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive(), "thread hung (possible deadlock)"
    return results


def oks(results):
    return [r[1] for r in results if r[0] == "ok"]


def errs(results):
    return [r[1] for r in results if r[0] == "err"]


class PaymentRaceTests(PaymentTransactionTestCase):

    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.order = self.online_order(make_user(), "1000.00")
        self.payment = self.started_payment(self.order)

    def callback(self, source, payment=None, val_id="VAL-1"):
        payment = payment or self.payment
        return lambda: services.process_gateway_callback(source, callback_data(payment, val_id=val_id))

    def paid_rows(self):
        return PaymentHistory.objects.filter(order=self.order, new_status="PAID").count()

    def test_the_redirect_and_the_ipn_at_the_same_moment_credit_the_order_once(self):
        for round_ in range(4):
            order = self.online_order(make_user(), "1000.00")
            payment = self.started_payment(order)
            val_id = f"VAL-ROUND-{round_}"
            self.gateway.pay(payment, val_id=val_id)
            results = run_parallel(*[self.callback("SUCCESS_URL" if i % 2 else "IPN", payment, val_id) for i in range(6)])
            self.assertEqual(errs(results), [], round_)
            payment.refresh_from_db()
            self.assertEqual(payment.status, "SUCCEEDED")
            self.assertEqual(PaymentHistory.objects.filter(order=order, new_status="PAID").count(), 1)

    def test_two_genuinely_paid_attempts_for_one_order_become_one_payment_and_one_duplicate(self):
        for round_ in range(3):
            order = self.online_order(make_user(), "1000.00")
            first = self.started_payment(order)
            second, _ = services.initiate_payment(order.user, order.pk)          # supersedes the first attempt
            self.gateway.pay(first, val_id=f"VAL-A{round_}")
            self.gateway.pay(second, val_id=f"VAL-B{round_}")
            results = run_parallel(self.callback("IPN", first, f"VAL-A{round_}"), self.callback("IPN", second, f"VAL-B{round_}"))
            self.assertEqual(errs(results), [], round_)
            statuses = sorted(Payment.objects.filter(order=order).values_list("status", flat=True))
            self.assertEqual(statuses, ["DUPLICATE", "SUCCEEDED"], round_)
            self.assertEqual(PaymentHistory.objects.filter(order=order, new_status="PAID").count(), 1)

    def test_concurrent_refund_requests_create_one_refund_and_one_gateway_call(self):
        self.gateway.pay(self.payment)
        services.process_gateway_callback("IPN", callback_data(self.payment))
        results = run_parallel(*[
            (lambda: services.request_refund(self.payment.pk, "Returned", self.admin)) for _ in range(4)
        ])
        self.assertEqual(len(oks(results)), 1)
        self.assertTrue(all(isinstance(e, ValidationError) for e in errs(results)))
        self.assertEqual(Refund.objects.count(), 1)
        self.assertEqual(len(self.gateway.refund_calls), 1)

    def test_concurrent_attempts_leave_at_most_one_open_attempt(self):
        results = run_parallel(*[(lambda: services.initiate_payment(self.order.user, self.order.pk)) for _ in range(4)])
        self.assertEqual(errs(results), [])
        statuses = list(Payment.objects.filter(order=self.order).values_list("status", flat=True))
        self.assertEqual(statuses.count("INITIATED"), 1)
        self.assertEqual(len(statuses), 5)          # the setUp attempt plus four new ones

    def test_concurrent_review_clearing_happens_once(self):
        self.gateway.pay(self.payment, risk_level=1)
        services.process_gateway_callback("IPN", callback_data(self.payment))
        results = run_parallel(*[
            (lambda: services.clear_review(self.payment.pk, self.admin, "checked")) for _ in range(3)
        ])
        self.assertEqual(len(oks(results)), 1)
        self.assertEqual(len(errs(results)), 2)