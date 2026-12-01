"""The real SSLCommerzGateway talking real HTTP to a local stand-in server.

The mocked-session tests check what we *intend* to send; these check what
actually goes over the wire (form body vs query string, encoding, JSON).
"""
import json
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from payments.gateways.base import GatewayError, GatewayUnavailable
from payments.gateways.sslcommerz import SSLCommerzGateway

from .test_gateway_sslcommerz import session_request


class StandIn(BaseHTTPRequestHandler):
    """Records requests and replies like SSLCommerz does."""

    log = []
    replies = {}

    def _reply(self, status, payload):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        form = parse_qs(self.rfile.read(length).decode(), keep_blank_values=True)
        StandIn.log.append(("POST", urlsplit(self.path).path, {k: v[0] for k, v in form.items()},
                            self.headers.get("Content-Type")))
        self._reply(*StandIn.replies.get(urlsplit(self.path).path, (200, {})))

    def do_GET(self):
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        StandIn.log.append(("GET", parts.path, query, None))
        self._reply(*StandIn.replies.get(parts.path, (200, {})))


class RealHttpTests(SimpleTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = HTTPServer(("127.0.0.1", 0), StandIn)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        super().tearDownClass()

    def setUp(self):
        StandIn.log.clear()
        StandIn.replies.clear()
        self.gateway = SSLCommerzGateway("store1", "pass word&=+", base_url=self.base, timeout=3)

    def test_a_session_request_is_a_form_post_with_every_field_intact(self):
        StandIn.replies["/gwprocess/v4/api.php"] = (200, {
            "status": "SUCCESS", "sessionkey": "S1",
            "GatewayPageURL": "https://sandbox.sslcommerz.com/gwprocess/v4/gw.php?Q=PAY"})
        result = self.gateway.create_session(session_request(customer_name="Nadia & Sons = 100%", address="House #5, Road 2"))
        method, path, form, content_type = StandIn.log[0]
        self.assertEqual((method, path), ("POST", "/gwprocess/v4/api.php"))
        self.assertIn("application/x-www-form-urlencoded", content_type)
        self.assertEqual(form["store_passwd"], "pass word&=+")              # special characters survive encoding
        self.assertEqual((form["total_amount"], form["tran_id"], form["currency"]), ("1250.50", "DC1-abc", "BDT"))
        self.assertEqual(form["cus_name"], "Nadia & Sons = 100%")
        self.assertEqual(form["ipn_url"], "https://shop.test/ipn/")
        self.assertEqual(result.session_key, "S1")

    def test_validation_is_a_get_with_a_query_string(self):
        StandIn.replies["/validator/api/validationserverAPI.php"] = (200, {
            "status": "VALID", "tran_id": "DC1-abc", "val_id": "V1", "amount": "1250.50", "currency": "BDT",
            "currency_type": "BDT", "currency_amount": "1250.50", "bank_tran_id": "B1", "risk_level": "0"})
        result = self.gateway.validate_payment("V1")
        method, path, query, _ = StandIn.log[0]
        self.assertEqual((method, path), ("GET", "/validator/api/validationserverAPI.php"))
        self.assertEqual(query, {"val_id": "V1", "store_id": "store1", "store_passwd": "pass word&=+", "format": "json"})
        self.assertEqual((result.is_paid, result.amount, result.risk_level), (True, Decimal("1250.50"), 0))

    def test_refund_and_status_calls(self):
        StandIn.replies["/validator/api/merchantTransIDvalidationAPI.php"] = (200, {
            "APIConnect": "DONE", "status": "success", "refund_ref_id": "R1", "errorReason": ""})
        self.gateway.initiate_refund("BANK1", Decimal("99.5"), "Returned & refunded", "RF1-x", reference="DC1-abc")
        self.gateway.refund_status("R1")
        refund_query, status_query = StandIn.log[0][2], StandIn.log[1][2]
        self.assertEqual((refund_query["refund_trans_id"], refund_query["refund_amount"], refund_query["bank_tran_id"]),
                         ("RF1-x", "99.50", "BANK1"))
        self.assertEqual(refund_query["refund_remarks"], "Returned & refunded")
        self.assertEqual((status_query["refund_ref_id"], status_query["store_id"]), ("R1", "store1"))

    def test_server_errors_and_garbage_are_unavailable(self):
        StandIn.replies["/validator/api/validationserverAPI.php"] = (503, {"error": "busy"})
        with self.assertRaises(GatewayUnavailable):
            self.gateway.validate_payment("V1")
        StandIn.replies["/validator/api/validationserverAPI.php"] = (200, b"<html>maintenance</html>")
        with self.assertRaises(GatewayUnavailable):
            self.gateway.validate_payment("V1")

    def test_other_status_codes_are_gateway_errors_and_redirects_are_not_followed(self):
        StandIn.replies["/validator/api/validationserverAPI.php"] = (401, {"error": "bad credentials"})
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.validate_payment("V1")
        self.assertNotIsInstance(ctx.exception, GatewayUnavailable)
        StandIn.replies["/validator/api/validationserverAPI.php"] = (302, {})
        with self.assertRaises(GatewayError):
            self.gateway.validate_payment("V1")
        self.assertEqual(len(StandIn.log), 2)                       # nothing was followed to another URL

    def test_nothing_listening_is_unavailable_without_leaking_the_password(self):
        import traceback
        dead = SSLCommerzGateway("store1", "topsecret", base_url="http://127.0.0.1:9", timeout=1)
        with self.assertRaises(GatewayUnavailable) as ctx:
            dead.validate_payment("V1")
        self.assertNotIn("topsecret", "".join(traceback.format_exception(ctx.exception)))