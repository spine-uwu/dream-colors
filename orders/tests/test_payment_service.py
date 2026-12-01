from django.core.exceptions import ValidationError
from django.test import TestCase

from orders.models import OrderStatus, PaymentHistory, PaymentStatus
from orders.services import transition_order_status, transition_payment_status

from .helpers import make_admin, place_order


def deliver(order, admin):
    for s in (OrderStatus.CONFIRMED, OrderStatus.PROCESSING,
              OrderStatus.SHIPPED, OrderStatus.DELIVERED):
        transition_order_status(order.pk, s, changed_by=admin)


class PaymentTransitionTests(TestCase):

    def setUp(self):
        self.admin = make_admin()
        self.order = place_order()

    def pay(self, status, note=""):
        return transition_payment_status(
            self.order.pk, status, changed_by=self.admin, note=note
        )

    def test_cod_cannot_be_paid_before_delivery(self):
        for s in (OrderStatus.CONFIRMED, OrderStatus.PROCESSING, OrderStatus.SHIPPED):
            transition_order_status(self.order.pk, s, changed_by=self.admin)
            with self.assertRaises(ValidationError) as ctx:
                self.pay(PaymentStatus.PAID)
            self.assertIn("payment_status", ctx.exception.message_dict)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, PaymentStatus.UNPAID)

    def test_pending_order_cannot_be_paid(self):
        with self.assertRaises(ValidationError):
            self.pay(PaymentStatus.PAID)

    def test_paid_after_delivery_writes_history(self):
        deliver(self.order, self.admin)
        order = self.pay(PaymentStatus.PAID, "  cash collected ")
        self.assertEqual(order.payment_status, PaymentStatus.PAID)
        entry = PaymentHistory.objects.filter(order=order).last()
        self.assertEqual(entry.previous_status, PaymentStatus.UNPAID)
        self.assertEqual(entry.new_status, PaymentStatus.PAID)
        self.assertEqual(entry.changed_by, self.admin)
        self.assertEqual(entry.note, "cash collected")

    def test_refund_requires_reason(self):
        deliver(self.order, self.admin)
        self.pay(PaymentStatus.PAID)
        for bad in ("", "   "):
            with self.assertRaises(ValidationError) as ctx:
                self.pay(PaymentStatus.REFUNDED, bad)
            self.assertIn("note", ctx.exception.message_dict)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, PaymentStatus.PAID)

    def test_refund_after_paid_succeeds(self):
        deliver(self.order, self.admin)
        self.pay(PaymentStatus.PAID)
        order = self.pay(PaymentStatus.REFUNDED, "item returned")
        self.assertEqual(order.payment_status, PaymentStatus.REFUNDED)
        self.assertEqual(PaymentHistory.objects.filter(order=order).count(), 3)

    def test_cannot_refund_unpaid(self):
        deliver(self.order, self.admin)
        with self.assertRaises(ValidationError):
            self.pay(PaymentStatus.REFUNDED, "why")

    def test_refunded_is_terminal(self):
        deliver(self.order, self.admin)
        self.pay(PaymentStatus.PAID)
        self.pay(PaymentStatus.REFUNDED, "r")
        for target in (PaymentStatus.PAID, PaymentStatus.UNPAID, PaymentStatus.REFUNDED):
            with self.assertRaises(ValidationError):
                self.pay(target, "r")

    def test_no_backwards_or_repeat_transitions(self):
        deliver(self.order, self.admin)
        self.pay(PaymentStatus.PAID)
        for target in (PaymentStatus.UNPAID, PaymentStatus.PAID):
            with self.assertRaises(ValidationError):
                self.pay(target)
        self.assertEqual(PaymentHistory.objects.filter(order=self.order).count(), 2)

    def test_invalid_status_value_rejected(self):
        with self.assertRaises(ValidationError):
            self.pay("BOGUS")

    def test_failed_transition_writes_no_history(self):
        before = PaymentHistory.objects.count()
        with self.assertRaises(ValidationError):
            self.pay(PaymentStatus.PAID)
        self.assertEqual(PaymentHistory.objects.count(), before)
