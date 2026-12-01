"""Races on account management, on real PostgreSQL."""
import threading

from django.db import connection
from django.test import TransactionTestCase
from rest_framework.authtoken.models import Token

from orders.tests.helpers import auth_client, make_user
from users.models import User, UserAuditLog

LIST = "/user/admin/users/"
STRONG = "Velvet-Orchid-7291"
STRONG_2 = "Copper-Lantern-5530"


def run_parallel(*funcs):
    barrier = threading.Barrier(len(funcs))
    results = [None] * len(funcs)

    def worker(index, func):
        try:
            barrier.wait(timeout=15)
            results[index] = func()
        except Exception as exc:  # noqa: BLE001
            results[index] = exc
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i, f)) for i, f in enumerate(funcs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive(), "thread hung"
    for r in results:
        assert not isinstance(r, Exception), f"unexpected exception: {r!r}"
    return results


class UserManagementRaceTests(TransactionTestCase):

    def setUp(self):
        self.superuser = User.objects.create_superuser("root", "root@example.com", "Root-Pass-48201")
        self.root = auth_client(self.superuser)

    def codes(self, responses):
        return sorted(r.status_code for r in responses)

    def create(self, **extra):
        body = {"username": "dup", "email": "dup@example.com", "password": STRONG, "role": "ADMIN", **extra}
        return lambda: self.root.post(LIST, body, format="json")

    def test_same_username_created_twice_gives_one_201_one_400(self):
        for i in range(4):
            responses = run_parallel(
                self.create(username=f"dup{i}", email=f"a{i}@example.com"),
                self.create(username=f"dup{i}", email=f"b{i}@example.com"),
            )
            self.assertEqual(self.codes(responses), [201, 400])
            self.assertEqual(User.objects.filter(username=f"dup{i}").count(), 1)
            self.assertEqual(UserAuditLog.objects.filter(target_username=f"dup{i}").count(), 1)

    def test_same_email_and_phone_created_twice(self):
        for i in range(3):
            responses = run_parallel(
                self.create(username=f"p{i}a", email=f"same{i}@example.com", phone_number=f"0171234567{i}"),
                self.create(username=f"p{i}b", email=f"SAME{i}@example.com", phone_number=f"0171234567{i}"),
            )
            self.assertEqual(self.codes(responses), [201, 400])

    def test_concurrent_conflicting_email_updates_one_wins(self):
        a, b = make_user(), make_user()
        url_a, url_b = f"{LIST}{a.pk}/", f"{LIST}{b.pk}/"
        responses = run_parallel(
            lambda: self.root.patch(url_a, {"email": "shared@example.com"}, format="json"),
            lambda: self.root.patch(url_b, {"email": "shared@example.com"}, format="json"),
        )
        self.assertEqual(self.codes(responses), [200, 400])
        self.assertEqual(User.objects.filter(email="shared@example.com").count(), 1)

    def test_role_change_racing_password_reset_leaves_no_valid_session(self):
        target = make_user()
        old_client = auth_client(target)
        responses = run_parallel(
            lambda: self.root.patch(f"{LIST}{target.pk}/", {"role": "ADMIN"}, format="json"),
            lambda: self.root.post(f"{LIST}{target.pk}/set-password/", {"new_password": STRONG_2}, format="json"),
        )
        self.assertEqual(self.codes(responses), [200, 200])
        target.refresh_from_db()
        self.assertEqual(target.role, "ADMIN")
        self.assertTrue(target.check_password(STRONG_2))
        self.assertFalse(Token.objects.filter(user=target).exists())
        self.assertEqual(old_client.get("/user/addresses/").status_code, 401)
        actions = sorted(UserAuditLog.objects.filter(target=target).values_list("action", flat=True))
        self.assertEqual(actions, ["PASSWORD_RESET", "ROLE_CHANGED"])

    def test_concurrent_identical_role_changes_audit_once(self):
        target = make_user()
        url = f"{LIST}{target.pk}/"
        responses = run_parallel(*[
            (lambda: self.root.patch(url, {"role": "ADMIN"}, format="json")) for _ in range(4)
        ])
        self.assertEqual(self.codes(responses), [200, 200, 200, 200])
        self.assertEqual(UserAuditLog.objects.filter(target=target, action="ROLE_CHANGED").count(), 1)