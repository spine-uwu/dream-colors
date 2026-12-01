"""Payment rules that do not touch the database (safe to import anywhere)."""
from decimal import Decimal

from django.conf import settings

CURRENCY = "BDT"

# SSLCommerz accepts 10.00 - 500000.00 BDT per transaction.
ONLINE_MIN_AMOUNT = Decimal("10.00")
ONLINE_MAX_AMOUNT = Decimal("500000.00")


def payments_available():
    """Online payments are enabled and the gateway credentials are set."""
    return bool(
        settings.PAYMENTS_ENABLED
        and settings.SSLCOMMERZ_STORE_ID
        and settings.SSLCOMMERZ_STORE_PASSWORD
    )


def online_payment_problem(amount):
    """Why an order of this amount cannot be paid online, or None."""
    if not payments_available():
        return "Online payment is not available right now."

    if not ONLINE_MIN_AMOUNT <= Decimal(amount) <= ONLINE_MAX_AMOUNT:
        return (
            "Online payment is available for orders from BDT 10 "
            "to BDT 500,000."
        )

    return None