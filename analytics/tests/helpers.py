"""Fixtures for analytics tests. Dates are Asia/Dhaka local days."""
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from orders.models import Order
from orders.tests.helpers import (  # noqa: F401  (re-exported for tests)
    auth_client, make_admin, make_product, make_user, place_order,
)

DHAKA = ZoneInfo("Asia/Dhaka")
UTC = ZoneInfo("UTC")
BASE = "/api/admin/analytics/"


def at(day, hour=12, minute=0, tz=DHAKA):
    year, month, date = (int(part) for part in day.split("-"))
    return datetime(year, month, date, hour, minute, tzinfo=tz)


def make_order(*, placed="2026-11-10", status="PENDING", payment="UNPAID",
            total="1000.00", lines=None, hour=12, minute=0, tz=DHAKA,
            user=None):
    """Place a real order, then force status/payment/date for the fixture.

    total=None keeps the totals calculated from the lines.
    """
    order = place_order(user, lines)

    fields = dict(
        status=status,
        payment_status=payment,
        created_at=at(placed, hour, minute, tz),
    )

    if total is not None:
        money = Decimal(total)
        fields.update(
            subtotal=money, total_amount=money, delivery_charge=Decimal("0"),
            discount_amount=Decimal("0"), discount_percentage=Decimal("0"),
        )

    Order.objects.filter(pk=order.pk).update(**fields)
    order.refresh_from_db()

    return order