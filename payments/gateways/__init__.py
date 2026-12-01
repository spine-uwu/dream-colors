from django.conf import settings

from .sslcommerz import SSLCommerzGateway


def get_gateway():
    """The configured gateway. Tests replace this function."""
    return SSLCommerzGateway(
        store_id=settings.SSLCOMMERZ_STORE_ID,
        store_password=settings.SSLCOMMERZ_STORE_PASSWORD,
        sandbox=settings.SSLCOMMERZ_SANDBOX,
        timeout=settings.SSLCOMMERZ_TIMEOUT_SECONDS,
    )