from django.contrib import admin
from django.test import RequestFactory, TestCase
from django.urls import reverse

from orders.admin import OrderAdmin
from orders.models import Order, OrderStatus, PaymentStatus, PaymentHistory

from .helpers import place_order
from users.models import User


class OrderDjangoAdminLockdownTests(TestCase):
    """Order #2 happened because status was editable here. Never again."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            "root", "root@example.com", "password12345"
        )
        self.client.force_login(self.superuser)
        self.order = place_order()
        self.model_admin = OrderAdmin(Order, admin.site)
        self.request = RequestFactory().get("/")
        self.request.user = self.superuser

    def test_status_and_money_fields_are_read_only_even_for_superuser(self):
        readonly = set(self.model_admin.get_readonly_fields(self.request, self.order))
        for field in ("status", "payment_status", "payment_method", "subtotal",
                      "delivery_charge", "discount_amount", "total_amount",
                      "shipping_phone", "shipping_city", "user", "order_number"):
            self.assertIn(field, readonly)
        self.assertNotIn("admin_note", readonly)

    def test_add_and_delete_are_forbidden(self):
        self.assertFalse(self.model_admin.has_add_permission(self.request))
        self.assertFalse(self.model_admin.has_delete_permission(self.request, self.order))
        self.assertEqual(self.client.get(reverse("admin:orders_order_add")).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("admin:orders_order_delete", args=[self.order.pk]),
                             {"post": "yes"}).status_code, 403)
        self.assertTrue(Order.objects.filter(pk=self.order.pk).exists())

    def test_change_page_renders(self):
        response = self.client.get(reverse("admin:orders_order_change", args=[self.order.pk]))
        self.assertEqual(response.status_code, 200)

    def test_posting_status_change_is_ignored_but_admin_note_saves(self):
        url = reverse("admin:orders_order_change", args=[self.order.pk])
        data = {
            "status": OrderStatus.CONFIRMED,
            "payment_status": PaymentStatus.PAID,
            "total_amount": "1.00",
            "admin_note": "called customer",
            "_save": "Save",
        }
        # Management forms for the (read-only) inlines.
        for prefix in ("items", "status_history", "payment_history"):
            data.update({f"{prefix}-TOTAL_FORMS": "0", f"{prefix}-INITIAL_FORMS": "0",
                         f"{prefix}-MIN_NUM_FORMS": "0", f"{prefix}-MAX_NUM_FORMS": "0"})
        response = self.client.post(url, data)
        self.assertIn(response.status_code, (200, 302))

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING)
        self.assertEqual(self.order.payment_status, PaymentStatus.UNPAID)
        self.assertEqual(str(self.order.total_amount), "3000.00")
        self.assertEqual(self.order.admin_note, "called customer")

    def test_history_models_are_view_only(self):
        for name in ("orders_orderitem", "orders_orderstatushistory", "orders_paymenthistory"):
            self.assertEqual(self.client.get(reverse(f"admin:{name}_add")).status_code, 403, name)
        entry = PaymentHistory.objects.get()
        self.assertEqual(self.client.get(
            reverse("admin:orders_paymenthistory_change", args=[entry.pk])).status_code, 200)
        self.assertEqual(self.client.post(
            reverse("admin:orders_paymenthistory_delete", args=[entry.pk]),
            {"post": "yes"}).status_code, 403)
        self.assertTrue(PaymentHistory.objects.filter(pk=entry.pk).exists())
