import hashlib
import traceback
from decimal import Decimal
from unittest import mock

import requests
from django.test import SimpleTestCase

from payments.gateways.base import GatewayError, GatewayUnavailable, SessionRequest
from payments.gateways.sslcommerz import LIVE_BASE, SANDBOX_BASE, SSLCommerzGateway

STORE_PASSWORD = "super-secret-store-password"


class FakeResponse:
    def __init__(self, payload=None, status=200, bad_json=False):
        self.status_code = status
        self._payload = payload
        self._bad_json = bad_json

    def json(self):
        if self._bad_json:
            raise ValueError("not json")
        return self._payload


def gateway(response=None, sandbox=True, side_effect=None):
    session = mock.Mock()
    session.request.return_value = response
    session.request.side_effect = side_effect
    return SSLCommerzGateway("store1", STORE_PASSWORD, sandbox=sandbox, timeout=7, session=session), session


def session_request(**extra):
    base = dict(
        tran_id="DC1-abc", amount=Decimal("1250.50"), currency="BDT",
        customer_name="Nadia Rahman", customer_email="nadia@example.com", customer_phone="01712345678",
        address="House 1, Road 2, Dhanmondi", city="Dhaka", postcode="1000", num_items=2,
        product_name="Red Saree, Blue Kurti", success_url="https://shop.test/ok/", fail_url="https://shop.test/fail/",
        cancel_url="https://shop.test/cancel/", ipn_url="https://shop.test/ipn/", reference_a="DC-1", reference_b="55",
    )
    base.update(extra)
    return SessionRequest(**base)


class CreateSessionTests(SimpleTestCase):

    def ok_payload(self, **extra):
        return {"status": "SUCCESS", "sessionkey": "SESSION123",
                "GatewayPageURL": "https://sandbox.sslcommerz.com/gwprocess/v4/gw.php?Q=PAY&SESSIONKEY=SESSION123", **extra}

    def test_posts_the_documented_fields_to_the_sandbox(self):
        gw, session = gateway(FakeResponse(self.ok_payload()))
        result = gw.create_session(session_request())

        method, url = session.request.call_args.args
        data = session.request.call_args.kwargs["data"]
        self.assertEqual((method, url), ("POST", SANDBOX_BASE + "/gwprocess/v4/api.php"))
        self.assertEqual((data["store_id"], data["store_passwd"]), ("store1", STORE_PASSWORD))
        self.assertEqual((data["total_amount"], data["currency"], data["tran_id"]), ("1250.50", "BDT", "DC1-abc"))
        self.assertEqual((data["success_url"], data["fail_url"], data["cancel_url"], data["ipn_url"]),
                         ("https://shop.test/ok/", "https://shop.test/fail/", "https://shop.test/cancel/", "https://shop.test/ipn/"))
        for required in ("cus_name", "cus_email", "cus_add1", "cus_city", "cus_postcode", "cus_country", "cus_phone",
                         "shipping_method", "num_of_item", "product_name", "product_category", "product_profile"):
            self.assertTrue(str(data[required]), required)
        self.assertEqual((data["value_a"], data["value_b"]), ("DC-1", "55"))
        self.assertEqual(result.session_key, "SESSION123")
        self.assertTrue(result.redirect_url.startswith("https://sandbox.sslcommerz.com/"))

    def test_live_mode_uses_the_live_host(self):
        gw, session = gateway(FakeResponse(self.ok_payload(GatewayPageURL="https://securepay.sslcommerz.com/gw/x")), sandbox=False)
        gw.create_session(session_request())
        self.assertEqual(session.request.call_args.args[1], LIVE_BASE + "/gwprocess/v4/api.php")

    def test_long_values_are_truncated_to_the_documented_limits(self):
        gw, session = gateway(FakeResponse(self.ok_payload()))
        gw.create_session(session_request(customer_name="N" * 90, address="A" * 90, customer_email="e" * 80, product_name="P" * 400))
        data = session.request.call_args.kwargs["data"]
        self.assertEqual((len(data["cus_name"]), len(data["cus_add1"]), len(data["cus_email"]), len(data["product_name"])),
                         (50, 50, 50, 255))

    def test_the_gateway_refusing_is_a_gateway_error(self):
        gw, _ = gateway(FakeResponse({"status": "FAILED", "failedreason": "Store Credential Error Or Store is De-active"}))
        with self.assertRaises(GatewayError) as ctx:
            gw.create_session(session_request())
        self.assertNotIsInstance(ctx.exception, GatewayUnavailable)
        self.assertIn("Store Credential Error", str(ctx.exception))

    def test_customers_are_only_sent_to_sslcommerz(self):
        for bad in ("https://evil.example.com/pay", "http://sandbox.sslcommerz.com/x", "https://sslcommerz.com.evil.io/x",
                    "javascript:alert(1)", ""):
            gw, _ = gateway(FakeResponse(self.ok_payload(GatewayPageURL=bad)))
            with self.assertRaises(GatewayError, msg=bad):
                gw.create_session(session_request())


class TransportTests(SimpleTestCase):

    def test_timeouts_and_connection_errors_are_unavailable_and_leak_no_secrets(self):
        for error in (requests.Timeout(f"timeout for https://x?store_passwd={STORE_PASSWORD}"),
                      requests.ConnectionError(f"failed https://x?store_passwd={STORE_PASSWORD}")):
            gw, _ = gateway(side_effect=error)
            with self.assertRaises(GatewayUnavailable) as ctx:
                gw.validate_payment("VAL1")
            self.assertNotIn(STORE_PASSWORD, str(ctx.exception))
            self.assertIsNone(ctx.exception.__cause__)
            # What a log or error report would print, including chained exceptions:
            rendered = "".join(traceback.format_exception(ctx.exception))
            self.assertNotIn(STORE_PASSWORD, rendered)

    def test_server_errors_and_unreadable_answers_are_unavailable(self):
        for response in (FakeResponse(status=502), FakeResponse(status=503), FakeResponse(bad_json=True), FakeResponse(payload=["x"])):
            gw, _ = gateway(response)
            with self.assertRaises(GatewayUnavailable):
                gw.validate_payment("VAL1")

    def test_other_http_statuses_are_gateway_errors(self):
        gw, _ = gateway(FakeResponse(status=403))
        with self.assertRaises(GatewayError) as ctx:
            gw.validate_payment("VAL1")
        self.assertNotIsInstance(ctx.exception, GatewayUnavailable)

    def test_requests_use_timeouts_verify_tls_and_never_follow_redirects(self):
        gw, session = gateway(FakeResponse({"status": "VALID"}))
        gw.validate_payment("VAL1")
        kwargs = session.request.call_args.kwargs
        self.assertEqual(kwargs["timeout"], (5, 7))
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertNotIn("verify", kwargs)            # default True; never disabled


class ValidationTests(SimpleTestCase):

    PAYLOAD = {"status": "VALID", "tran_id": "DC1-abc", "val_id": "2011260931520EJd", "amount": "1250.50",
               "store_amount": "1219.24", "currency": "BDT", "currency_type": "BDT", "currency_amount": "1250.50",
               "bank_tran_id": "BANK123", "card_type": "VISA-Dutch Bangla", "card_brand": "VISA",
               "card_issuer": "Test Bank", "risk_level": "1", "risk_title": "Risky"}

    def test_sends_val_id_and_credentials(self):
        gw, session = gateway(FakeResponse(self.PAYLOAD))
        gw.validate_payment("2011260931520EJd")
        method, url = session.request.call_args.args
        params = session.request.call_args.kwargs["params"]
        self.assertEqual((method, url), ("GET", SANDBOX_BASE + "/validator/api/validationserverAPI.php"))
        self.assertEqual(params, {"val_id": "2011260931520EJd", "store_id": "store1", "store_passwd": STORE_PASSWORD, "format": "json"})

    def test_parses_the_documented_fields(self):
        result = gateway(FakeResponse(self.PAYLOAD))[0].validate_payment("2011260931520EJd")
        self.assertTrue(result.is_paid)
        self.assertEqual((result.tran_id, result.val_id, result.bank_tran_id), ("DC1-abc", "2011260931520EJd", "BANK123"))
        self.assertEqual((result.amount, result.store_amount, result.currency_amount), (Decimal("1250.50"), Decimal("1219.24"), Decimal("1250.50")))
        self.assertEqual((result.currency, result.currency_type, result.risk_level, result.risk_title), ("BDT", "BDT", 1, "Risky"))

    def test_validated_also_counts_as_paid_and_others_do_not(self):
        for status, paid in (("VALID", True), ("VALIDATED", True), ("INVALID_TRANSACTION", False), ("FAILED", False), ("", False)):
            result = gateway(FakeResponse({**self.PAYLOAD, "status": status}))[0].validate_payment("v")
            self.assertEqual(result.is_paid, paid, status)

    def test_garbage_numbers_become_none_not_crashes(self):
        for bad in ("abc", "NaN", "Infinity", "", None):
            result = gateway(FakeResponse({**self.PAYLOAD, "amount": bad, "risk_level": bad}))[0].validate_payment("v")
            self.assertIsNone(result.amount)
            self.assertIsNone(result.risk_level)

    def test_an_answer_without_status_is_an_error(self):
        with self.assertRaises(GatewayError):
            gateway(FakeResponse({"something": "else"}))[0].validate_payment("v")


class QueryAndRefundTests(SimpleTestCase):

    def test_query_returns_every_attempt(self):
        payload = {"APIConnect": "DONE", "no_of_trans_found": 2, "element": [
            {"status": "FAILED", "tran_id": "T1"}, {"status": "VALID", "tran_id": "T1", "val_id": "V9", "amount": "100.00"}]}
        gw, session = gateway(FakeResponse(payload))
        results = gw.query_transactions("T1")
        self.assertEqual([r.status for r in results], ["FAILED", "VALID"])
        self.assertEqual(results[1].val_id, "V9")
        self.assertEqual(session.request.call_args.kwargs["params"]["tran_id"], "T1")

    def test_query_errors(self):
        with self.assertRaises(GatewayError):
            gateway(FakeResponse({"APIConnect": "INVALID_REQUEST"}))[0].query_transactions("T1")
        with self.assertRaises(GatewayError):
            gateway(FakeResponse({"APIConnect": "DONE", "element": "nope"}))[0].query_transactions("T1")
        self.assertEqual(gateway(FakeResponse({"APIConnect": "DONE", "element": []}))[0].query_transactions("T1"), [])

    def test_refund_request_includes_the_mandatory_unique_refund_id(self):
        gw, session = gateway(FakeResponse({"APIConnect": "DONE", "status": "success", "refund_ref_id": "REF42", "errorReason": ""}))
        result = gw.initiate_refund("BANK123", Decimal("1250.50"), "Customer returned item", "RF9-abcdef", reference="DC1-abc")
        params = session.request.call_args.kwargs["params"]
        self.assertEqual(session.request.call_args.args[1], SANDBOX_BASE + "/validator/api/merchantTransIDvalidationAPI.php")
        self.assertEqual((params["bank_tran_id"], params["refund_trans_id"], params["refund_amount"]), ("BANK123", "RF9-abcdef", "1250.50"))
        self.assertEqual((params["refund_remarks"], params["refe_id"], params["v"]), ("Customer returned item", "DC1-abc", "1"))
        self.assertEqual((result.status, result.refund_ref_id), ("success", "REF42"))

    def test_refund_rejections(self):
        failed = gateway(FakeResponse({"APIConnect": "DONE", "status": "failed", "errorReason": "Already refunded"}))[0]
        result = failed.initiate_refund("B", Decimal("1"), "r", "RF1")
        self.assertEqual((result.status, result.error_reason), ("failed", "Already refunded"))
        with self.assertRaises(GatewayError):
            gateway(FakeResponse({"APIConnect": "INVALID_REQUEST"}))[0].initiate_refund("B", Decimal("1"), "r", "RF1")

    def test_refund_status(self):
        gw, session = gateway(FakeResponse({"APIConnect": "DONE", "status": "refunded", "errorReason": ""}))
        self.assertEqual(gw.refund_status("REF42").status, "refunded")
        self.assertEqual(session.request.call_args.kwargs["params"]["refund_ref_id"], "REF42")


class SignatureTests(SimpleTestCase):
    """The signature is advisory, but our check must follow the documented recipe."""

    def sign(self, data, password):
        signed = {k: data[k] for k in data["verify_key"].split(",") if k in data}
        signed["store_passwd"] = hashlib.md5(password.encode()).hexdigest()
        return hashlib.md5("&".join(f"{k}={signed[k]}" for k in sorted(signed)).encode()).hexdigest()

    def data(self):
        data = {"tran_id": "T1", "val_id": "V1", "amount": "100.00", "status": "VALID", "store_id": "store1",
                "verify_key": "amount,status,store_id,tran_id,val_id", "cus_name": "not signed"}
        data["verify_sign"] = self.sign(data, STORE_PASSWORD)
        return data

    def test_a_correctly_signed_callback_matches(self):
        self.assertIs(gateway()[0].signature_matches(self.data()), True)

    def test_tampering_is_detected(self):
        for field, value in (("amount", "1.00"), ("status", "FAILED"), ("tran_id", "T2")):
            data = {**self.data(), field: value}
            self.assertIs(gateway()[0].signature_matches(data), False, field)

    def test_unsigned_fields_do_not_matter_and_a_wrong_password_fails(self):
        data = {**self.data(), "cus_name": "someone else"}
        self.assertIs(gateway()[0].signature_matches(data), True)
        other = SSLCommerzGateway("store1", "another-password", session=mock.Mock())
        self.assertIs(other.signature_matches(self.data()), False)

    def test_callbacks_without_a_signature_are_neither_true_nor_false(self):
        self.assertIsNone(gateway()[0].signature_matches({"tran_id": "T1"}))
        self.assertIsNone(gateway()[0].signature_matches({"verify_sign": "x"}))