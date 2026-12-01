from decimal import Decimal
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from rest_framework import serializers
from .models import Category, Brand, Product, ProductImage, StockMovement
from .slugs import generate_unique_slug, validate_slug_format

try:  
    from psycopg.errors import UniqueViolation
except ImportError:  
    UniqueViolation = None


SLUG_FIELD_KWARGS = {"required": False, "allow_blank": True}


class NameAndSlugMixin:
    """Shared rules for Category, Brand and Product writes.

    * names are unique ignoring case
    * slug is optional: generated from the name when omitted/blank
    * a given slug must be lowercase-hyphenated
    * races on unique values become 400s, never 500s
    """

    DUPLICATE_MESSAGE = "A record with this name or slug already exists."

    def validate_name(self, value):
        queryset = self.Meta.model.objects.filter(name__iexact=value)

        if self.instance is not None:
            queryset = queryset.exclude(pk=self.instance.pk)

        if queryset.exists():
            raise serializers.ValidationError(
                "A record with this name already exists."
            )

        return value

    def validate_slug(self, value):
        value = value.strip()

        if not value:
            return value

        try:
            validate_slug_format(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)

        return value

    @staticmethod
    def _is_unique_violation(exc):
        return UniqueViolation is not None and isinstance(
            exc.__cause__, UniqueViolation
        )

    def create(self, validated_data):
        model = self.Meta.model
        slug_was_given = bool(validated_data.get("slug"))

        for attempt in range(5):
            if not slug_was_given:
                validated_data["slug"] = generate_unique_slug(
                    model, validated_data["name"]
                )

            try:
                with transaction.atomic():
                    return super().create(validated_data)
            except IntegrityError as exc:
                if not self._is_unique_violation(exc):
                    raise

                # An auto-generated slug can race with another request:
                # generate a fresh one and retry.
                if slug_was_given:
                    break

        raise serializers.ValidationError(self.DUPLICATE_MESSAGE)

    def update(self, instance, validated_data):
        if "slug" in validated_data and not validated_data["slug"]:
            validated_data.pop("slug")

        try:
            with transaction.atomic():
                return super().update(instance, validated_data)
        except IntegrityError as exc:
            if not self._is_unique_violation(exc):
                raise

            raise serializers.ValidationError(self.DUPLICATE_MESSAGE)


class CategorySerializer(NameAndSlugMixin, serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = [
            "CategoryId",
            "name",
            "slug",
            "description",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["CategoryId", "created_at", "updated_at"]
        extra_kwargs = {"slug": SLUG_FIELD_KWARGS}


class BrandSerializer(NameAndSlugMixin, serializers.ModelSerializer):
    class Meta:
        model = Brand
        fields = [
            "BrandId",
            "name",
            "slug",
            "description",
            "is_active",
            "created_at",
        ]
        read_only_fields = ["BrandId", "created_at"]
        extra_kwargs = {"slug": SLUG_FIELD_KWARGS}

class ProductImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductImage
        fields = [
            "ProductImageId",
            "image",
            "processed_image",
            "is_primary",
            "processing_status",
            "created_at",
        ]
        read_only_fields = fields


    def validate(self, attrs):
        product = self.context['product']
        is_primary = attrs.get('is_primary', False)

        if is_primary and product.images.filter(is_primary=True).exists():
            raise serializers.ValidationError(
                "This product already has a primary Image"
            )
        return attrs


class ProductImageUploadSerializer(serializers.Serializer):
    image = serializers.FileField(write_only=True)
    is_primary = serializers.BooleanField(
        required=False,
        default=False
    )

    def validate_image(self, uploaded_file):
        from .image_validators import validate_product_image

        # Validate the actual image content.
        validate_product_image(uploaded_file)

        return uploaded_file

    def validate(self, attrs):
        product = self.context["product"]

        if (
            attrs["is_primary"]
            and product.images.filter(is_primary=True).exists()
        ):
            raise serializers.ValidationError({
                "is_primary": "This product already has a primary image."
            })

        return attrs



class CategorySummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ['CategoryId', 'name', 'slug']


class BrandSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Brand
        fields = ['BrandId', 'name', 'slug']


# class ProductSerializer(serializers.ModelSerializer):
#     category = CategorySummarySerializer(read_only = True)
#     brand = BrandSummarySerializer(read_only = True)
#     image = ProductImageSerializer(many = True, read_only = True)

#     class Meta:
#         model = Product
#         fields = '__all__'

# class ProductWriteSerializer(serializers.ModelSerializer):
#     class Meta:
#         model = Product
#         fields = [
#             'ProductId',
#             'name',
#             'slug',
#             'description',
#             'category',
#             'brand',
#             'price',
#             'is_available'
#         ]
#         read_only_fields = ['ProductId']        


class StockMovementCreateSerializer(serializers.Serializer):

    # RESTOCK is written only by the order-cancellation service.
    movement_type = serializers.ChoiceField(
        choices=[
            choice
            for choice in StockMovement.MovementType.choices
            if choice[0] != StockMovement.MovementType.RESTOCK
        ]
    )

    source = serializers.ChoiceField(
        choices=StockMovement.Source.choices
    )

    quantity = serializers.DecimalField(
        max_digits=12,
        decimal_places=3,
        min_value=Decimal("0.001")
    )

    reason = serializers.CharField(max_length=255)

    source_reference = serializers.CharField(
        max_length=128,
        required=False,
        allow_null=True,
        allow_blank=True
    )

class StockMovementHistorySerializer(serializers.ModelSerializer):

    created_by_username = serializers.CharField(
        source="created_by.username",
        read_only=True,
        default=None
    )

    class Meta:
        model = StockMovement
        fields = [
            "id",
            "movement_type",
            "source",
            "quantity",
            "quantity_change",
            "previous_quantity",
            "new_quantity",
            "reason",
            "source_reference",
            "created_by",
            "created_by_username",
            "created_at",
        ]

        read_only_fields = fields

class AdminProductListSerializer(serializers.ModelSerializer):

    class Meta:
        model = Product

        fields = [
            "ProductId",
            "name",
            "slug",
            "description",
            "category",
            "brand",
            "price",
            "unit_of_measure",
            "stock_quantity",
            "is_active",
            "is_available",
            "created_at",
            "updated_at",
        ]

        read_only_fields = fields


class AdminProductCreateSerializer(NameAndSlugMixin, serializers.ModelSerializer):

    price = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"))

    class Meta:
        model = Product
        fields = [
            "name",
            "slug",
            "description",
            "category",
            "brand",
            "price",
            "unit_of_measure",
        ]
        extra_kwargs = {"slug": SLUG_FIELD_KWARGS}

class AdminProductDetailSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = [
            "ProductId",
            "name",
            "slug",
            "description",
            "category",
            "brand",
            "price",
            "unit_of_measure",
            "stock_quantity",
            "is_active",
            "is_available",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

class AdminProductUpdateSerializer(
    NameAndSlugMixin, serializers.ModelSerializer
):
    price = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01")
    )

    class Meta:
        model = Product
        fields = [
            "name",
            "slug",
            "description",
            "category",
            "brand",
            "price",
            "unit_of_measure",
            "is_active",
        ]
        extra_kwargs = {"slug": SLUG_FIELD_KWARGS}

    def validate_unit_of_measure(self, value):
        # Stock, carts and orders are all expressed in this unit, so it is
        # fixed once the product exists.
        if (
            self.instance is not None
            and value != self.instance.unit_of_measure
        ):
            raise serializers.ValidationError(
                "Unit of measure cannot be changed after creation."
            )

        return value

class AdminProductStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = ["is_active"]

class PublicProductListSerializer(serializers.ModelSerializer):
    primary_image = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            "ProductId",
            "name",
            "slug",
            "description",
            "category",
            "brand",
            "price",
            "unit_of_measure",
            "is_available",
            "primary_image",
        ]
        read_only_fields = fields

    def get_primary_image(self, obj):
        for image in obj.images.all():
            if (
                image.is_primary
                and image.processing_status == ProductImage.ProcessingStatus.COMPLETED
                and image.processed_image
            ):
                return PublicProductImageSerializer(
                    image,
                    context=self.context
                ).data["image_url"]

        return None



class PublicProductImageSerializer(serializers.ModelSerializer):
    image_url = serializers.ImageField(
        source="processed_image",
        read_only=True
    )

    class Meta:
        model = ProductImage
        fields = [
            "ProductImageId",
            "image_url",
            "is_primary",
        ]

class PublicProductDetailSerializer(serializers.ModelSerializer):
    category = CategorySummarySerializer(read_only=True)
    brand = BrandSummarySerializer(read_only=True)

    images = PublicProductImageSerializer(
        many=True,
        read_only=True
    )

    class Meta:
        model = Product
        fields = [
            "ProductId",
            "name",
            "slug",
            "description",
            "category",
            "brand",
            "price",
            "unit_of_measure",
            "is_available",
            "images",
            "created_at",
        ]
