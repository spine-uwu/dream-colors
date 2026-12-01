from django.db import models
from django.conf import settings
from django.db.models import Q, F
from django.db.models.functions import Floor, Lower



class Category(models.Model):
    CategoryId = models.AutoField(primary_key=True)
    name = models.CharField(max_length=100, unique=True)
    slug = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower("name"), name="category_name_ci_unique"
            ),
        ]

    def __str__(self):
        return self.name


class Brand(models.Model):
    BrandId = models.AutoField(primary_key=True)
    name = models.CharField(max_length=100, unique=True)
    slug = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)    
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower("name"), name="brand_name_ci_unique"
            ),
        ]

    def __str__(self):
        return self.name


class UnitOfMeasure(models.TextChoices):
    PIECE = "PCS", "Pieces"
    GOJ = "GOJ", "Goj"


class Product(models.Model):
    ProductId = models.AutoField(primary_key=True)

    name = models.CharField(max_length=100, unique=True)
    slug = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)

    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name="products"
    )

    brand = models.ForeignKey(
        Brand,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products"
    )

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    unit_of_measure = models.CharField(
        max_length=3,
        choices=UnitOfMeasure.choices,
        default=UnitOfMeasure.PIECE
    )

    stock_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        default=0
    )

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def is_available(self):
        return self.stock_quantity > 0

    @property
    def is_sellable(self):
        """Visible and purchasable: the product and its category are active."""
        return self.is_active and self.category.is_active

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower("name"), name="product_name_ci_unique"
            ),
            models.CheckConstraint(
                condition=Q(unit_of_measure__in=["PCS", "GOJ"]),
                name="product_valid_unit_of_measure"
                ),
            models.CheckConstraint(
                condition=(
                    Q(unit_of_measure="GOJ") |
                    Q(stock_quantity=Floor(F("stock_quantity")))
                ),
                name="pcs_stock_must_be_whole"
            ),
            models.CheckConstraint(
                condition=Q(stock_quantity__gte=0),
                name="product_stock_non_negative"
            ),
        ]

    def __str__(self):
        return self.name



class ProductImage(models.Model):
    class ProcessingStatus(models.TextChoices):
        PENDING = "PENDING", "Pending"
        PROCESSING = "PROCESSING", "Processing"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"


    processing_status = models.CharField(
        max_length=20,
        choices=ProcessingStatus.choices,
        default=ProcessingStatus.PENDING
    )

    processing_error = models.TextField(
        blank=True,
        default=""
    )
    ProductImageId = models.AutoField(primary_key=True)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(upload_to='products/originals/', blank=True)
    processed_image = models.ImageField(upload_to='products/processed/', blank=True, null=True)
    crop_data = models.JSONField(default=dict, blank=True)
    is_primary = models.BooleanField(default=False)            #1st image decider
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['product'], 
                                    condition= models.Q(is_primary=True), 
                                    name='unique_primary_image_per_product')]
        
    def __str__(self):
        return f"{self.product.name} - Image {self.pk}"

class StockMovement(models.Model):

    class MovementType(models.TextChoices):
        RECEIPT = "RECEIPT", "Stock received"
        SALE = "SALE", "Sale"
        RETURN = "RETURN", "Customer return"
        DAMAGE = "DAMAGE", "Damaged stock"
        ADJUSTMENT = "ADJUSTMENT", "Stock adjustment"
        RESTOCK = "RESTOCK", "Order cancelled before shipment"

    class Source(models.TextChoices):
        WEBSITE = "WEBSITE", "Website"
        FACEBOOK = "FACEBOOK", "Facebook"
        MANUAL = "MANUAL", "Manual"
        SUPPLIER = "SUPPLIER", "Supplier"
        OTHER = "OTHER", "Other"

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="stock_movements"
    )

    movement_type = models.CharField(
        max_length=12,
        choices=MovementType.choices
    )

    source = models.CharField(
        max_length=10,
        choices=Source.choices
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3
    )

    quantity_change = models.DecimalField(
        max_digits=12,
        decimal_places=3
    )

    previous_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3
    )

    new_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3
    )

    reason = models.CharField(max_length=255)

    source_reference = models.CharField(
        max_length=128,
        null=True,
        blank=True
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_movements"
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
                models.CheckConstraint(
                    condition=models.Q(
                        movement_type__in=[
                        "RECEIPT", "SALE", "RETURN", "DAMAGE", "ADJUSTMENT",
                        "RESTOCK",
                    ]
                ),
                name="valid_stock_movement_type"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    source__in=[
                        "WEBSITE", "FACEBOOK", "MANUAL", "SUPPLIER", "OTHER"
                    ]
                ),
                name="valid_stock_movement_source"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="stock_movement_quantity_positive"
            ),
            models.UniqueConstraint(
                fields=["source", "source_reference"],
                condition=(
                    models.Q(source_reference__isnull=False) &
                    ~models.Q(source_reference="")
                ),
                name="unique_stock_source_reference"
            )
        ]

    def __str__(self):
        return f"{self.product.name} - {self.movement_type}"
















