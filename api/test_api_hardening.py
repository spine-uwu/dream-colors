from unittest import mock

from django.db import OperationalError
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from orders.tests.helpers import auth_client, make_user


class HealthTests(TestCase):

    def test_liveness(self):
        response = APIClient().get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_readiness_reports_the_database(self):
        response = APIClient().get("/health/ready/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ready", "database": "ok"})

    def test_readiness_is_503_when_the_database_is_down_and_leaks_nothing(self):
        broken = mock.MagicMock()
        broken.cursor.side_effect = OperationalError("could not connect: password=hunter2 host=10.1.2.3")
        with mock.patch("api.views.connection", broken), self.assertLogs("api.views", "ERROR"):
            response = APIClient().get("/health/ready/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable", "database": "error"})
        self.assertNotIn("hunter2", response.content.decode())
        self.assertNotIn("10.1.2.3", response.content.decode())

    def test_health_ignores_credentials_and_is_never_throttled(self):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Token not-a-real-token")
        rates = {"anon": "1/min", "user": "1/min", "login": "1/min", "login_user": "1/min", "register": "1/min"}
        with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", rates):
            for _ in range(5):
                self.assertEqual(client.get("/health/").status_code, 200)
                self.assertEqual(client.get("/health/ready/").status_code, 200)


class JsonErrorTests(TestCase):

    def test_unknown_url_is_a_json_404(self):
        response = APIClient().get("/no/such/path/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(response.json(), {"detail": "Not found."})

    def test_unhandled_errors_are_a_json_500_without_details(self):
        client = APIClient(raise_request_exception=False)
        with mock.patch("api.views.HealthView.get", side_effect=RuntimeError("secret internals: db password")), \
                self.assertLogs("django.request", "ERROR"):
            response = client.get("/health/")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Internal server error."})
        self.assertNotIn("secret", response.content.decode())


class SecurityHeaderTests(TestCase):

    def test_browser_hardening_headers_are_sent(self):
        response = APIClient().get("/health/")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertEqual(response["Referrer-Policy"], "same-origin")


@override_settings(CORS_ALLOWED_ORIGINS=["https://shop.example.com"])
class CorsTests(TestCase):

    def test_an_allowed_origin_gets_the_header(self):
        response = APIClient().get("/api/products/", HTTP_ORIGIN="https://shop.example.com")
        self.assertEqual(response["Access-Control-Allow-Origin"], "https://shop.example.com")
        self.assertNotIn("Access-Control-Allow-Credentials", response)

    def test_other_origins_get_nothing(self):
        for origin in ("https://evil.example.com", "http://shop.example.com", "https://shop.example.com.evil.io"):
            response = APIClient().get("/api/products/", HTTP_ORIGIN=origin)
            self.assertNotIn("Access-Control-Allow-Origin", response, origin)

    def test_preflight_allows_the_authorization_header(self):
        response = APIClient().options(
            "/api/orders/my/",
            HTTP_ORIGIN="https://shop.example.com",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization,content-type",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Access-Control-Allow-Origin"], "https://shop.example.com")
        allowed = response["Access-Control-Allow-Headers"].lower()
        self.assertIn("authorization", allowed)
        self.assertIn("content-type", allowed)

    def test_preflight_from_an_unknown_origin_is_not_granted(self):
        response = APIClient().options(
            "/api/orders/my/", HTTP_ORIGIN="https://evil.example.com",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization")
        self.assertNotIn("Access-Control-Allow-Origin", response)


class PrivateByDefaultTests(SimpleTestCase):

    class Unlabelled(APIView):
        """A view written without permission_classes."""

        def get(self, request):
            return Response({"secret": 1})

    def test_anonymous_requests_to_an_unlabelled_view_are_rejected(self):
        request = APIRequestFactory().get("/x/")
        response = self.Unlabelled.as_view()(request)
        self.assertEqual(response.status_code, 401)

    def test_the_default_permission_is_authenticated(self):
        self.assertEqual(self.Unlabelled.permission_classes, [IsAuthenticated])