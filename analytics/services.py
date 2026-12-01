"""Read-only business metrics for the admin dashboard.

Definitions (agreed with the store owner)
-----------------------------------------
* "Sales" = orders that are CONFIRMED, PROCESSING, SHIPPED or DELIVERED
  (stock has been deducted). PENDING and CANCELLED orders are not sales.
* Sales are bucketed by the date the order was PLACED, in the store's
  time zone (Asia/Dhaka), not UTC.
* gross sales   = sum of order total_amount (items + delivery - discount)
  refunded      = gross of sales orders whose payment is REFUNDED
  net sales     = gross - refunded
  collected     = sales orders whose payment is PAID (cash received)
  awaiting      = sales orders still UNPAID (COD cash not yet collected)
* Product/category revenue uses item subtotals (before delivery charges
  and discounts), so it is smaller than gross sales by design.
* Low stock = active product with 0 < stock <= threshold.
"""
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import (
    Count, DecimalField, ExpressionWrapper, F, Min, Q, Sum, Value,
)
from django.db.models.functions import Coalesce, TruncDate, TruncMonth, TruncWeek
from django.utils import timezone

from orders.models import Order, OrderItem, OrderStatus, PaymentStatus
from payments.models import Payment, Refund
from products.models import Product
from users.models import User

SALES_STATUSES = (
    OrderStatus.CONFIRMED,
    OrderStatus.PROCESSING,
    OrderStatus.SHIPPED,
    OrderStatus.DELIVERED,
)
DEFAULT_LOW_STOCK_THRESHOLD = Decimal("5")

_SALES = Q(status__in=SALES_STATUSES)
_ZERO = Value(
    Decimal("0"), output_field=DecimalField(max_digits=14, decimal_places=2)
)


# ----------------------------------------------------------------------
# time helpers
# ----------------------------------------------------------------------

def store_tz():
    return ZoneInfo(getattr(settings, "ANALYTICS_TIME_ZONE", "Asia/Dhaka"))


def store_today():
    return timezone.now().astimezone(store_tz()).date()


def day_bounds(start_date, end_date):
    """[start, end) aware datetimes covering whole store-local days."""
    tz = store_tz()

    return (
        datetime.combine(start_date, time.min, tzinfo=tz),
        datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=tz),
    )


def _money(value):
    return Decimal(value or 0).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _quantity(value):
    return Decimal(value or 0).quantize(Decimal("0.001"), ROUND_HALF_UP)


def _percent(part, whole):
    if not whole:
        return 0.0

    return round(100 * part / whole, 1)


def _change_percent(current, previous):
    """Percent change vs the previous period; None when it has no base."""
    if not previous:
        return None

    return round(float((current - previous) / previous * 100), 1)


# ----------------------------------------------------------------------
# building blocks
# ----------------------------------------------------------------------

def _order_aggregates():
    return dict(
        orders=Count("id"),
        cancelled=Count("id", filter=Q(status=OrderStatus.CANCELLED)),
        sales_orders=Count("id", filter=_SALES),
        gross=Coalesce(Sum("total_amount", filter=_SALES), _ZERO),
        refunded=Coalesce(
            Sum("total_amount",
                filter=_SALES & Q(payment_status=PaymentStatus.REFUNDED)),
            _ZERO,
        ),
        collected=Coalesce(
            Sum("total_amount",
                filter=_SALES & Q(payment_status=PaymentStatus.PAID)),
            _ZERO,
        ),
        awaiting=Coalesce(
            Sum("total_amount",
                filter=_SALES & Q(payment_status=PaymentStatus.UNPAID)),
            _ZERO,
        ),
    )


def _orders_between(start, end):
    return Order.objects.filter(created_at__gte=start, created_at__lt=end)


def _order_metrics(from_date, to_date):
    start, end = day_bounds(from_date, to_date)
    queryset = _orders_between(start, end)

    totals = queryset.aggregate(**_order_aggregates())

    counts = dict(
        queryset.values_list("status").annotate(n=Count("id")).order_by()
    )
    totals["by_status"] = {s: counts.get(s, 0) for s in OrderStatus.values}

    return totals


def _new_customers(from_date, to_date):
    start, end = day_bounds(from_date, to_date)

    return User.objects.filter(
        role=User.Role.CUSTOMER,
        is_superuser=False,
        date_joined__gte=start,
        date_joined__lt=end,
    ).count()


def _stock_counts(threshold):
    return Product.objects.filter(is_active=True).aggregate(
        active=Count("pk"),
        in_stock=Count("pk", filter=Q(stock_quantity__gt=0)),
        out_of_stock=Count("pk", filter=Q(stock_quantity__lte=0)),
        low_stock=Count(
            "pk",
            filter=Q(stock_quantity__gt=0, stock_quantity__lte=threshold),
        ),
    )


def _sales_block(metrics):
    gross = _money(metrics["gross"])
    refunded = _money(metrics["refunded"])
    sales_orders = metrics["sales_orders"]

    return {
        "orders": sales_orders,
        "gross": gross,
        "refunded": refunded,
        "net": gross - refunded,
        "collected": _money(metrics["collected"]),
        "awaiting_collection": _money(metrics["awaiting"]),
        "average_order_value": (
            (gross / sales_orders).quantize(Decimal("0.01"), ROUND_HALF_UP)
            if sales_orders else Decimal("0.00")
        ),
    }


# ----------------------------------------------------------------------
# public API
# ----------------------------------------------------------------------

def overview(from_date, to_date, threshold=DEFAULT_LOW_STOCK_THRESHOLD):
    days = (to_date - from_date).days + 1
    prev_to = from_date - timedelta(days=1)
    prev_from = prev_to - timedelta(days=days - 1)

    current = _order_metrics(from_date, to_date)
    previous = _order_metrics(prev_from, prev_to)

    sales = _sales_block(current)
    prev_sales = _sales_block(previous)

    new_customers = _new_customers(from_date, to_date)
    prev_new_customers = _new_customers(prev_from, prev_to)

    stock = _stock_counts(threshold)

    open_orders = Order.objects.filter(status=OrderStatus.PENDING).aggregate(
        pending=Count("id"), oldest=Min("created_at")
    )
    to_fulfil = Order.objects.filter(
        status__in=(OrderStatus.CONFIRMED, OrderStatus.PROCESSING)
    ).count()

    awaiting_review = Payment.objects.filter(review_required=True).count()

    # Money captured that the store must give back: a payment taken twice,
    # or a payment on an order that has since been cancelled.
    needing_refund = (
        Payment.objects.filter(
            Q(status=Payment.Status.DUPLICATE)
            | Q(status=Payment.Status.SUCCEEDED,
                order__status=OrderStatus.CANCELLED)
        )
        .exclude(refunds__status__in=(
            Refund.Status.INITIATED,
            Refund.Status.PROCESSING,
            Refund.Status.REFUNDED,
        ))
        .distinct()
        .count()
    )

    return {
        "period": {
            "from": from_date,
            "to": to_date,
            "days": days,
            "timezone": str(store_tz()),
        },
        "orders": {
            "total": current["orders"],
            "by_status": current["by_status"],
            "cancelled": current["cancelled"],
            "cancellation_rate_percent": _percent(
                current["cancelled"], current["orders"]
            ),
        },
        "sales": sales,
        "customers": {"new": new_customers},
        "previous_period": {
            "from": prev_from,
            "to": prev_to,
            "orders_total": previous["orders"],
            "sales_orders": prev_sales["orders"],
            "gross_sales": prev_sales["gross"],
            "net_sales": prev_sales["net"],
            "average_order_value": prev_sales["average_order_value"],
            "new_customers": prev_new_customers,
            "change_percent": {
                "orders_total": _change_percent(
                    current["orders"], previous["orders"]),
                "gross_sales": _change_percent(
                    sales["gross"], prev_sales["gross"]),
                "net_sales": _change_percent(
                    sales["net"], prev_sales["net"]),
                "average_order_value": _change_percent(
                    sales["average_order_value"],
                    prev_sales["average_order_value"]),
                "new_customers": _change_percent(
                    new_customers, prev_new_customers),
            },
        },
        "attention": {
            "pending_orders": open_orders["pending"],
            "oldest_pending_at": open_orders["oldest"],
            "orders_to_fulfil": to_fulfil,
            "payments_awaiting_review": awaiting_review,
            "payments_needing_refund": needing_refund,
            "low_stock_products": stock["low_stock"],
            "out_of_stock_products": stock["out_of_stock"],
            "low_stock_threshold": threshold,
        },
    }


def _bucket_starts(from_date, to_date, interval):
    if interval == "day":
        step = from_date

        while step <= to_date:
            yield step
            step += timedelta(days=1)
    elif interval == "week":
        step = from_date - timedelta(days=from_date.weekday())  # Monday

        while step <= to_date:
            yield step
            step += timedelta(days=7)
    else:  # month
        step = from_date.replace(day=1)

        while step <= to_date:
            yield step
            step = (
                step.replace(year=step.year + 1, month=1)
                if step.month == 12
                else step.replace(month=step.month + 1)
            )


def _bucket_end(start, interval):
    if interval == "day":
        return start
    if interval == "week":
        return start + timedelta(days=6)

    next_month = (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )

    return next_month - timedelta(days=1)


def sales_series(from_date, to_date, interval="day"):
    tz = store_tz()
    start, end = day_bounds(from_date, to_date)

    truncate = {
        "day": TruncDate("created_at", tzinfo=tz),
        "week": TruncWeek("created_at", tzinfo=tz),
        "month": TruncMonth("created_at", tzinfo=tz),
    }[interval]

    rows = (
        _orders_between(start, end)
        .annotate(bucket=truncate)
        .values("bucket")
        .annotate(**_order_aggregates())
        .order_by("bucket")
    )

    by_bucket = {}

    for row in rows:
        key = row["bucket"]
        key = key.date() if isinstance(key, datetime) else key
        by_bucket[key] = row

    points = []
    totals = {
        "orders": 0, "sales_orders": 0, "cancelled": 0,
        "gross": Decimal("0"), "refunded": Decimal("0"),
        "collected": Decimal("0"), "awaiting": Decimal("0"),
    }

    for bucket_start in _bucket_starts(from_date, to_date, interval):
        row = by_bucket.get(bucket_start, {})

        values = {
            "orders": row.get("orders", 0),
            "sales_orders": row.get("sales_orders", 0),
            "cancelled": row.get("cancelled", 0),
            "gross": _money(row.get("gross")),
            "refunded": _money(row.get("refunded")),
            "collected": _money(row.get("collected")),
            "awaiting": _money(row.get("awaiting")),
        }

        for key in totals:
            totals[key] += values[key]

        points.append({
            "period_start": max(bucket_start, from_date),
            "period_end": min(_bucket_end(bucket_start, interval), to_date),
            "orders": values["orders"],
            "sales_orders": values["sales_orders"],
            "cancelled": values["cancelled"],
            "gross_sales": values["gross"],
            "refunded": values["refunded"],
            "net_sales": values["gross"] - values["refunded"],
            "collected": values["collected"],
        })

    return {
        "period": {
            "from": from_date, "to": to_date,
            "interval": interval, "timezone": str(tz),
        },
        "totals": {
            "orders": totals["orders"],
            "sales_orders": totals["sales_orders"],
            "cancelled": totals["cancelled"],
            "gross_sales": totals["gross"],
            "refunded": totals["refunded"],
            "net_sales": totals["gross"] - totals["refunded"],
            "collected": totals["collected"],
        },
        "points": points,
    }


def _sold_items(from_date, to_date):
    start, end = day_bounds(from_date, to_date)

    return OrderItem.objects.filter(
        order__status__in=SALES_STATUSES,
        order__created_at__gte=start,
        order__created_at__lt=end,
    )


def top_products(from_date, to_date, metric="revenue", unit=None, limit=10):
    items = _sold_items(from_date, to_date)

    if unit:
        items = items.filter(unit=unit)

    rows = (
        items.values("product_id", "product__name", "product__slug", "unit")
        .annotate(
            quantity=Sum("quantity"),
            revenue=Sum("subtotal"),
            orders=Count("order_id", distinct=True),
        )
        .order_by(f"-{metric}", "product_id")[:limit]
    )

    return {
        "period": {"from": from_date, "to": to_date},
        "metric": metric,
        "unit": unit,
        "revenue_basis": "item subtotals (before delivery charge and discount)",
        "results": [
            {
                "rank": rank,
                "product_id": row["product_id"],
                "name": row["product__name"],
                "slug": row["product__slug"],
                "unit": row["unit"],
                "quantity": _quantity(row["quantity"]),
                "revenue": _money(row["revenue"]),
                "orders": row["orders"],
            }
            for rank, row in enumerate(rows, start=1)
        ],
    }


def category_sales(from_date, to_date):
    rows = (
        _sold_items(from_date, to_date)
        .values("product__category_id", "product__category__name")
        .annotate(
            revenue=Sum("subtotal"),
            items_sold=Count("id"),
            orders=Count("order_id", distinct=True),
        )
        .order_by("-revenue", "product__category_id")
    )

    return {
        "period": {"from": from_date, "to": to_date},
        "revenue_basis": "item subtotals (before delivery charge and discount)",
        "results": [
            {
                "category_id": row["product__category_id"],
                "name": row["product__category__name"],
                "revenue": _money(row["revenue"]),
                "items_sold": row["items_sold"],
                "orders": row["orders"],
            }
            for row in rows
        ],
    }


def _product_row(product):
    return {
        "product_id": product.pk,
        "name": product.name,
        "slug": product.slug,
        "category": product.category.name,
        "unit": product.unit_of_measure,
        "stock_quantity": _quantity(product.stock_quantity),
        "price": _money(product.price),
    }


def inventory(threshold=DEFAULT_LOW_STOCK_THRESHOLD, limit=50):
    active = Product.objects.filter(is_active=True)

    retail = ExpressionWrapper(
        F("stock_quantity") * F("price"),
        output_field=DecimalField(max_digits=22, decimal_places=5),
    )
    value = active.filter(stock_quantity__gt=0).aggregate(
        total=Coalesce(
            Sum(retail),
            Value(Decimal("0"),
                  output_field=DecimalField(max_digits=22, decimal_places=5)),
        )
    )["total"]

    by_unit = {
        row["unit_of_measure"]: {
            "products": row["products"],
            "stock": _quantity(row["stock"]),
        }
        for row in active.filter(stock_quantity__gt=0)
        .values("unit_of_measure")
        .annotate(products=Count("pk"), stock=Sum("stock_quantity"))
        .order_by()
    }

    low = (
        active.filter(stock_quantity__gt=0, stock_quantity__lte=threshold)
        .select_related("category")
        .order_by("stock_quantity", "ProductId")[:limit]
    )
    out = (
        active.filter(stock_quantity__lte=0)
        .select_related("category")
        .order_by("name", "ProductId")[:limit]
    )

    return {
        "threshold": threshold,
        "summary": {
            **_stock_counts(threshold),
            "stock_at_retail_price": _money(value),
            "in_stock_by_unit": by_unit,
        },
        "low_stock": [_product_row(p) for p in low],
        "out_of_stock": [_product_row(p) for p in out],
    }