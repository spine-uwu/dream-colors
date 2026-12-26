from urllib.parse import urlencode
from api.idempotency import idempotent
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.models import Order
from users.permissions import IsAdminRole

from . import services
from .exceptions import PaymentGatewayError, PaymentsUnavailable
from .filters import AdminPaymentFilter
from .models import Payment, PaymentEvent, Refund
from .serializers import (
    AdminPaymentDetailSerializer,
    AdminPaymentSerializer,
    ClearReviewSerializer,
    CustomerPaymentSerializer,
    PaymentInitiateSerializer,
    RefundRequestSerializer,
    RefundSerializer,
)
from .throttles import PaymentCallbackThrottle, PaymentInitiateThrottle


def _to_api_error(exc):
    if hasattr(exc, "error_dict"):
        return ValidationError(exc.message_dict)

    return ValidationError(exc.messages)


class PaymentPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


# ----------------------------------------------------------------------
# customer
# ----------------------------------------------------------------------

class PaymentInitiateView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [PaymentInitiateThrottle]

    @idempotent("payment_initiate")
    def post(self, request):
        serializer = PaymentInitiateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            payment, redirect_url = services.initiate_payment(
                request.user, serializer.validated_data["order_id"]
            )
        except Order.DoesNotExist:
            return Response(
                {"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND
            )
        except PaymentsUnavailable as exc:
            return Response(
                {"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE
            )
        except PaymentGatewayError:
            return Response(
                {"detail": "The payment gateway could not start the payment. "
                           "Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response(
            {
                "payment_id": payment.pk,
                "tran_id": payment.tran_id,
                "status": payment.status,
                "amount": str(payment.amount),   # string, like every other money field
                "currency": payment.currency,
                "redirect_url": redirect_url,
            },
            status=status.HTTP_201_CREATED,
        )


class MyPaymentDetailView(generics.RetrieveAPIView):
    """A customer checking one of their own payments (404 for anyone else's)."""

    permission_classes = [IsAuthenticated]
    serializer_class = CustomerPaymentSerializer
    lookup_field = "tran_id"

    def get_queryset(self):
        return Payment.objects.filter(
            order__user=self.request.user
        ).select_related("order")


# ----------------------------------------------------------------------
# gateway callbacks (public: the gateway and the customer's browser)
# ----------------------------------------------------------------------

def _callback_data(request):
    data = request.data

    if hasattr(data, "dict"):
        return data.dict()

    return data if isinstance(data, dict) else {}


class GatewayCallbackView(APIView):
    """Public by necessity. Nothing in the request is trusted: the payment
    is always re-checked with the gateway before anything changes."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PaymentCallbackThrottle]
    source = None

    def post(self, request):
        result = services.process_gateway_callback(
            self.source,
            _callback_data(request),
            remote_addr=request.META.get("REMOTE_ADDR"),
        )

        return self.respond(result)

    def respond(self, result):
        raise NotImplementedError


class BrowserReturnView(GatewayCallbackView):
    """The customer's browser coming back from the gateway's payment page."""

    def respond(self, result):
        base = settings.PAYMENT_FRONTEND_RESULT_URL
        query = {"status": result.outcome}

        if result.payment is not None:
            query["order"] = result.payment.order.order_number

        separator = "&" if "?" in base else "?"

        # The target is fixed in settings, never taken from the request.
        return HttpResponseRedirect(f"{base}{separator}{urlencode(query)}")


class SuccessReturnView(BrowserReturnView):
    source = PaymentEvent.Source.SUCCESS_URL


class FailReturnView(BrowserReturnView):
    source = PaymentEvent.Source.FAIL_URL


class CancelReturnView(BrowserReturnView):
    source = PaymentEvent.Source.CANCEL_URL


class IPNView(GatewayCallbackView):
    """Server-to-server notification. 503 asks the gateway to retry."""

    source = PaymentEvent.Source.IPN

    def respond(self, result):
        if result.outcome == services.PENDING:
            return Response(
                {"status": "retry"}, status=status.HTTP_503_SERVICE_UNAVAILABLE
            )

        return Response({"status": "ok"})


# ----------------------------------------------------------------------
# admin
# ----------------------------------------------------------------------

class AdminPaymentView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]


class AdminPaymentListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, IsAdminRole]
    serializer_class = AdminPaymentSerializer
    pagination_class = PaymentPagination

    queryset = Payment.objects.select_related("order", "reviewed_by")
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_class = AdminPaymentFilter
    search_fields = ["tran_id", "order__order_number", "bank_tran_id", "val_id"]
    ordering_fields = ["created_at", "amount", "status"]
    ordering = ["-created_at", "-pk"]


class AdminPaymentDetailView(generics.RetrieveAPIView):
    permission_classes = [IsAuthenticated, IsAdminRole]
    serializer_class = AdminPaymentDetailSerializer
    queryset = Payment.objects.select_related(
        "order", "reviewed_by"
    ).prefetch_related("events", "refunds__requested_by")


class AdminPaymentRefundView(AdminPaymentView):
    @idempotent("payment_refund")
    def post(self, request, pk):
        get_object_or_404(Payment, pk=pk)

        serializer = RefundRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            refund = services.request_refund(
                pk, serializer.validated_data["reason"], request.user
            )
        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response(RefundSerializer(refund).data, status=status.HTTP_201_CREATED)


class AdminPaymentClearReviewView(AdminPaymentView):
    def post(self, request, pk):
        get_object_or_404(Payment, pk=pk)

        serializer = ClearReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            services.clear_review(pk, request.user, serializer.validated_data["note"])
        except DjangoValidationError as exc:
            raise _to_api_error(exc)

        return Response(AdminPaymentDetailSerializer(self._fresh(pk)).data)

    @staticmethod
    def _fresh(pk):
        return Payment.objects.select_related("order", "reviewed_by").prefetch_related(
            "events", "refunds__requested_by"
        ).get(pk=pk)


class AdminPaymentSyncView(AdminPaymentView):
    """Ask the gateway what happened to a payment right now."""

    def post(self, request, pk):
        get_object_or_404(Payment, pk=pk)

        services.sync_payment(pk, source=PaymentEvent.Source.ADMIN_SYNC)

        payment = Payment.objects.select_related("order", "reviewed_by").prefetch_related(
            "events", "refunds__requested_by"
        ).get(pk=pk)

        return Response(AdminPaymentDetailSerializer(payment).data)


class AdminRefundSyncView(AdminPaymentView):
    def post(self, request, pk):
        get_object_or_404(Refund, pk=pk)

        return Response(RefundSerializer(services.sync_refund(pk)).data)
