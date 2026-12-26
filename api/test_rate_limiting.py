"""Rate limiting: semantics, correctness under parallel requests, failure
behaviour, and that every throttled endpoint really is limited."""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest import mock, skipUnless

from django.conf import settings
from django.core.cache import cache, caches
from django.test import SimpleTestCase, TestCase
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

import config.throttling as throttling
import orders.throttles   # noqa: F401  (imported so every throttle class is registered)
import payments.throttles  # noqa: F401
import products.throttles  # noqa: F401
import users.throttles     # noqa: F401
from config.throttling import (
    AnonThrottle, BodyFieldThrottle, FixedWindowThrottle, IPScopeThrottle,
    UserScopeThrottle, UserThrottle,
)
from orders.tests.helpers import add_to_cart, auth_client, make_address, make_product, make_user
from products.tests.test_image_api import ImageApiBase, make_file

HIGH = "1000000/min"
SCOPES = ("anon", "user", "login", "login_user", "login_hour", "login_user_hour", "register",
          "payment_initiate", "payment_callback", "password_change", "password_forgot_ip",
          "password_forgot_email", "password_reset", "checkout", "image_upload")


def rates(**overrides):
    base = {scope: HIGH for scope in SCOPES}
    base["probe"] = HIGH
    base.update(overrides)
    return mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", base)


class ProbeThrottle(IPScopeThrottle):
    scope = "probe"


class ProbeView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ProbeThrottle]

    def get(self, request):
        return Response({"ok": True})


def hit(ip="10.0.0.1"):
    return ProbeView.as_view()(APIRequestFactory().get("/probe/", REMOTE_ADDR=ip))


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def patch(self):
        return mock.patch.object(SimpleRateThrottle, "timer", lambda throttle: self.now)


class FixedWindowTests(SimpleTestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_the_limit_is_enforced_and_resets_with_the_next_window(self):
        clock = Clock(now=1_000_000.0 - (1_000_000.0 % 60))            # start of a window
        with rates(probe="3/min"), clock.patch():
            codes = [hit().status_code for _ in range(5)]
            clock.now += 61
            after = hit().status_code
        self.assertEqual(codes, [200, 200, 200, 429, 429])
        self.assertEqual(after, 200)

    def test_a_flood_of_blocked_requests_does_not_carry_into_the_next_window(self):
        clock = Clock(now=1_000_000.0 - (1_000_000.0 % 60))
        with rates(probe="2/min"), clock.patch():
            for _ in range(60):                                           # hammering a blocked endpoint
                hit()
            clock.now += 60
            self.assertEqual([hit().status_code for _ in range(3)], [200, 200, 429])

    def test_retry_after_tells_the_truth(self):
        with rates(probe="1/min"):
            for now, expected in ((960.0, "60"), (1000.0, "20"), (1019.4, "1")):    # window is 960-1020
                cache.clear()
                with Clock(now).patch():
                    hit()
                    response = hit()
                self.assertEqual(response.status_code, 429)
                self.assertEqual(response["Retry-After"], expected, now)

    def test_each_client_has_its_own_counter(self):
        with rates(probe="2/min"):
            self.assertEqual([hit("10.0.0.1").status_code for _ in range(3)], [200, 200, 429])
            self.assertEqual([hit("10.0.0.2").status_code for _ in range(3)], [200, 200, 429])

    def test_parallel_requests_cannot_slip_past_the_limit(self):
        with rates(probe="10/min"):
            with ThreadPoolExecutor(max_workers=16) as pool:
                results = list(pool.map(lambda _: hit("10.9.9.9").status_code, range(80)))
        self.assertEqual(results.count(200), 10)
        self.assertEqual(results.count(429), 70)


class SlowCache:
    """Pauses before every operation so concurrent threads really interleave.

    Without this the race a non-atomic counter allows is too rare to see."""

    def __init__(self, backend, delay=0.003):
        self._backend = backend
        self._delay = delay

    def __getattr__(self, name):
        attribute = getattr(self._backend, name)

        if not callable(attribute):
            return attribute

        def paused(*args, **kwargs):
            time.sleep(self._delay)
            return attribute(*args, **kwargs)

        return paused


class BrokenCache:
    """Behaves like a Redis that has gone away."""

    def add(self, *args, **kwargs):
        raise ConnectionError("redis is down")

    incr = decr = get = set = add


class AtomicityTests(SimpleTestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_the_limit_holds_even_when_every_cache_call_is_slow_and_requests_overlap(self):
        with rates(probe="10/min"), mock.patch.object(FixedWindowThrottle, "cache", SlowCache(cache)):
            with ThreadPoolExecutor(max_workers=24) as pool:
                results = list(pool.map(lambda _: hit("10.3.3.3").status_code, range(96)))
        self.assertEqual(results.count(200), 10)
        self.assertEqual(results.count(429), 86)


class FailureBehaviourTests(SimpleTestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch.object(throttling, "_last_warning", None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_unreachable_cache_fails_open_and_is_logged_once_a_minute(self):
        with rates(probe="1/min"), mock.patch.object(FixedWindowThrottle, "cache", BrokenCache()):
            with self.assertLogs("config.throttling", "ERROR") as logs:
                codes = [hit().status_code for _ in range(5)]            # far over the limit, still served
            self.assertEqual(codes, [200] * 5)
            self.assertEqual(len(logs.output), 1)
            self.assertIn("NOT being enforced", logs.output[0])
            with self.assertNoLogs("config.throttling", "ERROR"):
                hit()                                                     # no log flood

    def test_a_real_redis_that_is_not_there_does_not_hang_or_break_requests(self):
        from django.core.cache.backends.redis import RedisCache
        dead = RedisCache("redis://127.0.0.1:9/0", {"OPTIONS": {"socket_connect_timeout": 1, "socket_timeout": 1}})
        started = time.monotonic()
        with rates(probe="1/min"), mock.patch.object(FixedWindowThrottle, "cache", dead), \
                self.assertLogs("config.throttling", "ERROR"):
            codes = [hit().status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 200])
        self.assertLess(time.monotonic() - started, 6)


class WhoIsLimitedTests(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = APIRequestFactory()
        self.user = make_user()

    def key(self, throttle_class, user=None, data=None, ip="10.1.2.3"):
        from rest_framework.request import Request
        request = Request(self.factory.post("/x/", data or {}, format="json", REMOTE_ADDR=ip),
                          parsers=[JSONParser()])
        if user:
            force_authenticate(request, user=user)
            request.user = user
        with rates():
            return throttle_class().get_cache_key(request, None)

    def test_user_scoped_throttles_ignore_anonymous_requests(self):
        class T(UserScopeThrottle):
            scope = "probe"
        self.assertIsNone(self.key(T))
        self.assertEqual(self.key(T, user=self.user), f"throttle_probe_{self.user.pk}")

    def test_ip_scoped_throttles_use_the_client_address(self):
        class T(IPScopeThrottle):
            scope = "probe"
        self.assertEqual(self.key(T, ip="10.7.7.7"), "throttle_probe_10.7.7.7")

    def test_body_field_throttles_hash_and_normalise_the_value(self):
        class T(BodyFieldThrottle):
            scope = "probe"
            field = "username"
        a = self.key(T, data={"username": "Alice"})
        self.assertEqual(a, self.key(T, data={"username": "  alice  "}))
        self.assertNotIn("alice", a.lower())
        self.assertNotEqual(a, self.key(T, data={"username": "bob"}))
        for bad in ({}, {"username": ""}, {"username": "   "}, {"username": 5}, {"username": ["a"]}, {"username": None}):
            self.assertIsNone(self.key(T, data=bad), bad)

    def test_the_project_defaults_split_anonymous_and_signed_in_clients(self):
        self.assertEqual(self.key(AnonThrottle, ip="10.5.5.5"), "throttle_anon_10.5.5.5")
        self.assertIsNone(self.key(AnonThrottle, user=self.user))
        self.assertEqual(self.key(UserThrottle, user=self.user), f"throttle_user_{self.user.pk}")
        self.assertEqual(self.key(UserThrottle, ip="10.5.5.5"), "throttle_user_10.5.5.5")


class ConfigurationTests(SimpleTestCase):

    def all_throttles(self):
        found, queue = set(), [FixedWindowThrottle]
        while queue:
            for sub in queue.pop().__subclasses__():
                found.add(sub)
                queue.append(sub)
        return found

    def test_every_project_throttle_has_a_configured_rate(self):
        """A scope without a rate would raise ImproperlyConfigured at request time."""
        configured = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
        scopes = {t.scope for t in self.all_throttles() if getattr(t, "scope", None) and t.__module__.split(".")[0] != "api"}
        self.assertTrue({"login", "login_hour", "login_user", "login_user_hour", "checkout", "image_upload", "anon", "user"} <= scopes)
        self.assertEqual(sorted(s for s in scopes if s not in configured), [])

    def test_the_default_throttles_are_the_atomic_ones(self):
        self.assertEqual(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"],
                         ["config.throttling.AnonThrottle", "config.throttling.UserThrottle"])

    def test_the_project_never_uses_drfs_history_based_throttles(self):
        for cls in self.all_throttles():
            self.assertTrue(issubclass(cls, FixedWindowThrottle))
            self.assertIs(cls.allow_request, FixedWindowThrottle.allow_request)


class EndpointLimitTests(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def login(self, username="alice", ip="10.0.0.1"):
        return APIClient().post("/user/login/", {"username": username, "password": "wrong"}, format="json", REMOTE_ADDR=ip)

    def test_login_has_per_hour_caps_as_well_as_per_minute_caps(self):
        with rates(login_user_hour="3/hour"):
            codes = [self.login(ip=f"10.0.1.{i}").status_code for i in range(5)]       # many IPs, one username
        self.assertEqual(codes, [401, 401, 401, 429, 429])
        with rates(login_hour="3/hour"):
            codes = [self.login(username=f"user{i}", ip="10.0.2.2").status_code for i in range(5)]
        self.assertEqual(codes, [401, 401, 401, 429, 429])

    def test_a_request_blocked_by_the_minute_limit_is_not_charged_to_the_hour_limit(self):
        hour_start = 1_000_000.0 - (1_000_000.0 % 3600) + 10
        clock = Clock(now=hour_start)
        with rates(login_user="2/min", login_user_hour="3/hour"), clock.patch():
            first_minute = [self.login(ip=f"10.0.5.{i}").status_code for i in range(12)]
            clock.now += 61
            next_minute = [self.login(ip="10.0.5.200").status_code for _ in range(2)]
        self.assertEqual(first_minute, [401, 401] + [429] * 10)      # a flood of retries...
        self.assertEqual(next_minute, [401, 429])                    # ...spent only the 2 allowed attempts of the hour's 3

    def test_a_throttled_login_says_when_to_retry(self):
        with rates(login="1/min"):
            self.login(ip="10.0.3.3")
            response = self.login(ip="10.0.3.3")
        self.assertEqual(response.status_code, 429)
        self.assertTrue(1 <= int(response["Retry-After"]) <= 60)

    def test_checkout_is_limited_per_user_on_top_of_the_global_limit(self):
        customer, other = make_user(), make_user()
        post = lambda user: auth_client(user).post("/api/orders/checkout/", {"address_id": 1}, format="json")
        with rates(checkout="2/min"):
            self.assertEqual([post(customer).status_code for _ in range(3)], [400, 400, 429])   # 400: no such address
            self.assertEqual(post(other).status_code, 400)                                       # someone else is unaffected
        cache.clear()
        with rates(user="2/min"):
            self.assertEqual([post(customer).status_code for _ in range(3)], [400, 400, 429])   # the global limit still applies

    def test_a_blocked_checkout_never_reaches_the_order_code(self):
        customer = make_user()
        add_to_cart(customer, make_product(stock="10"), 1)
        address = make_address(customer)
        with rates(checkout="1/min"):
            first = auth_client(customer).post("/api/orders/checkout/", {"address_id": address.pk}, format="json")
            second = auth_client(customer).post("/api/orders/checkout/", {"address_id": address.pk}, format="json")
        self.assertEqual((first.status_code, second.status_code), (201, 429))


class ImageUploadLimitTests(ImageApiBase):

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def test_uploads_and_bulk_uploads_share_one_per_user_limit(self):
        with rates(image_upload="3/min"):
            self.assertEqual(self.upload().status_code, 201)
            bulk = self.admin.post(self.bulk_url, {"images": [make_file("a.jpg")]}, format="multipart")
            self.assertEqual(bulk.status_code, 207)
            third = self.upload()
            fourth = self.upload()
        self.assertEqual((third.status_code, fourth.status_code), (201, 429))
        self.assertIn("Retry-After", fourth)

    def test_reading_the_catalogue_is_not_affected(self):
        with rates(image_upload="1/min"):
            self.upload(); self.upload()
            self.assertEqual(APIClient().get("/api/products/").status_code, 200)


@skipUnless(os.environ.get("TEST_REDIS_URL"), "set TEST_REDIS_URL to run the Redis tests")
class RedisTests(SimpleTestCase):
    """The same guarantees against a real Redis server."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_the_configured_cache_is_redis_with_a_prefix_and_timeouts(self):
        from django.core.cache.backends.redis import RedisCache
        self.assertIsInstance(caches["default"], RedisCache)
        self.assertEqual(settings.CACHES["default"]["KEY_PREFIX"], "dreamcolors")
        self.assertEqual(settings.CACHES["default"]["OPTIONS"]["socket_timeout"], 1)

    def test_parallel_requests_cannot_slip_past_the_limit(self):
        with rates(probe="10/min"):
            with ThreadPoolExecutor(max_workers=16) as pool:
                results = list(pool.map(lambda _: hit("10.8.8.8").status_code, range(80)))
        self.assertEqual(results.count(200), 10)

    def test_two_worker_processes_share_one_counter(self):
        """Each 'worker' has its own connection; the limit is still global."""
        from django.core.cache.backends.redis import RedisCache
        params = dict(settings.CACHES["default"])
        worker_a = RedisCache(params["LOCATION"], params)
        worker_b = RedisCache(params["LOCATION"], params)
        results = []
        with rates(probe="4/min"):
            for i in range(8):
                with mock.patch.object(FixedWindowThrottle, "cache", worker_a if i % 2 == 0 else worker_b):
                    results.append(hit("10.6.6.6").status_code)
        self.assertEqual(results, [200] * 4 + [429] * 4)

    def test_counters_expire_on_their_own(self):
        with rates(probe="1/min"):
            hit("10.4.4.4")
        keys = [k for k in cache._cache.get_client().keys("*throttle_probe_10.4.4.4*")]
        self.assertEqual(len(keys), 1)
        ttl = cache._cache.get_client().ttl(keys[0])
        self.assertTrue(0 < ttl <= 61, ttl)