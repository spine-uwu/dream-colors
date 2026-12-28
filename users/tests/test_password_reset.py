import re
import threading
from unittest import mock
from urllib.parse import parse_qs, urlsplit
from api.throttle_testing import throttle_rates as all_rates
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from orders.tests.helpers import auth_client, make_user
from users.models import User, UserAuditLog
from users.passwords import INVALID_LINK

from .test_password_change import all_rates

FORGOT = "/user/password/forgot/"
RESET = "/user/password/reset/"
LOGIN = "/user/login/"
OLD = "password12345"
NEW = "Velvet-Orchid-7291"
GENERIC = {"detail": "If an account exists for that email, a reset link has been sent."}
FRONTEND = "http://localhost:5173/reset-password"


def link_from(message):
    url = re.search(r"https?://\S+", message.body).group(0)
    query = parse_qs(urlsplit(url).query)
    return url, query["uid"][0], query["token"][0]


class ResetCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = make_user(first_name="Nadia")
        self.client = APIClient()

    def forgot(self, email=None, **kwargs):
        return self.client.post(FORGOT, {"email": email or self.user.email}, format="json", **kwargs)

    def reset(self, uid, token, password=NEW, **kwargs):
        return self.client.post(RESET, {"uid": uid, "token": token, "new_password": password}, format="json", **kwargs)

    def emailed_link(self, user=None):
        mail.outbox.clear()
        self.forgot((user or self.user).email)
        return link_from(mail.outbox[-1])

    def login(self, password, user=None):
        return APIClient().post(LOGIN, {"username": (user or self.user).username, "password": password}, format="json")


class ForgotPasswordTests(ResetCase):

    def test_an_existing_account_is_emailed_a_working_link(self):
        response = self.forgot()
        self.assertEqual((response.status_code, response.json()), (200, GENERIC))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [self.user.email])
        self.assertIn("Nadia", message.body)
        self.assertIn("60 minutes", message.body)
        url, uid, token = link_from(message)
        self.assertTrue(url.startswith(FRONTEND + "?"))
        self.assertEqual(uid, urlsafe_base64_encode(force_bytes(self.user.pk)))
        self.assertTrue(default_token_generator.check_token(self.user, token))

    def test_the_answer_is_identical_whether_or_not_the_account_exists(self):
        inactive = make_user()
        User.objects.filter(pk=inactive.pk).update(is_active=False)
        answers = []
        for email in (self.user.email, "nobody@example.com", inactive.email):
            response = self.forgot(email)
            answers.append((response.status_code, response.json(), response["Content-Type"]))
        self.assertEqual(len(set(map(str, answers))), 1)
        self.assertEqual(len(mail.outbox), 1)                              # only the real, active account was emailed
        self.assertEqual(mail.outbox[0].to, [self.user.email])

    def test_email_matching_ignores_case_and_surrounding_spaces(self):
        self.forgot("  " + self.user.email.upper() + "  ")
        self.assertEqual(len(mail.outbox), 1)

    def test_malformed_input_is_rejected(self):
        for body in ({}, {"email": ""}, {"email": "not-an-email"}, {"email": "a" * 300 + "@example.com"}, {"email": None}):
            self.assertEqual(self.client.post(FORGOT, body, format="json").status_code, 400, body)
        self.assertEqual(len(mail.outbox), 0)

    def test_every_kind_of_account_can_reset_by_email(self):
        admin = make_user(role=User.Role.ADMIN)
        su = User.objects.create_superuser("root", "root@example.com", OLD)
        for account in (admin, su):
            mail.outbox.clear()
            self.forgot(account.email)
            self.assertEqual(len(mail.outbox), 1, account.role)

    def test_a_mail_server_problem_is_invisible_to_the_caller_and_logged_without_the_address(self):
        with mock.patch("users.passwords.send_mail", side_effect=OSError("smtp down")), self.assertLogs("users.passwords", "ERROR") as logs:
            response = self.forgot()
        self.assertEqual((response.status_code, response.json()), (200, GENERIC))
        self.assertNotIn(self.user.email, "\n".join(logs.output))

    def test_the_response_never_contains_the_link_or_token(self):
        body = self.forgot().content.decode()
        self.assertNotIn("token", body.lower())
        self.assertNotIn("uid", body.lower())

    def test_requests_are_limited_per_email_address_across_ips(self):
        with all_rates(password_forgot_email="2/hour"):
            codes = [self.forgot(REMOTE_ADDR=f"10.0.0.{i}").status_code for i in range(3)]
            other = self.forgot("someone.else@example.com", REMOTE_ADDR="10.0.0.9").status_code
        self.assertEqual(codes, [200, 200, 429])
        self.assertEqual(other, 200)
        self.assertEqual(len(mail.outbox), 2)

    def test_requests_are_limited_per_ip_address(self):
        with all_rates(password_forgot_ip="2/hour"):
            codes = [self.forgot(f"user{i}@example.com", REMOTE_ADDR="10.1.1.1").status_code for i in range(3)]
            other = self.forgot("user9@example.com", REMOTE_ADDR="10.1.1.2").status_code
        self.assertEqual(codes, [200, 200, 429])
        self.assertEqual(other, 200)

    def test_no_login_is_needed_and_bad_credentials_are_ignored(self):
        self.client.credentials(HTTP_AUTHORIZATION="Token garbage")
        self.assertEqual(self.forgot().status_code, 200)


class ResetPasswordTests(ResetCase):

    def test_the_whole_flow(self):
        Token.objects.create(user=self.user)                                  # an existing session
        _, uid, token = self.emailed_link()
        mail.outbox.clear()
        response = self.reset(uid, token)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Token.objects.filter(user=self.user).exists())        # signed out everywhere; a reset does not log anyone in
        self.assertEqual(self.login(NEW).status_code, 200)
        self.assertEqual(self.login(OLD).status_code, 401)
        entry = UserAuditLog.objects.get()
        self.assertEqual((entry.action, entry.actor, entry.target), ("PASSWORD_RESET_BY_USER", self.user, self.user))
        self.assertEqual(len(mail.outbox), 1)                                 # the "your password was changed" notice
        self.assertNotIn(NEW, mail.outbox[0].body)

    def test_every_existing_session_is_signed_out(self):
        old_client = auth_client(self.user)
        self.assertEqual(old_client.get("/user/addresses/").status_code, 200)
        _, uid, token = self.emailed_link()
        self.reset(uid, token)
        self.assertEqual(old_client.get("/user/addresses/").status_code, 401)

    def test_a_link_works_only_once(self):
        _, uid, token = self.emailed_link()
        self.assertEqual(self.reset(uid, token).status_code, 200)
        again = self.reset(uid, token, password="Copper-Lantern-5530")
        self.assertEqual((again.status_code, again.json()), (400, {"detail": INVALID_LINK}))
        self.assertEqual(self.login(NEW).status_code, 200)                    # the second attempt changed nothing

    def test_links_expire(self):
        _, uid, token = self.emailed_link()
        with override_settings(PASSWORD_RESET_TIMEOUT=-1):
            response = self.reset(uid, token)
        self.assertEqual((response.status_code, response.json()), (400, {"detail": INVALID_LINK}))
        self.assertEqual(self.login(OLD).status_code, 200)

    def test_every_kind_of_bad_link_gets_the_same_answer(self):
        _, uid, token = self.emailed_link()
        other = make_user()
        _, other_uid, other_token = self.emailed_link(other)
        inactive = make_user()
        _, inactive_uid, inactive_token = self.emailed_link(inactive)
        User.objects.filter(pk=inactive.pk).update(is_active=False)
        gone = make_user()
        _, gone_uid, gone_token = self.emailed_link(gone)
        User.objects.filter(pk=gone.pk).delete()
        cases = {
            "tampered token": (uid, token[:-1] + ("a" if token[-1] != "a" else "b")),
            "someone else's token": (uid, other_token),
            "token for another uid": (other_uid, token),
            "garbage token": (uid, "not-a-token"),
            "garbage uid": ("!!!", token), "empty-looking uid": ("AAAA", token), "non-numeric uid": (urlsafe_base64_encode(b"abc"), token),
            "huge uid": ("A" * 39, token), "inactive account": (inactive_uid, inactive_token),
            "deleted account": (gone_uid, gone_token), "unknown account": (urlsafe_base64_encode(b"999999"), token),
        }
        for label, (u, t) in cases.items():
            response = self.reset(u, t)
            self.assertEqual((response.status_code, response.json()), (400, {"detail": INVALID_LINK}), label)
        self.assertEqual(self.login(OLD).status_code, 200)                    # nothing changed for anyone

    def test_a_bad_link_is_reported_before_the_password_is_even_looked_at(self):
        """Someone without a valid link must learn nothing, not even the password rules."""
        _, uid, _ = self.emailed_link()
        for password in ("12345678", "x", NEW):
            response = self.reset(uid, "not-a-valid-token", password=password)
            self.assertEqual((response.status_code, response.json()), (400, {"detail": INVALID_LINK}), password)

    def test_missing_or_oversized_fields_are_rejected(self):
        for body in ({}, {"uid": "x"}, {"uid": "x", "token": "y"}, {"uid": "x" * 41, "token": "y", "new_password": NEW},
                     {"uid": "x", "token": "y" * 101, "new_password": NEW}):
            self.assertEqual(self.client.post(RESET, body, format="json").status_code, 400, body)

    def test_weak_passwords_are_rejected_without_using_up_the_link(self):
        _, uid, token = self.emailed_link()
        for weak in ("12345678", "password", "short", "qwertyuiop", self.user.username):
            response = self.reset(uid, token, password=weak)
            self.assertEqual(response.status_code, 400, weak)
            self.assertIn("new_password", response.json())
        self.assertEqual(self.login(OLD).status_code, 200)
        self.assertEqual(self.reset(uid, token).status_code, 200)             # the same link still works with a good password

    def test_a_new_request_does_not_cancel_older_links_but_using_one_cancels_the_rest(self):
        _, uid, first = self.emailed_link()
        _, _, second = self.emailed_link()
        self.assertEqual(self.reset(uid, second).status_code, 200)
        self.assertEqual(self.reset(uid, first, password="Copper-Lantern-5530").status_code, 400)

    def test_changing_the_password_or_email_by_other_means_invalidates_outstanding_links(self):
        _, uid, token = self.emailed_link()
        auth_client(self.user).post("/user/password/change/", {"old_password": OLD, "new_password": NEW}, format="json")
        self.assertEqual(self.reset(uid, token, password="Copper-Lantern-5530").status_code, 400)
        _, uid, token = self.emailed_link()
        User.objects.filter(pk=self.user.pk).update(email="changed@example.com")
        self.assertEqual(self.reset(uid, token, password="Copper-Lantern-5530").status_code, 400)

    def test_every_kind_of_account_can_complete_a_reset(self):
        admin = make_user(role=User.Role.ADMIN)
        su = User.objects.create_superuser("root", "root@example.com", OLD)
        for account in (admin, su):
            _, uid, token = self.emailed_link(account)
            self.assertEqual(self.reset(uid, token).status_code, 200, account.role)
            self.assertEqual(self.login(NEW, account).status_code, 200)
            self.assertEqual(self.login(OLD, account).status_code, 401)

    def test_reset_attempts_are_rate_limited_per_ip(self):
        with all_rates(password_reset="2/hour"):
            codes = [self.reset("x", "y", REMOTE_ADDR="10.2.2.2").status_code for _ in range(3)]
            other = self.reset("x", "y", REMOTE_ADDR="10.2.2.3").status_code
        self.assertEqual(codes, [400, 400, 429])
        self.assertEqual(other, 400)

    def test_a_mail_server_problem_does_not_undo_the_reset(self):
        _, uid, token = self.emailed_link()
        with mock.patch("users.passwords.send_mail", side_effect=OSError("smtp down")), self.assertLogs("users.passwords", "ERROR"):
            response = self.reset(uid, token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.login(NEW).status_code, 200)

    def test_the_link_base_and_lifetime_follow_settings(self):
        with override_settings(PASSWORD_RESET_FRONTEND_URL="https://shop.example.com/reset?lang=bn", PASSWORD_RESET_TIMEOUT=1800):
            mail.outbox.clear()
            self.forgot()
        message = mail.outbox[0]
        self.assertIn("https://shop.example.com/reset?lang=bn&uid=", message.body)
        self.assertIn("30 minutes", message.body)


class ConcurrentResetTests(TransactionTestCase):

    def test_two_simultaneous_resets_with_one_link_cannot_both_win(self):
        cache.clear()
        user = make_user()
        mail.outbox.clear()
        APIClient().post(FORGOT, {"email": user.email}, format="json")
        _, uid, token = link_from(mail.outbox[0])
        results = [None, None]
        barrier = threading.Barrier(2)

        def attempt(index, password):
            try:
                barrier.wait(timeout=10)
                results[index] = APIClient().post(RESET, {"uid": uid, "token": token, "new_password": password}, format="json").status_code
            finally:
                connection.close()

        threads = [threading.Thread(target=attempt, args=(0, NEW)), threading.Thread(target=attempt, args=(1, "Copper-Lantern-5530"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(sorted(results), [200, 400])
        self.assertEqual(UserAuditLog.objects.filter(action="PASSWORD_RESET_BY_USER").count(), 1)