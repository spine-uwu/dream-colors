"""What the payment code needs from a gateway, independent of the provider."""
from dataclasses import dataclass, field
from decimal import Decimal


class GatewayError(Exception):
    """The gateway answered but refused the request (or it was invalid)."""


class GatewayUnavailable(GatewayError):
    """Network problem, timeout, server error or unreadable answer.

    The operation may or may not have reached the gateway, so callers must
    leave things pending and retry with the same identifiers.
    """


@dataclass(frozen=True)
class SessionRequest:
    tran_id: str
    amount: Decimal
    currency: str
    customer_name: str
    customer_email: str
    customer_phone: str
    address: str
    city: str
    postcode: str
    num_items: int
    product_name: str
    success_url: str
    fail_url: str
    cancel_url: str
    ipn_url: str
    reference_a: str = ""
    reference_b: str = ""


@dataclass(frozen=True)
class SessionResult:
    session_key: str
    redirect_url: str


@dataclass(frozen=True)
class TransactionResult:
    """A transaction as reported by the gateway (validation or query)."""

    status: str                      # VALID / VALIDATED / FAILED / ...
    tran_id: str = ""
    val_id: str = ""
    amount: Decimal | None = None
    currency: str = ""
    currency_type: str = ""
    currency_amount: Decimal | None = None
    bank_tran_id: str = ""
    store_amount: Decimal | None = None
    card_type: str = ""
    card_brand: str = ""
    card_issuer: str = ""
    risk_level: int | None = None
    risk_title: str = ""
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def is_paid(self):
        return self.status in ("VALID", "VALIDATED")


@dataclass(frozen=True)
class RefundResult:
    status: str                      # success / failed / processing
    refund_ref_id: str = ""
    error_reason: str = ""


@dataclass(frozen=True)
class RefundStatusResult:
    status: str                      # refunded / processing / cancelled
    error_reason: str = ""