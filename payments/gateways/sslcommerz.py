"""SSLCommerz v4 client.

Endpoints and fields follow https://developer.sslcommerz.com/doc/v4/ .
Never log or raise anything that contains request parameters: they hold the
store password.
"""
import hashlib
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import requests

from .base import (
    GatewayError,
    GatewayUnavailable,
    RefundResult,
    RefundStatusResult,
    SessionResult,
    TransactionResult,
)

SANDBOX_BASE = "https://sandbox.sslcommerz.com"
LIVE_BASE = "https://securepay.sslcommerz.com"

SESSION_PATH = "/gwprocess/v4/api.php"
VALIDATION_PATH = "/validator/api/validationserverAPI.php"
MERCHANT_PATH = "/validator/api/merchantTransIDvalidationAPI.php"


def _decimal(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None

    return number if number.is_finite() else None


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _text(value, limit=255):
    return "" if value is None else str(value)[:limit]


class SSLCommerzGateway:

    def __init__(self, store_id, store_password, sandbox=True,
                timeout=20, session=None, base_url=None):
        self.store_id = store_id
        self.store_password = store_password
        # base_url exists for tests (a local stand-in server); never set it
        # in production configuration.
        self.base = base_url or (SANDBOX_BASE if sandbox else LIVE_BASE)
        self.timeout = timeout
        self.session = session or requests.Session()

# ------------------------------------------------------------------
# transport
# ------------------------------------------------------------------

    def _credentials(self):
        return {"store_id": self.store_id, "store_passwd": self.store_password}

    def _call(self, method, path, *, params=None, data=None):
        try:
            response = self.session.request(
                method,
                self.base + path,
                params=params,
                data=data,
                timeout=(5, self.timeout),
                allow_redirects=False,
            )
        except requests.RequestException:
            # Deliberately not chained: requests' messages include the URL
            # and therefore the store password.
            raise GatewayUnavailable("Could not reach the payment gateway.") from None

        if response.status_code >= 500:
            raise GatewayUnavailable("The payment gateway had an error.")

        if response.status_code != 200:
            raise GatewayError(f"Unexpected gateway response ({response.status_code}).")

        try:
            payload = response.json()
        except ValueError:
            raise GatewayUnavailable("The payment gateway sent an unreadable answer.") from None

        if not isinstance(payload, dict):
            raise GatewayUnavailable("The payment gateway sent an unexpected answer.")

        return payload

    # ------------------------------------------------------------------
    # payment session
    # ------------------------------------------------------------------

    def create_session(self, request):
        data = {
            **self._credentials(),
            "total_amount": f"{request.amount:.2f}",
            "currency": request.currency,
            "tran_id": request.tran_id,
            "success_url": request.success_url,
            "fail_url": request.fail_url,
            "cancel_url": request.cancel_url,
            "ipn_url": request.ipn_url,
            "cus_name": _text(request.customer_name, 50),
            "cus_email": _text(request.customer_email, 50),
            "cus_add1": _text(request.address, 50),
            "cus_city": _text(request.city, 50),
            "cus_postcode": _text(request.postcode, 30),
            "cus_country": "Bangladesh",
            "cus_phone": _text(request.customer_phone, 20),
            "shipping_method": "Courier",
            "ship_name": _text(request.customer_name, 50),
            "ship_add1": _text(request.address, 50),
            "ship_city": _text(request.city, 50),
            "ship_postcode": _text(request.postcode, 30),
            "ship_country": "Bangladesh",
            "num_of_item": request.num_items,
            "product_name": _text(request.product_name, 255),
            "product_category": "clothing",
            "product_profile": "physical-goods",
            "value_a": _text(request.reference_a, 255),
            "value_b": _text(request.reference_b, 255),
        }

        payload = self._call("POST", SESSION_PATH, data=data)

        if payload.get("status") != "SUCCESS":
            raise GatewayError(
                "The gateway refused to start the payment: "
                + _text(payload.get("failedreason"), 120)
            )

        url = _text(payload.get("GatewayPageURL"), 1000)
        parts = urlsplit(url)

        # Only ever send customers to SSLCommerz itself.
        if parts.scheme != "https" or not (
            parts.hostname or ""
        ).endswith(".sslcommerz.com"):
            raise GatewayError("The gateway returned an unexpected payment page.")

        return SessionResult(
            session_key=_text(payload.get("sessionkey"), 100),
            redirect_url=url,
        )

    # ------------------------------------------------------------------
    # verifying payments
    # ------------------------------------------------------------------

    @staticmethod
    def _transaction(payload):
        return TransactionResult(
            status=_text(payload.get("status"), 40).upper(),
            tran_id=_text(payload.get("tran_id"), 64),
            val_id=_text(payload.get("val_id"), 60),
            amount=_decimal(payload.get("amount")),
            currency=_text(payload.get("currency"), 10).upper(),
            currency_type=_text(payload.get("currency_type"), 10).upper(),
            currency_amount=_decimal(payload.get("currency_amount")),
            bank_tran_id=_text(payload.get("bank_tran_id"), 80),
            store_amount=_decimal(payload.get("store_amount")),
            card_type=_text(payload.get("card_type"), 100),
            card_brand=_text(payload.get("card_brand"), 100),
            card_issuer=_text(payload.get("card_issuer"), 150),
            risk_level=_int(payload.get("risk_level")),
            risk_title=_text(payload.get("risk_title"), 60),
            raw={},
        )

    def validate_payment(self, val_id):
        """Order Validation API: the authority on whether money moved."""
        payload = self._call(
            "GET", VALIDATION_PATH,
            params={"val_id": val_id, **self._credentials(), "format": "json"},
        )

        if "status" not in payload:
            raise GatewayError("The gateway sent an incomplete validation answer.")

        return self._transaction(payload)

    def query_transactions(self, tran_id):
        """Every gateway attempt recorded for one of our transaction IDs."""
        payload = self._call(
            "GET", MERCHANT_PATH,
            params={"tran_id": tran_id, **self._credentials(), "format": "json"},
        )

        if payload.get("APIConnect") != "DONE":
            raise GatewayError("The gateway could not look up the transaction.")

        elements = payload.get("element") or []

        if not isinstance(elements, list):
            raise GatewayError("The gateway sent an unexpected lookup answer.")

        return [self._transaction(e) for e in elements if isinstance(e, dict)]

    # ------------------------------------------------------------------
    # refunds
    # ------------------------------------------------------------------

    def initiate_refund(self, bank_tran_id, amount, reason, refund_trans_id,
                        reference=""):
        payload = self._call(
            "GET", MERCHANT_PATH,
            params={
                "bank_tran_id": bank_tran_id,
                "refund_trans_id": refund_trans_id,
                "refund_amount": f"{amount:.2f}",
                "refund_remarks": _text(reason, 255),
                "refe_id": _text(reference, 50),
                **self._credentials(),
                "v": "1",
                "format": "json",
            },
        )

        if payload.get("APIConnect") != "DONE":
            raise GatewayError(
                "The gateway did not accept the refund request: "
                + _text(payload.get("APIConnect"), 40)
            )

        return RefundResult(
            status=_text(payload.get("status"), 20).lower(),
            refund_ref_id=_text(payload.get("refund_ref_id"), 60),
            error_reason=_text(payload.get("errorReason"), 255),
        )

    def refund_status(self, refund_ref_id):
        payload = self._call(
            "GET", MERCHANT_PATH,
            params={"refund_ref_id": refund_ref_id, **self._credentials()},
        )

        if payload.get("APIConnect") != "DONE":
            raise GatewayError("The gateway could not look up the refund.")

        return RefundStatusResult(
            status=_text(payload.get("status"), 20).lower(),
            error_reason=_text(payload.get("errorReason"), 255),
        )

    # ------------------------------------------------------------------
    # callback signature (advisory only)
    # ------------------------------------------------------------------

    def signature_matches(self, data):
        """True/False if the callback carries verify_sign, else None.

        This is recorded in the event log but never decides whether a
        payment is accepted: only validate_payment() does.
        """
        verify_sign = data.get("verify_sign")
        verify_key = data.get("verify_key")

        if not verify_sign or not verify_key:
            return None

        signed = {
            key: str(data[key])
            for key in str(verify_key).split(",") if key in data
        }
        signed["store_passwd"] = hashlib.md5(
            self.store_password.encode()
        ).hexdigest()

        text = "&".join(f"{key}={signed[key]}" for key in sorted(signed))

        return hashlib.md5(text.encode()).hexdigest() == str(verify_sign).lower()