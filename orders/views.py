from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.settings import api_settings
from .throttles import CheckoutThrottle
from api.idempotency import idempotent

from .models import Order, OrderStatusHistory, PaymentHistory
from .permissions import IsAdminRole
from .serializers import (
    AdminOrderDetailSerializer,
    AdminOrderListSerializer,
    CheckoutSerializer,
    OrderStatusHistorySerializer,
    OrderStatusUpdateSerializer,
    PaymentHistorySerializer,
    PaymentStatusUpdateSerializer,
    CustomerOrderListSerializer,
    CustomerOrderDetailSerializer
)
from .services import (
    checkout_order,
    transition_order_status,
    transition_payment_status,
)


def _to_api_error(exc):
    """Convert a Django ValidationError into a DRF ValidationError."""
    if hasattr(exc, "error_dict"):
        return ValidationError(exc.message_dict)

    return ValidationError(exc.messages)


class CheckoutView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [*api_settings.DEFAULT_THROTTLE_CLASSES, CheckoutThrottle]

    @idempotent("checkout", atomic=True)
    def post(self, request):
        serializer = CheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            order = checkout_order(
                user=request.user,
                address_id=serializer.validated_data["address_id"],
                cart_item_ids=serializer.validated_data.get(
                    "cart_item_ids"
                ),
                customer_note=serializer.validated_data.get(
                    "customer_note", ""
                ),
                payment_method=serializer.validated_data.get(
                    "payment_method", "COD"
                ),
            )

        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response(
            {
                "message": "Order placed successfully.",
                "order": {
                    "id": order.pk,
                    "order_number": order.order_number,
                    "status": order.status,
                    "payment_method": order.payment_method,
                    "payment_status": order.payment_status,
                    "subtotal": str(order.subtotal),
                    "delivery_charge": str(order.delivery_charge),
                    "discount_amount": str(order.discount_amount),
                    "total_amount": str(order.total_amount),
                    "shipping_address": {
                        "name": order.shipping_name,
                        "phone": order.shipping_phone,
                        "address_details": (
                            order.shipping_address_details
                        ),
                        "city": order.shipping_city,
                    },
                    "items": [
                        {
                            "product_id": item.product_id,
                            "product_name": item.product_name,
                            "unit_price": str(item.unit_price),
                            "quantity": str(item.quantity),
                            "unit": item.unit,
                            "subtotal": str(item.subtotal),
                        }
                        for item in order.items.all()
                    ],
                    "created_at": order.created_at,
                },
            },
            status=status.HTTP_201_CREATED,
        )


class OrderPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class AdminOrderListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    serializer_class = AdminOrderListSerializer
    pagination_class = OrderPagination

    filter_backends = [
        SearchFilter,
        OrderingFilter,
    ]

    search_fields = [
        "order_number",
        "user__username",
        "user__email",
    ]

    ordering_fields = [
        "created_at",
        "total_amount",
        "status",
    ]

    ordering = ["-created_at", "-id"]

    def get_queryset(self):
        queryset = Order.objects.select_related("user").all()

        order_status = self.request.query_params.get("status")
        payment_status = self.request.query_params.get(
            "payment_status"
        )

        if order_status:
            queryset = queryset.filter(status=order_status)

        if payment_status:
            queryset = queryset.filter(
                payment_status=payment_status
            )

        return queryset


class AdminOrderDetailView(generics.RetrieveAPIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    serializer_class = AdminOrderDetailSerializer

    queryset = (
        Order.objects
        .select_related("user")
        .prefetch_related("items")
    )


class AdminOrderStatusUpdateView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def patch(self, request, pk):
        serializer = OrderStatusUpdateSerializer(
            data=request.data
        )
        serializer.is_valid(raise_exception=True)

        try:
            order = transition_order_status(
                order_id=pk,
                new_status=serializer.validated_data["status"],
                changed_by=request.user,
                note=serializer.validated_data.get("note", ""),
            )

        except Order.DoesNotExist:
            return Response(
                {"detail": "Order not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response({
            "message": "Order status updated successfully.",
            "order_id": order.pk,
            "order_number": order.order_number,
            "status": order.status,
        })


class AdminOrderHistoryView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    serializer_class = OrderStatusHistorySerializer

    def get_queryset(self):
        order = get_object_or_404(
            Order,
            pk=self.kwargs["pk"],
        )

        return (
            OrderStatusHistory.objects
            .filter(order=order)
            .select_related("changed_by")
        )

class AdminOrderPaymentUpdateView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def patch(self, request, pk):
        serializer = PaymentStatusUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            order = transition_payment_status(
                order_id=pk,
                new_status=serializer.validated_data["payment_status"],
                changed_by=request.user,
                note=serializer.validated_data.get("note", ""),
            )

        except Order.DoesNotExist:
            return Response(
                {"detail": "Order not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response({
            "message": "Payment status updated successfully.",
            "order_id": order.pk,
            "order_number": order.order_number,
            "payment_status": order.payment_status,
        }, status=status.HTTP_200_OK)


class AdminOrderPaymentHistoryView(generics.ListAPIView):
    serializer_class = PaymentHistorySerializer
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get_queryset(self):
        get_object_or_404(Order, pk=self.kwargs["pk"])

        return (
            PaymentHistory.objects
            .filter(order_id=self.kwargs["pk"])
            .select_related("changed_by")
        )

# ==========================================================
# CUSTOMER: own orders (read-only)
# ==========================================================

class MyOrderListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = CustomerOrderListSerializer
    pagination_class = OrderPagination

    def get_queryset(self):
        queryset = (
            Order.objects
            .filter(user=self.request.user)
            .annotate(item_count=Count("items"))
            .order_by("-created_at", "-pk")
        )

        order_status = self.request.query_params.get("status")

        if order_status:
            queryset = queryset.filter(status=order_status)

        return queryset


class MyOrderDetailView(generics.RetrieveAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = CustomerOrderDetailSerializer

    def get_queryset(self):
        # Filtering by owner makes other customers' orders a 404,
        # so order IDs cannot be probed.
        return (
            Order.objects
            .filter(user=self.request.user)
            .prefetch_related("items", "status_history")
        )


