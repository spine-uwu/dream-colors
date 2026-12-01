from django.test import Client
from django.urls import reverse
from rest_framework.test import APIClient

from orders.tests.helpers import auth_client, make_admin, make_user
from payments import services
from payments.models import Payment, PaymentEvent, Refund
from users.models import User

from .fakes import PaymentTestCase, callback_data

BASE = "/api/admin/payments/"


class AdminPaymentApiCase(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.admin_user = make_admin()
        self.admin = auth_client(self.admin_user)

    def make_paid(self, total="1000.00", val_id="VAL-1", **overrides):
        order = self.online_order(make_user(), total)
        payment = self.started_payment(order)
        self.gateway.pay(payment, val_id=val_id, **overrides)
        services.process_gateway_callback("IPN", callback_data(payment, val_id=val_id))
        payment.refresh_from_db()
        return payment


class PermissionTests(AdminPaymentApiCase):

    def test_every_admin_payment_endpoint_is_admin_only(self):
        payment = self.make_paid()
        refund = Refund.objects.create(payment=payment, amount=payment.amount, reason="r", refund_trans_id="RF-X", status="FAILED")
        endpoints = [
            ("get", BASE, None), ("get", f"{BASE}{payment.pk}/", None),
            ("post", f"{BASE}{payment.pk}/refund/", {"reason": "x"}),
            ("post", f"{BASE}{payment.pk}/clear-review/", {"note": "x"}),
            ("post", f"{BASE}{payment.pk}/sync/", None),
            ("post", f"/api/admin/refunds/{refund.pk}/sync/", None),
        ]
        seller = auth_client(make_user(role=User.Role.SELLER))
        for client, expected in ((APIClient(), 401), (auth_client(make_user()), 403), (seller, 403)):
            for method, url, body in endpoints:
                response = getattr(client, method)(url, body, format="json") if body else getattr(client, method)(url)
                self.assertEqual(response.status_code, expected, (expected, method, url))
        self.assertFalse(Refund.objects.filter(status="PROCESSING").exists())
        self.assertEqual(self.gateway.refund_calls, [])

    def test_admins_and_superusers_are_allowed(self):
        su = User.objects.create_superuser("root", "root@example.com", "Root-Pass-48201")
        for client in (self.admin, auth_client(su)):
            self.assertEqual(client.get(BASE).status_code, 200)

    def test_unknown_ids_are_404(self):
        for method, url, body in (("get", f"{BASE}999999/", None), ("post", f"{BASE}999999/refund/", {"reason": "x"}),
                                  ("post", f"{BASE}999999/clear-review/", {"note": "x"}), ("post", f"{BASE}999999/sync/", None),
                                  ("post", "/api/admin/refunds/999999/sync/", None)):
            call = getattr(self.admin, method)
            response = call(url, body, format="json") if body else call(url)
            self.assertEqual(response.status_code, 404, url)


class ListAndDetailTests(AdminPaymentApiCase):

    def setUp(self):
        super().setUp()
        self.paid = self.make_paid(val_id="VAL-PAID")
        self.risky = self.make_paid(val_id="VAL-RISKY", risk_level=1, risk_title="Risky")
        self.waiting = self.started_payment(self.online_order(make_user()))

    def tran_ids(self, **params):
        response = self.admin.get(BASE, params)
        self.assertEqual(response.status_code, 200, params)
        return [row["tran_id"] for row in response.json()["results"]]

    def test_newest_first_and_paginated(self):
        self.assertEqual(self.tran_ids(), [self.waiting.tran_id, self.risky.tran_id, self.paid.tran_id])
        page = self.admin.get(BASE, {"page_size": 2}).json()
        self.assertEqual((page["count"], len(page["results"])), (3, 2))
        self.assertIsNotNone(page["next"])

    def test_filters(self):
        self.assertEqual(self.tran_ids(status="INITIATED"), [self.waiting.tran_id])
        self.assertEqual(sorted(self.tran_ids(status="SUCCEEDED")), sorted([self.paid.tran_id, self.risky.tran_id]))
        self.assertEqual(self.tran_ids(review_required="true"), [self.risky.tran_id])
        self.assertEqual(self.tran_ids(order=self.paid.order_id), [self.paid.tran_id])
        self.assertEqual(self.admin.get(BASE, {"status": "NOPE"}).status_code, 400)

    def test_search(self):
        self.assertEqual(self.tran_ids(search=self.paid.tran_id), [self.paid.tran_id])
        self.assertEqual(self.tran_ids(search=self.risky.order.order_number), [self.risky.tran_id])
        self.assertEqual(self.tran_ids(search="BANK-VAL-PAID"), [self.paid.tran_id])
        self.assertEqual(self.tran_ids(search="VAL-RISKY"), [self.risky.tran_id])
        self.assertEqual(self.tran_ids(search="no-such-thing"), [])

    def test_the_row_shape_and_that_no_secrets_leak(self):
        body = self.admin.get(BASE).content.decode()
        row = self.admin.get(BASE).json()["results"][2]
        self.assertEqual(set(row), {
            "id", "order_id", "order_number", "tran_id", "provider", "amount", "currency", "status", "val_id", "bank_tran_id",
            "card_type", "card_brand", "card_issuer", "store_amount", "risk_level", "risk_title", "review_required",
            "reviewed_by_username", "reviewed_at", "review_note", "failure_reason", "created_at", "completed_at"})
        self.assertEqual((row["amount"], row["currency"], row["status"]), ("1000.00", "BDT", "SUCCEEDED"))
        self.assertNotIn("test-secret-password", body)
        self.assertNotIn("session_key", body)

    def test_detail_includes_the_audit_trail_and_refunds(self):
        services.request_refund(self.paid.pk, "Returned", self.admin_user)
        data = self.admin.get(f"{BASE}{self.paid.pk}/").json()
        self.assertEqual(data["tran_id"], self.paid.tran_id)
        self.assertTrue(any(e["outcome"] == "STARTED" for e in data["events"]))
        self.assertTrue(any(e["outcome"] == "SUCCEEDED" for e in data["events"]))
        self.assertEqual([r["status"] for r in data["refunds"]], ["PROCESSING"])
        self.assertNotIn("store_passwd", str(data["events"]))

    def test_detail_shows_only_the_latest_fifty_events(self):
        for i in range(60):
            PaymentEvent.objects.create(payment=self.waiting, source="IPN", outcome=f"E{i}")
        events = self.admin.get(f"{BASE}{self.waiting.pk}/").json()["events"]
        self.assertEqual(len(events), 50)
        self.assertEqual(events[-1]["outcome"], "E59")


class ReviewTests(AdminPaymentApiCase):

    def setUp(self):
        super().setUp()
        self.risky = self.make_paid(val_id="VAL-RISKY", risk_level=1)

    def clear(self, note="Called the customer; order is genuine.", client=None):
        return (client or self.admin).post(f"{BASE}{self.risky.pk}/clear-review/", {"note": note}, format="json")

    def test_clearing_a_review_records_who_and_why_and_releases_the_order(self):
        response = self.clear()
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertFalse(data["review_required"])
        self.assertEqual((data["reviewed_by_username"], data["review_note"]), (self.admin_user.username, "Called the customer; order is genuine."))
        self.assertIsNotNone(data["reviewed_at"])
        self.assertTrue(PaymentEvent.objects.filter(outcome="REVIEW_CLEARED", payment=self.risky).exists())
        status = self.admin.patch(f"/api/orders/admin/{self.risky.order_id}/status/", {"status": "CONFIRMED"}, format="json")
        self.assertEqual(status.status_code, 200)

    def test_a_note_is_required(self):
        for note in ("", "   ", None):
            self.assertEqual(self.clear(note=note).status_code, 400, note)
        self.assertTrue(Payment.objects.get(pk=self.risky.pk).review_required)

    def test_a_payment_not_under_review_cannot_be_cleared(self):
        self.clear()
        self.assertEqual(self.clear().status_code, 400)

    def test_only_admins_can_clear_reviews(self):
        self.assertEqual(self.clear(client=auth_client(make_user())).status_code, 403)
        self.assertTrue(Payment.objects.get(pk=self.risky.pk).review_required)


class DjangoAdminTests(AdminPaymentApiCase):

    def test_payment_records_are_read_only_in_the_django_admin(self):
        payment = self.make_paid()
        su = User.objects.create_superuser("root", "root@example.com", "Root-Pass-48201")
        client = Client()
        client.force_login(su)
        for model in ("payment", "paymentevent", "refund"):
            self.assertEqual(client.get(reverse(f"admin:payments_{model}_add")).status_code, 403, model)
        self.assertEqual(client.get(reverse("admin:payments_payment_change", args=[payment.pk])).status_code, 200)
        self.assertEqual(client.post(reverse("admin:payments_payment_delete", args=[payment.pk]), {"post": "yes"}).status_code, 403)
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())