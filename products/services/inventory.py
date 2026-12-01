
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from products.models import Product, StockMovement, UnitOfMeasure


class InventoryService:

    @staticmethod
    @transaction.atomic
    def record_movement(
        *,
        product_id,
        movement_type,
        quantity,
        source,
        reason,
        created_by=None,
        source_reference=None
    ):
        # 1. Validate quantity format.
        try:
            quantity = Decimal(str(quantity))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError("Invalid quantity.")

        if not quantity.is_finite() or quantity <= 0:
            raise ValidationError("Quantity must be greater than zero.")

        if quantity.as_tuple().exponent < -3:
            raise ValidationError(
                "Quantity cannot have more than 3 decimal places."
            )

        # 2. Validate movement type and source.
        valid_movement_types = StockMovement.MovementType.values
        valid_sources = StockMovement.Source.values

        if movement_type not in valid_movement_types:
            raise ValidationError("Invalid stock movement type.")

        if source not in valid_sources:
            raise ValidationError("Invalid stock movement source.")

        # 3. Validate source reference.
        if source_reference is not None:
            source_reference = source_reference.strip()

            if not source_reference:
                source_reference = None

            elif len(source_reference) > 128:
                raise ValidationError(
                    "Source reference cannot exceed 128 characters."
                )

        if not reason or not reason.strip():
            raise ValidationError("A reason is required.")

        # 4. Lock the product row.
        try:
            product = Product.objects.select_for_update().get(
                ProductId=product_id
            )
        except Product.DoesNotExist:
            raise ValidationError("Product does not exist.")

        # 5. Check for duplicate external events.
        if source_reference:
            duplicate_exists = StockMovement.objects.filter(
                source=source,
                source_reference=source_reference
            ).exists()

            if duplicate_exists:
                raise ValidationError(
                    "This stock movement has already been processed."
                )

        # 6. Validate unit of measurement.
        if (
            product.unit_of_measure == UnitOfMeasure.PIECE
            and quantity != quantity.to_integral_value()
        ):
            raise ValidationError(
                "PCS products only accept whole-number quantities."
            )

        previous_quantity = product.stock_quantity

        # 7. Calculate the new stock balance.
        if movement_type in [
            StockMovement.MovementType.RECEIPT,
            StockMovement.MovementType.RETURN,
            StockMovement.MovementType.RESTOCK,
        ]:
            new_quantity = previous_quantity + quantity

        elif movement_type in [
            StockMovement.MovementType.SALE,
            StockMovement.MovementType.DAMAGE
        ]:
            new_quantity = previous_quantity - quantity

        elif movement_type == StockMovement.MovementType.ADJUSTMENT:
            new_quantity = quantity

        else:
            raise ValidationError("Unsupported movement type.")

        quantity_change = new_quantity - previous_quantity

        # 8. Prevent negative stock.
        if new_quantity < 0:
            raise ValidationError("Insufficient stock.")

        # 9. Update product balance.
        product.stock_quantity = new_quantity
        product.save(update_fields=["stock_quantity", "updated_at"])

        # 10. Create the immutable ledger entry.
        try:
            with transaction.atomic():
                movement = StockMovement.objects.create(
                    product=product,
                    movement_type=movement_type,
                    source=source,
                    quantity=quantity,
                    quantity_change=quantity_change,
                    previous_quantity=previous_quantity,
                    new_quantity=new_quantity,
                    reason=reason.strip(),
                    created_by=created_by,
                    source_reference=source_reference
                )

        except IntegrityError:
            if (
                source_reference
                and StockMovement.objects.filter(
                    source=source,
                    source_reference=source_reference
                ).exists()
            ):
                raise ValidationError(
                    "This stock movement has already been processed."
                )

            raise

        return movement
