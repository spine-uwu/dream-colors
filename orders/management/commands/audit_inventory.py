"""Read-only consistency report between orders and the stock ledger.

It changes nothing. It answers three questions:

1. Which orders are confirmed (or later) but never deducted stock?
2. Which stock deductions belong to an order that was never confirmed?
3. Which products have a stock level that the ledger cannot explain?

Use --order-id / --order-number to print the full story of specific orders
(status history, items, and every stock movement of the products involved).
No customer names, phones or addresses are printed, so the output is safe to
paste into a support request.
"""
from django.core.management.base import BaseCommand

from orders.models import Order, OrderStatus
from products.models import Product, StockMovement

COMMITTED = (
    OrderStatus.CONFIRMED,
    OrderStatus.PROCESSING,
    OrderStatus.SHIPPED,
    OrderStatus.DELIVERED,
)


def sale_reference(order, item):
    return f"website-order-{order.pk}-item-{item.pk}-sale"


def _when(value):
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else "-"


def _who(user):
    """Staff usernames are shown; customer accounts never are."""
    if user is None:
        return "(system/unknown)"

    if user.role == "CUSTOMER" and not user.is_staff and not user.is_superuser:
        return "a customer"

    return user.username


class Command(BaseCommand):
    help = "Read-only report: orders vs the stock ledger. Changes nothing."

    def add_arguments(self, parser):
        parser.add_argument("--order-id", type=int, action="append", default=[],
                            help="Print the full history of this order (repeatable).")
        parser.add_argument("--order-number", action="append", default=[],
                            help="Same, by order number (repeatable).")

    # ------------------------------------------------------------------

    def line(self, text=""):
        self.stdout.write(text)

    def heading(self, text):
        self.line()
        self.line(text)
        self.line("-" * len(text))

    def handle(self, *args, **options):
        problems = 0

        problems += self.orders_without_sales()
        problems += self.sales_without_confirmation()
        problems += self.ledger_mismatches()

        for order in self.requested_orders(options):
            self.order_detail(order)

        self.line()
        self.line(
            f"Done. {problems} problem(s) found. This report changed nothing."
        )

    # ------------------------------------------------------------------
    # 1. confirmed but never deducted
    # ------------------------------------------------------------------

    def was_confirmed(self, order):
        return order.status in COMMITTED or order.status_history.filter(
            new_status=OrderStatus.CONFIRMED
        ).exists()

    def orders_without_sales(self):
        self.heading("1. Orders confirmed (or later) with NO stock deduction")

        found = 0

        # Only orders that are currently committed must have deducted stock.
        # A cancelled order that never deducted anything is consistent:
        # there is nothing to give back.
        candidates = Order.objects.filter(status__in=COMMITTED).order_by("pk")

        for order in candidates:
            items = list(order.items.order_by("pk"))            
            sold = set(
                StockMovement.objects.filter(
                    movement_type=StockMovement.MovementType.SALE,
                    source_reference__in=[sale_reference(order, i) for i in items],
                ).values_list("source_reference", flat=True)
            )
            missing = [i for i in items if sale_reference(order, i) not in sold]

            if not missing:
                continue

            found += 1
            self.line(
                f"  order #{order.pk} {order.order_number}  status={order.status}"
                f"  payment={order.payment_status}  created={_when(order.created_at)}"
            )
            for item in missing:
                self.line(
                    f"      no SALE for item #{item.pk}: product #{item.product_id}"
                    f" x {item.quantity} {item.unit}"
                )

        if not found:
            self.line("  none: every confirmed order has its stock deduction.")

        return found

    # ------------------------------------------------------------------
    # 2. deductions for orders that were never confirmed
    # ------------------------------------------------------------------
    def restocks_without_sales(self):
        """A give-back with no matching deduction would inflate stock."""
        found = 0

        for movement in StockMovement.objects.filter(
            movement_type=StockMovement.MovementType.RESTOCK,
            source_reference__startswith="website-order-",
        ).order_by("pk"):
            sale_ref = movement.source_reference.removesuffix("-restock") + "-sale"

            if not StockMovement.objects.filter(
                movement_type=StockMovement.MovementType.SALE,
                source_reference=sale_ref,
            ).exists():
                found += 1
                self.line(
                    f"  movement #{movement.pk}: gave back {movement.quantity} of product"
                    f" #{movement.product_id} ({movement.source_reference}) but that"
                    " order never deducted it (stock is inflated)"
                )

        return found

    def sales_without_confirmation(self):
        self.heading("2. Stock movements that do not match their order")

        found = self.restocks_without_sales()
        sales = StockMovement.objects.filter(
            movement_type=StockMovement.MovementType.SALE,
            source_reference__startswith="website-order-",
        ).order_by("pk")

        for movement in sales:
            try:
                order_id = int(movement.source_reference.split("-")[2])
            except (IndexError, ValueError):
                found += 1
                self.line(f"  movement #{movement.pk}: unreadable reference "
                          f"{movement.source_reference!r}")
                continue

            order = Order.objects.filter(pk=order_id).first()

            if order is None:
                found += 1
                self.line(f"  movement #{movement.pk}: refers to missing order #{order_id}")
            elif not self.was_confirmed(order):
                found += 1
                self.line(
                    f"  movement #{movement.pk}: deducted {movement.quantity} of product"
                    f" #{movement.product_id} for order #{order.pk} ({order.status},"
                    " never confirmed)"
                )

        if not found:
            self.line("  none.")

        return found

    # ------------------------------------------------------------------
    # 3. stock the ledger cannot explain
    # ------------------------------------------------------------------

    def ledger_mismatches(self):
        self.heading("3. Products whose stock the ledger cannot explain")

        found = 0
        untracked = 0

        for product in Product.objects.order_by("pk"):
            movements = list(product.stock_movements.order_by("created_at", "pk"))

            if not movements:
                untracked += 1
                continue

            previous = None

            for movement in movements:
                if previous is not None and movement.previous_quantity != previous.new_quantity:
                    found += 1
                    self.line(
                        f"  product #{product.pk} {product.name!r}: ledger gap before"
                        f" movement #{movement.pk} ({_when(movement.created_at)}): the"
                        f" earlier movement ended at {previous.new_quantity} but this"
                        f" one starts at {movement.previous_quantity}"
                        " (stock was changed outside the ledger)"
                    )
                previous = movement

            if previous.new_quantity != product.stock_quantity:
                found += 1
                self.line(
                    f"  product #{product.pk} {product.name!r}: current stock"
                    f" {product.stock_quantity} but the last movement #{previous.pk}"
                    f" ended at {previous.new_quantity}"
                    f" (difference {product.stock_quantity - previous.new_quantity:+})"
                    " (stock was changed outside the ledger)"
                )

        if not found:
            self.line("  none: stock matches the ledger for every product that has movements.")

        if untracked:
            self.line(f"  ({untracked} product(s) have no movements at all; their stock"
                      " cannot be checked against the ledger.)")

        return found

    # ------------------------------------------------------------------
    # detail for chosen orders
    # ------------------------------------------------------------------

    def requested_orders(self, options):
        orders = []

        for pk in options["order_id"]:
            order = Order.objects.filter(pk=pk).first()
            if order is None:
                self.heading(f"Order #{pk}")
                self.line("  not found.")
            else:
                orders.append(order)

        for number in options["order_number"]:
            order = Order.objects.filter(order_number=number).first()
            if order is None:
                self.heading(f"Order {number}")
                self.line("  not found.")
            else:
                orders.append(order)

        return orders

    def order_detail(self, order):
        self.heading(f"Order #{order.pk} {order.order_number}: full history")
        self.line(
            f"  status={order.status}  payment_method={order.payment_method}"
            f"  payment_status={order.payment_status}  total={order.total_amount}"
        )
        self.line(
            f"  created={_when(order.created_at)}  updated={_when(order.updated_at)}"
            f"  shipped={_when(order.shipped_at)}  delivered={_when(order.delivered_at)}"
            f"  cancelled={_when(order.cancelled_at)}"
        )

        self.line("  status history:")
        for row in order.status_history.select_related("changed_by"):
            who = _who(row.changed_by)
            self.line(
                f"    {_when(row.created_at)}  {row.previous_status or '-'} -> {row.new_status}"
                f"  by {who}" + (f"  note: {row.note}" if row.note else "")
            )

        self.line("  payment history:")
        for row in order.payment_history.select_related("changed_by"):
            who = _who(row.changed_by)
            self.line(
                f"    {_when(row.created_at)}  {row.previous_status or '-'} -> {row.new_status}"
                f"  by {who}" + (f"  note: {row.note}" if row.note else "")
            )

        self.line("  items:")
        product_ids = []
        for item in order.items.order_by("pk"):
            product_ids.append(item.product_id)
            sale = StockMovement.objects.filter(
                source_reference=sale_reference(order, item)
            ).first()
            self.line(
                f"    item #{item.pk}: product #{item.product_id} {item.product_name!r}"
                f" x {item.quantity} {item.unit}  stock deduction:"
                f" {'movement #%s' % sale.pk if sale else 'NONE'}"
            )

        for product in Product.objects.filter(pk__in=product_ids).order_by("pk"):
            self.line(f"  stock movements for product #{product.pk} {product.name!r}"
                      f" (current stock {product.stock_quantity}):")
            movements = list(product.stock_movements.order_by("created_at", "pk"))
            if not movements:
                self.line("    (no movements recorded)")
            for m in movements[-200:]:
                who = _who(m.created_by)
                self.line(
                    f"    #{m.pk} {_when(m.created_at)} {m.movement_type:<10} {m.source:<8}"
                    f" {m.previous_quantity} -> {m.new_quantity} ({m.quantity_change:+})"
                    f" by {who}  ref={m.source_reference or '-'}  {m.reason}"
                )