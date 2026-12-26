import logging
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter, OrderingFilter
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.views import APIView
from products.services.inventory import InventoryService
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError as DRFValidationError
from django.shortcuts import render, get_object_or_404
from .models import Category, Brand, Product, ProductImage, StockMovement
from rest_framework.generics import (ListCreateAPIView, 
                                    ListAPIView,
                                    RetrieveUpdateDestroyAPIView, 
                                    GenericAPIView,
                                    CreateAPIView,
                                    RetrieveAPIView,
                                    UpdateAPIView)

from .serializers import (  CategorySerializer, 
                            BrandSerializer, 
                            ProductImageSerializer,
                            ProductImageUploadSerializer,
                            StockMovementCreateSerializer,
                            StockMovementHistorySerializer,
                            AdminProductListSerializer,
                            AdminProductCreateSerializer,
                            AdminProductDetailSerializer,
                            AdminProductUpdateSerializer,
                            AdminProductStatusSerializer,
                            PublicProductListSerializer,
                            PublicProductDetailSerializer)

from .permissions import IsAdminOrReadOnly, IsAdminRole
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework import status
from django.db import transaction
from rest_framework.response import Response
from .image_validators import validate_product_image
from .image_processing import process_product_image
from products.pagination import StockMovementPagination, PublicProductPagination
from django.db.models import Prefetch, ProtectedError
from django.core.files.storage import default_storage
from .filters import AdminProductFilter
from rest_framework.settings import api_settings
from .throttles import ImageUploadThrottle

logger = logging.getLogger(__name__)


class ActiveForPublicMixin:
    """Customers only see active records; admins see everything."""

    def get_queryset(self):
        queryset = super().get_queryset()

        if not IsAdminRole().has_permission(self.request, self):
            queryset = queryset.filter(is_active=True)

        return queryset


class ProtectedDeleteMixin:
    """Return 409 instead of a 500 when related products block a delete."""

    protected_message = (
        "This record is still used by products. Deactivate it instead."
    )

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {"detail": self.protected_message},
                status=status.HTTP_409_CONFLICT,
            )


class CategoryListCreateView(ActiveForPublicMixin, ListCreateAPIView):
    queryset = Category.objects.order_by("name", "CategoryId")
    permission_classes = [IsAdminOrReadOnly]
    serializer_class = CategorySerializer


class CategoryDetailAPIView(
    ActiveForPublicMixin, ProtectedDeleteMixin, RetrieveUpdateDestroyAPIView
):
    queryset = Category.objects.all()
    permission_classes = [IsAdminOrReadOnly]
    serializer_class = CategorySerializer
    protected_message = (
        "This category still has products. Deactivate it instead."
    )


class BrandListCreateView(ActiveForPublicMixin, ListCreateAPIView):
    queryset = Brand.objects.order_by("name", "BrandId")
    permission_classes = [IsAdminOrReadOnly]
    serializer_class = BrandSerializer


class BrandDetailAPIView(ActiveForPublicMixin, RetrieveUpdateDestroyAPIView):
    queryset = Brand.objects.all()
    permission_classes = [IsAdminOrReadOnly]
    serializer_class = BrandSerializer


class ProductImageUploadAPIView(GenericAPIView):
    serializer_class = ProductImageUploadSerializer
    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [IsAdminOrReadOnly]
    throttle_classes = [*api_settings.DEFAULT_THROTTLE_CLASSES, ImageUploadThrottle]

    def post(self, request, pk):
        product = get_object_or_404(Product, pk=pk)

        serializer = self.get_serializer(
            data=request.data,
            context={"product": product}
        )

        serializer.is_valid(raise_exception=True)
        uploaded_file = serializer.validated_data["image"]
        is_primary = serializer.validated_data["is_primary"]
        image_info = validate_product_image(uploaded_file)

        # Create a database record to obtain its primary key.
        product_image = ProductImage.objects.create(
            product=product,
            is_primary=is_primary
        )

        try:
            process_product_image(
                product_image,
                uploaded_file,
                image_info
            )

        except Exception:
            product_image.refresh_from_db()

            return Response(
                {
                    "detail": "Image processing failed.",
                    "product_image_id": product_image.pk,
                    "processing_status": product_image.processing_status,
                    "processing_error": product_image.processing_error,
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        response_serializer = ProductImageSerializer(
            product_image,
            context={"request": request}
        )

        return Response(
            response_serializer.data,
            status=status.HTTP_201_CREATED
        )


class ProductImageRetryAPIView(GenericAPIView):
    serializer_class = ProductImageSerializer
    permission_classes = [IsAdminOrReadOnly]
    throttle_classes = [*api_settings.DEFAULT_THROTTLE_CLASSES, ImageUploadThrottle]

    def post(self, request, pk):
        product_image = get_object_or_404(
            ProductImage,
            pk=pk
        )

        if (
            product_image.processing_status
            != ProductImage.ProcessingStatus.FAILED
        ):
            return Response(
                {"detail": "Only failed images can be retried."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not product_image.image:
            return Response(
                {"detail": "Original image is unavailable. Upload it again."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            process_product_image(product_image)

        except Exception:
            product_image.refresh_from_db()

            return Response(
                {
                    "detail": "Image processing failed again.",
                    "processing_status": product_image.processing_status,
                    "processing_error": product_image.processing_error,
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        return Response(
            self.get_serializer(product_image).data,
            status=status.HTTP_200_OK
        )

class ProductImageSetPrimaryAPIView(GenericAPIView):
    permission_classes = [IsAdminOrReadOnly]

    def patch(self, request, pk):
        product_image = get_object_or_404(
            ProductImage,
            pk=pk
        )

        if product_image.processing_status != ProductImage.ProcessingStatus.COMPLETED:
            return Response(
                {"detail": "Only successfully processed images can be primary."},
                status=status.HTTP_400_BAD_REQUEST
            )

        with transaction.atomic():
            # Lock the product row to prevent concurrent primary-image changes.
            product = Product.objects.select_for_update().get(
                pk=product_image.product_id
            )

            ProductImage.objects.filter(
                product=product,
                is_primary=True
            ).update(is_primary=False)

            product_image.is_primary = True
            product_image.save(update_fields=["is_primary"])

        return Response(
            {
                "detail": "Primary image updated successfully.",
                "product_image_id": product_image.pk,
                "is_primary": product_image.is_primary
            },
            status=status.HTTP_200_OK
        )

MAX_BULK_IMAGES = 20
class ProductImageBulkUploadAPIView(GenericAPIView):
    serializer_class = ProductImageUploadSerializer
    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [IsAdminOrReadOnly]
    throttle_classes = [*api_settings.DEFAULT_THROTTLE_CLASSES, ImageUploadThrottle]

    def post(self, request, pk):
        product = get_object_or_404(Product, pk=pk)

        uploaded_files = request.FILES.getlist("images")

        if len(uploaded_files) > MAX_BULK_IMAGES:
            return Response(
                {"detail": f"Upload at most {MAX_BULK_IMAGES} images per request."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not uploaded_files:
            return Response(
                {"detail": "No images were provided."},
                status=status.HTTP_400_BAD_REQUEST
            )

        results = []
        successful = 0
        failed = 0

        for uploaded_file in uploaded_files:
            product_image = None
            filename = uploaded_file.name

            try:
                # Validate this image independently.
                image_info = validate_product_image(uploaded_file)

                # Create an image record.
                product_image = ProductImage.objects.create(
                    product=product,
                    is_primary=False
                )

                # Process and save the image.
                process_product_image(
                    product_image,
                    uploaded_file,
                    image_info
                )

                product_image.refresh_from_db()

                image_data = ProductImageSerializer(
                    product_image,
                    context={"request": request}
                ).data

                results.append({
                    "filename": filename,
                    "success": True,
                    "image": image_data
                })

                successful += 1

            except DRFValidationError as exc:
                results.append({
                    "filename": filename,
                    "success": False,
                    "error": str(exc.detail)
                })

                failed += 1

            except Exception:
                logger.exception(
                    "Bulk upload failed for file: %s",
                    filename
                )

                if product_image is not None:
                    product_image.refresh_from_db()

                    error_result = {
                        "filename": filename,
                        "success": False,
                        "product_image_id": product_image.pk,
                        "processing_status": product_image.processing_status,
                        "error": product_image.processing_error
                    }

                    # Preserve the record for retry only if its original
                    # image was successfully saved.
                    if product_image.image:
                        results.append(error_result)
                    else:
                        product_image.delete()
                        error_result.pop("product_image_id")
                        results.append(error_result)
                else:
                    results.append({
                        "filename": filename,
                        "success": False,
                        "error": "Image processing failed."
                    })

                failed += 1

        return Response(
            {
                "total": len(uploaded_files),
                "successful": successful,
                "failed": failed,
                "results": results
            },
            status=status.HTTP_207_MULTI_STATUS
        )

class StockMovementCreateView(APIView):

    permission_classes = [IsAuthenticated, IsAdminRole]

    def post(self, request, product_id):
        get_object_or_404(Product, pk=product_id)
        serializer = StockMovementCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            movement = InventoryService.record_movement(
                product_id=product_id,
                created_by=request.user,
                **serializer.validated_data
            )

        except DjangoValidationError as exc:
            return Response(
                {"detail": exc.messages},
                status=status.HTTP_400_BAD_REQUEST
            )

        return Response(
            {
                "message": "Stock movement recorded successfully.",
                "movement": {
                    "id": movement.id,
                    "product": movement.product_id,
                    "movement_type": movement.movement_type,
                    "source": movement.source,
                    "quantity": movement.quantity,
                    "previous_quantity": movement.previous_quantity,
                    "new_quantity": movement.new_quantity,
                    "quantity_change": movement.quantity_change,
                    "reason": movement.reason,
                    "source_reference": movement.source_reference,
                    "created_at": movement.created_at,
                }
            },
            status=status.HTTP_201_CREATED
        )

class StockMovementHistoryView(APIView):

    permission_classes = [IsAuthenticated, IsAdminRole]
    pagination_class = StockMovementPagination

    def get(self, request, product_id):
        get_object_or_404(Product, pk=product_id)
        movements = StockMovement.objects.filter(
            product_id=product_id
        ).select_related(
            "created_by"
        ).order_by(
            "-created_at",
            "-id"
        )

        paginator = self.pagination_class()
        paginated_movements = paginator.paginate_queryset(
            movements,
            request,
            view=self
        )

        serializer = StockMovementHistorySerializer(
            paginated_movements,
            many=True
        )

        return paginator.get_paginated_response(serializer.data)

class AdminProductListView(ListAPIView):

    serializer_class = AdminProductListSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]
    pagination_class = StockMovementPagination

    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AdminProductFilter
    search_fields = ["name", "slug"]
    ordering_fields = [
        "name",
        "price",
        "stock_quantity",
        "created_at",
        "updated_at",]

    ordering = ["-created_at", "-ProductId"]
    queryset = Product.objects.select_related("category", "brand")

class AdminProductCreateView(CreateAPIView):

    queryset = Product.objects.all()
    serializer_class = AdminProductCreateSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = serializer.save()

        # Return the full record (including ProductId) so clients can
        # continue with images and stock for the new product.
        return Response(
            AdminProductDetailSerializer(product).data,
            status=status.HTTP_201_CREATED,
        )

class AdminProductDetailView(RetrieveAPIView):
    serializer_class = AdminProductDetailSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]
    lookup_field = "ProductId"
    lookup_url_kwarg = "product_id"

    queryset = Product.objects.select_related(
        "category",
        "brand"
    )

class AdminProductUpdateView(UpdateAPIView):
    serializer_class = AdminProductUpdateSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]
    lookup_field = "ProductId"
    lookup_url_kwarg = "product_id"
    queryset = Product.objects.all()

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(
            instance, data=request.data, partial=partial
        )
        serializer.is_valid(raise_exception=True)
        product = serializer.save()

        return Response(AdminProductDetailSerializer(product).data)

class AdminProductStatusView(UpdateAPIView):
    serializer_class = AdminProductStatusSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]
    lookup_field = "ProductId"
    lookup_url_kwarg = "product_id"

    queryset = Product.objects.all()

class PublicProductListView(ListAPIView):
    serializer_class = PublicProductListSerializer
    permission_classes = [AllowAny]
    pagination_class = PublicProductPagination

    filter_backends = [
        DjangoFilterBackend,
        SearchFilter,
        OrderingFilter,
    ]

    filterset_fields = [
        "category",
        "brand",
    ]

    search_fields = [
        "name",
        "description",
        "category__name",
        "brand__name",
    ]

    ordering_fields = [
        "price",
        "created_at",
        "name",
    ]

    ordering = ["-created_at", "-ProductId"]

    queryset = Product.objects.filter(
        is_active=True,
        category__is_active=True
        ).select_related(
        "category",
        "brand"
    ).prefetch_related(
        Prefetch(
            "images",
            queryset=ProductImage.objects.filter(
                is_primary=True,
                processing_status=ProductImage.ProcessingStatus.COMPLETED,
                processed_image__gt=""
            )
        )
    ).order_by("-created_at", "-ProductId")

class PublicProductDetailView(RetrieveAPIView):
    serializer_class = PublicProductDetailSerializer
    permission_classes = [AllowAny]

    queryset = (
        Product.objects
        .filter(is_active=True, category__is_active=True)
        .select_related("category", "brand")
        .prefetch_related(
            Prefetch(
                "images",
                queryset=ProductImage.objects.filter(
                    processing_status=ProductImage.ProcessingStatus.COMPLETED,
                    processed_image__gt=""
                ).order_by("-is_primary", "created_at", "pk")
            )
        )
)

class ProductImageDeleteAPIView(APIView):
    """Delete an image and its files; promote another image if it was primary."""

    permission_classes = [IsAuthenticated, IsAdminRole]

    def delete(self, request, pk):
        product_id = (
            ProductImage.objects
            .filter(pk=pk)
            .values_list("product_id", flat=True)
            .first()
        )

        if product_id is None:
            return Response(
                {"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND
            )

        with transaction.atomic():
            # Same lock order as "set primary": product first, then images.
            product = Product.objects.select_for_update().get(pk=product_id)

            image = ProductImage.objects.filter(pk=pk).first()

            if image is None:  # deleted concurrently
                return Response(
                    {"detail": "Not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            was_primary = image.is_primary
            file_names = [
                f.name for f in (image.image, image.processed_image) if f
            ]

            image.delete()

            if was_primary:
                replacement = (
                    product.images
                    .filter(
                        processing_status=(
                            ProductImage.ProcessingStatus.COMPLETED
                        ),
                        processed_image__gt="",
                    )
                    .order_by("created_at", "pk")
                    .first()
                )

                if replacement is not None:
                    replacement.is_primary = True
                    replacement.save(update_fields=["is_primary"])

            def remove_files():
                for name in file_names:
                    try:
                        default_storage.delete(name)
                    except Exception:  # file cleanup must never fail the request
                        logger.exception("Could not delete file %s", name)

            transaction.on_commit(remove_files)

        return Response(status=status.HTTP_204_NO_CONTENT)







