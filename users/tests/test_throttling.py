from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle

from orders.tests.helpers import auth_client, make_user

LOGIN = "/user/login/"
REGISTER = "/user/register/"
HIGH = "100000/min"


def rates(**overrides):
    base = {"anon": HIGH, "user": HIGH, "login": HIGH, "login_user": HIGH, "register": HIGH,
            "login_hour": HIGH, "login_user_hour": HIGH}
    base.update(overrides)
    return mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", base)


class ThrottleTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def login(self, username="alice", password="wrong", ip="10.0.0.1"):
        return APIClient().post(LOGIN, {"username": username, "password": password},
                                format="json", REMOTE_ADDR=ip)

    def register(self, n, ip="10.0.0.1"):
        return APIClient().post(REGISTER, {"username": f"newuser{n}", "email": f"n{n}@example.com",
                                        "password": "Velvet-Orchid-7291"}, format="json", REMOTE_ADDR=ip)


class LoginThrottleTests(ThrottleTestCase):

    def test_per_ip_limit_blocks_guessing_across_usernames(self):
        with rates(login="3/min"):
            codes = [self.login(username=f"user{i}").status_code for i in range(5)]
        self.assertEqual(codes, [401, 401, 401, 429, 429])

    def test_another_ip_is_not_affected(self):
        with rates(login="2/min"):
            for _ in range(3):
                self.login(ip="10.0.0.1")
            self.assertEqual(self.login(ip="10.0.0.1").status_code, 429)
            self.assertEqual(self.login(ip="10.0.0.2").status_code, 401)

    def test_per_username_limit_blocks_distributed_guessing(self):
        with rates(login_user="2/min"):
            codes = [self.login(username="alice", ip=f"10.0.1.{i}").status_code for i in range(4)]
        self.assertEqual(codes, [401, 401, 429, 429])

    def test_username_matching_ignores_case_and_surrounding_spaces(self):
        with rates(login_user="2/min"):
            self.login(username="Alice", ip="10.0.2.1")
            self.login(username=" alice ", ip="10.0.2.2")
            self.assertEqual(self.login(username="ALICE", ip="10.0.2.3").status_code, 429)

    def test_other_usernames_are_unaffected_by_one_locked_username(self):
        with rates(login_user="1/min"):
            self.login(username="alice", ip="10.0.3.1")
            self.assertEqual(self.login(username="alice", ip="10.0.3.2").status_code, 429)
            self.assertEqual(self.login(username="bob", ip="10.0.3.3").status_code, 401)

    def test_successful_logins_count_too(self):
        user = make_user()
        with rates(login_user="2/min"):
            codes = [self.login(user.username, "password12345", ip=f"10.0.4.{i}").status_code for i in range(3)]
        self.assertEqual(codes, [200, 200, 429])

    def test_throttled_response_shape_and_retry_after(self):
        with rates(login="1/min"):
            self.login()
            response = self.login()
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response)
        self.assertIn("throttled", response.json()["detail"].lower())

    def test_malformed_bodies_do_not_break_the_throttle(self):
        with rates(login_user="1/min", login="100/min"):
            for body in ([1, 2], "x", None, {"username": ["a"]}, {"username": 5}, {}):
                response = APIClient().post(LOGIN, body, format="json")
                self.assertEqual(response.status_code, 401, body)

    def test_the_limit_resets_after_the_window(self):
        clock = {"now": 1_000_000.0}
        with rates(login="2/min"), mock.patch.object(SimpleRateThrottle, "timer", lambda self: clock["now"]):
            self.login(); self.login()
            self.assertEqual(self.login().status_code, 429)
            clock["now"] += 61
            self.assertEqual(self.login().status_code, 401)


class RegistrationThrottleTests(ThrottleTestCase):

    def test_registration_is_limited_per_ip(self):
        with rates(register="2/hour"):
            codes = [self.register(i).status_code for i in range(4)]
        self.assertEqual(codes, [201, 201, 429, 429])

    def test_another_ip_can_still_register(self):
        with rates(register="1/hour"):
            self.register(1)
            self.assertEqual(self.register(2).status_code, 429)
            self.assertEqual(self.register(3, ip="10.0.9.9").status_code, 201)

    def test_login_and_registration_limits_are_independent(self):
        with rates(register="1/hour", login="100/min"):
            self.register(1)
            self.assertEqual(self.login().status_code, 401)


class GlobalThrottleTests(ThrottleTestCase):

    def test_anonymous_clients_have_a_rate_limit(self):
        with rates(anon="3/min"):
            codes = [APIClient().get("/api/products/", REMOTE_ADDR="10.0.5.1").status_code for _ in range(5)]
        self.assertEqual(codes, [200, 200, 200, 429, 429])

    def test_signed_in_users_are_limited_per_account_not_per_ip(self):
        first, second = make_user(), make_user()
        with rates(user="2/min"):
            a = [auth_client(first).get("/user/addresses/", REMOTE_ADDR="10.0.6.1").status_code for _ in range(3)]
            b = auth_client(second).get("/user/addresses/", REMOTE_ADDR="10.0.6.1").status_code
        self.assertEqual(a, [200, 200, 429])
        self.assertEqual(b, 200)

    def test_exhausting_the_anonymous_limit_does_not_block_signed_in_users(self):
        user = make_user()
        with rates(anon="1/min", user="100/min"):
            APIClient().get("/api/products/", REMOTE_ADDR="10.0.7.1")
            self.assertEqual(APIClient().get("/api/products/", REMOTE_ADDR="10.0.7.1").status_code, 429)
            self.assertEqual(auth_client(user).get("/user/addresses/", REMOTE_ADDR="10.0.7.1").status_code, 200)