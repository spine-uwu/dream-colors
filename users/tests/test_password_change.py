import threading
from datetime import datetime, timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle

from orders.tests.helpers import auth_client, make_user
from users.models import User, UserAuditLog

URL = "/user/password/change/"
LOGIN = "/user/login/"
OLD = "password12345"            # the password helper users are created with
NEW = "Velvet-Orchid-7291"


def all_rates(**overrides):
    base = {s: "100000/min" for s in (
        "anon", "user", "login", "login_user", "register", "payment_initiate", "payment_callback",
        "password_change", "password_forgot_ip", "password_forgot_email", "password_reset")}
    base.update(overrides)
    return mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", base)


class ChangePasswordTests(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = make_user(first_name="Nadia")
        self.client = auth_client(self.user)
        self.old_token = Token.objects.get(user=self.user)

    def change(self, old=OLD, new=NEW, client=None, **extra):
        return (client or self.client).post(URL, {"old_password": old, "new_password": new, **extra}, format="json")

    def login(self, password):
        return APIClient().post(LOGIN, {"username": self.user.username, "password": password}, format="json")

    def test_changing_the_password(self):
        response = self.change()
        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))
        self.assertEqual(self.login(NEW).status_code, 200)
        self.assertEqual(self.login(OLD).status_code, 401)

    def test_other_sessions_are_signed_out_but_this_one_continues_with_a_fresh_token(self):
        data = self.change().json()
        self.assertFalse(Token.objects.filter(key=self.old_token.key).exists())
        self.assertNotEqual(data["token"], self.old_token.key)
        self.assertEqual(self.client.get("/user/addresses/").status_code, 401)          # the old token is dead
        fresh = APIClient()
        fresh.credentials(HTTP_AUTHORIZATION=f"Token {data['token']}")
        self.assertEqual(fresh.get("/user/addresses/").status_code, 200)
        token = Token.objects.get(user=self.user)
        self.assertEqual(datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00")), token.created + timedelta(days=14))

    def test_the_old_password_must_be_right_and_nothing_changes_otherwise(self):
        for wrong in ("wrong", "", NEW):
            response = self.change(old=wrong)
            self.assertEqual(response.status_code, 400, wrong)
            self.assertIn("old_password", response.json())
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD))
        self.assertTrue(Token.objects.filter(key=self.old_token.key).exists())
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(UserAuditLog.objects.exists())

    def test_the_new_password_must_differ_and_be_strong(self):
        self.assertIn("new_password", self.change(new=OLD).json())
        for weak in ("12345678", "password", "short", "qwertyuiop", "11111111", self.user.username):
            response = self.change(new=weak)
            self.assertEqual(response.status_code, 400, weak)
            self.assertIn("new_password", response.json())
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD))

    def test_missing_fields_and_no_login(self):
        self.assertEqual(self.client.post(URL, {}, format="json").status_code, 400)
        self.assertEqual(self.client.post(URL, {"old_password": OLD}, format="json").status_code, 400)
        self.assertEqual(APIClient().post(URL, {"old_password": OLD, "new_password": NEW}, format="json").status_code, 401)

    def test_it_is_recorded_without_the_password(self):
        self.change()
        entry = UserAuditLog.objects.get()
        self.assertEqual((entry.action, entry.actor, entry.target, entry.changes), ("PASSWORD_CHANGED", self.user, self.user, {}))

    def test_the_user_is_told_by_email_without_the_password_in_it(self):
        self.change()
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [self.user.email])
        self.assertIn("changed", message.subject.lower())
        self.assertNotIn(NEW, message.body)
        self.assertNotIn(OLD, message.body)
        self.assertIn("Nadia", message.body)

    def test_a_mail_server_problem_does_not_undo_the_change(self):
        with mock.patch("users.passwords.send_mail", side_effect=OSError("smtp down")), self.assertLogs("users.passwords", "ERROR"):
            response = self.change()
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))

    def test_attempts_are_rate_limited_per_user(self):
        with all_rates(password_change="2/hour"):
            codes = [self.change(old="wrong").status_code for _ in range(3)]
        self.assertEqual(codes, [400, 400, 429])

    def test_it_works_for_every_kind_of_account(self):
        admin = make_user(role=User.Role.ADMIN)
        su = User.objects.create_superuser("root", "root@example.com", OLD)
        for account in (admin, su):
            client = auth_client(account)
            self.assertEqual(self.change(client=client).status_code, 200, account.role)


class ConcurrentChangeTests(TransactionTestCase):

    def test_two_simultaneous_changes_with_the_same_old_password_cannot_both_win(self):
        cache.clear()
        user = make_user()
        results = [None, None]
        barrier = threading.Barrier(2)

        def attempt(index, new_password):
            try:
                barrier.wait(timeout=10)
                client = auth_client(user)
                results[index] = client.post(URL, {"old_password": OLD, "new_password": new_password}, format="json").status_code
            finally:
                connection.close()

        threads = [threading.Thread(target=attempt, args=(0, NEW)), threading.Thread(target=attempt, args=(1, "Copper-Lantern-5530"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(sorted(results), [200, 400])
        self.assertEqual(UserAuditLog.objects.filter(action="PASSWORD_CHANGED").count(), 1)