"""Query-parameter parsing and validation (field-keyed 400 errors)."""
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from rest_framework.exceptions import ValidationError

from products.models import UnitOfMeasure

from .services import DEFAULT_LOW_STOCK_THRESHOLD, store_today

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

DEFAULT_RANGE_DAYS = 30
MAX_RANGE_DAYS = 1096          # about 3 years
MAX_DAILY_RANGE_DAYS = 366
INTERVALS = ("day", "week", "month")
METRICS = ("revenue", "quantity")
MAX_THRESHOLD = Decimal("1000000")


def _parse_date(raw, name):
    if not _DATE.match(raw):
        raise ValidationError({name: "Use the format YYYY-MM-DD."})

    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValidationError({name: "Not a valid calendar date."})


def parse_date_range(params):
    """Inclusive store-local date range; defaults to the last 30 days."""
    raw_from, raw_to = params.get("from"), params.get("to")

    to_date = _parse_date(raw_to, "to") if raw_to else None
    from_date = _parse_date(raw_from, "from") if raw_from else None

    if to_date is None:
        to_date = store_today()

    if from_date is None:
        from_date = to_date - timedelta(days=DEFAULT_RANGE_DAYS - 1)

    if from_date > to_date:
        raise ValidationError({"from": "'from' must not be after 'to'."})

    if (to_date - from_date).days + 1 > MAX_RANGE_DAYS:
        raise ValidationError(
            {"to": f"The range may not exceed {MAX_RANGE_DAYS} days."}
        )

    return from_date, to_date


def parse_interval(params, from_date, to_date):
    interval = params.get("interval", "day")

    if interval not in INTERVALS:
        raise ValidationError(
            {"interval": f"Choose one of: {', '.join(INTERVALS)}."}
        )

    days = (to_date - from_date).days + 1

    if interval == "day" and days > MAX_DAILY_RANGE_DAYS:
        raise ValidationError({
            "interval": (
                f"Daily data is limited to {MAX_DAILY_RANGE_DAYS} days; "
                "use interval=week or interval=month for longer ranges."
            )
        })

    return interval


def parse_limit(params, default, maximum):
    raw = params.get("limit")

    if raw is None:
        return default

    if not raw.isdigit() or not 1 <= int(raw) <= maximum:
        raise ValidationError(
            {"limit": f"Use a whole number from 1 to {maximum}."}
        )

    return int(raw)


def parse_threshold(params):
    raw = params.get("threshold")

    if raw is None:
        return DEFAULT_LOW_STOCK_THRESHOLD

    try:
        value = Decimal(raw)
    except InvalidOperation:
        value = None

    if value is None or not value.is_finite() or not 0 <= value <= MAX_THRESHOLD:
        raise ValidationError(
            {"threshold": f"Use a number from 0 to {MAX_THRESHOLD}."}
        )

    return value


def parse_metric_and_unit(params):
    metric = params.get("metric", "revenue")
    unit = params.get("unit") or None

    if metric not in METRICS:
        raise ValidationError(
            {"metric": f"Choose one of: {', '.join(METRICS)}."}
        )

    if unit is not None and unit not in UnitOfMeasure.values:
        raise ValidationError(
            {"unit": f"Choose one of: {', '.join(UnitOfMeasure.values)}."}
        )

    if metric == "quantity" and unit is None:
        raise ValidationError({
            "unit": (
                "unit is required when metric=quantity, because pieces "
                "and goj cannot be added together."
            )
        })

    return metric, unit