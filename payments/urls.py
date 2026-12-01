from django.urls import path

from .views import (
    AdminPaymentClearReviewView,
    AdminPaymentDetailView,
    AdminPaymentListView,
    AdminPaymentRefundView,
    AdminPaymentSyncView,
    AdminRefundSyncView,
    CancelReturnView,
    FailReturnView,
    IPNView,
    MyPaymentDetailView,
    PaymentInitiateView,
    SuccessReturnView,
)

urlpatterns = [
    # Customer
    path("payments/initiate/", PaymentInitiateView.as_view(), name="payment-initiate"),

    # Gateway callbacks (public; every one re-verifies with the gateway)
    path("payments/sslcommerz/success/", SuccessReturnView.as_view(), name="sslcommerz-success"),
    path("payments/sslcommerz/fail/", FailReturnView.as_view(), name="sslcommerz-fail"),
    path("payments/sslcommerz/cancel/", CancelReturnView.as_view(), name="sslcommerz-cancel"),
    path("payments/sslcommerz/ipn/", IPNView.as_view(), name="sslcommerz-ipn"),

    path("payments/<str:tran_id>/", MyPaymentDetailView.as_view(), name="payment-detail"),

    # Admin
    path("admin/payments/", AdminPaymentListView.as_view(), name="admin-payment-list"),
    path("admin/payments/<int:pk>/", AdminPaymentDetailView.as_view(), name="admin-payment-detail"),
    path("admin/payments/<int:pk>/refund/", AdminPaymentRefundView.as_view(), name="admin-payment-refund"),
    path("admin/payments/<int:pk>/clear-review/", AdminPaymentClearReviewView.as_view(), name="admin-payment-clear-review"),
    path("admin/payments/<int:pk>/sync/", AdminPaymentSyncView.as_view(), name="admin-payment-sync"),
    path("admin/refunds/<int:pk>/sync/", AdminRefundSyncView.as_view(), name="admin-refund-sync"),
]