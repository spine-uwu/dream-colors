from datetime import datetime, timedelta

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from orders.tests.helpers import make_admin, make_user

ADDRESSES = "/user/addresses/"
LOGIN = "/user/login/"
PASSWORD = "password12345"   # helper users are created with this password


def client_for(token):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
    return client


def age(token, **delta):
    Token.objects.filter(pk=token.key).update(created=timezone.now() - timedelta(**delta))
    token.refresh_from_db()


class TokenExpiryTests(TestCase):

    def setUp(self):
        self.user = make_user()
        self.token = Token.objects.create(user=self.user)

    def test_a_fresh_token_works(self):
        self.assertEqual(client_for(self.token).get(ADDRESSES).status_code, 200)

    def test_a_token_older_than_the_lifetime_is_rejected_and_deleted(self):
        age(self.token, days=14, minutes=1)
        response = client_for(self.token).get(ADDRESSES)
        self.assertEqual(response.status_code, 401)
        self.assertIn("expired", response.json()["detail"].lower())
        self.assertFalse(Token.objects.filter(pk=self.token.key).exists())

    def test_boundary(self):
        age(self.token, days=13, hours=23, minutes=59)
        self.assertEqual(client_for(self.token).get(ADDRESSES).status_code, 200)

    @override_settings(AUTH_TOKEN_TTL_DAYS=1)
    def test_the_lifetime_is_configurable(self):
        age(self.token, days=2)
        self.assertEqual(client_for(self.token).get(ADDRESSES).status_code, 401)

    @override_settings(AUTH_TOKEN_TTL_DAYS=30)
    def test_a_longer_lifetime_keeps_older_tokens_valid(self):
        age(self.token, days=20)
        self.assertEqual(client_for(self.token).get(ADDRESSES).status_code, 200)

    def test_an_expired_token_is_rejected_everywhere_including_admin_and_logout(self):
        admin = make_admin()
        admin_token = Token.objects.create(user=admin)
        age(admin_token, days=15)
        client = client_for(admin_token)
        self.assertEqual(client.get("/api/orders/admin/").status_code, 401)
        self.assertEqual(client.post("/user/logout/").status_code, 401)

    def test_garbage_and_inactive_tokens_are_rejected(self):
        bad = APIClient()
        bad.credentials(HTTP_AUTHORIZATION="Token garbage")
        self.assertEqual(bad.get(ADDRESSES).status_code, 401)
        self.user.is_active = False
        self.user.save()
        self.assertEqual(client_for(self.token).get(ADDRESSES).status_code, 401)


class LoginTokenTests(TestCase):

    def setUp(self):
        self.user = make_user()

    def login(self, **extra):
        return APIClient().post(LOGIN, {"username": self.user.username, "password": PASSWORD, **extra}, format="json")

    def test_login_reuses_a_valid_token(self):
        first = self.login().json()["token"]
        second = self.login().json()["token"]
        self.assertEqual(first, second)
        self.assertEqual(Token.objects.filter(user=self.user).count(), 1)

    def test_login_issues_a_new_token_after_expiry_and_removes_the_old_one(self):
        old = Token.objects.create(user=self.user)
        age(old, days=20)
        data = self.login().json()
        self.assertNotEqual(data["token"], old.key)
        self.assertFalse(Token.objects.filter(pk=old.key).exists())
        self.assertEqual(client_for(Token.objects.get(user=self.user)).get(ADDRESSES).status_code, 200)

    def test_login_reports_when_the_token_expires(self):
        data = self.login().json()
        token = Token.objects.get(key=data["token"])
        expires_at = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
        self.assertEqual(expires_at, token.created + timedelta(days=14))

    def test_wrong_credentials_are_401(self):
        self.assertEqual(self.login(password="wrong").status_code, 401)
        self.assertEqual(APIClient().post(LOGIN, {"username": "nobody", "password": "x"}, format="json").status_code, 401)

    def test_malformed_bodies_are_401_not_500(self):
        client = APIClient()
        bodies = [
            [1, 2, 3], "text", None, {}, {"username": self.user.username}, {"password": PASSWORD},
            {"username": {"$ne": ""}, "password": PASSWORD}, {"username": self.user.username, "password": 12345},
            {"username": ["a"], "password": ["b"]}, {"username": None, "password": None},
        ]
        for body in bodies:
            response = client.post(LOGIN, body, format="json")
            self.assertEqual(response.status_code, 401, body)

    def test_inactive_users_cannot_log_in(self):
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.login().status_code, 401)