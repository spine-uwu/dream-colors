from django.urls import path

from .views import (
    AdminOrderDetailView,
    AdminOrderHistoryView,
    AdminOrderListView,
    AdminOrderPaymentHistoryView,
    AdminOrderPaymentUpdateView,
    AdminOrderStatusUpdateView,
    CheckoutView,
    MyOrderDetailView,
    MyOrderListView,
)


urlpatterns = [
    # Customer checkout
    path("checkout/", CheckoutView.as_view(), name="checkout"),

    # Customer: own orders
    path("my/", MyOrderListView.as_view(), name="my-order-list"),
    path("my/<int:pk>/", MyOrderDetailView.as_view(), name="my-order-detail"),

    # Admin order management
    path("admin/", AdminOrderListView.as_view(), name="admin-order-list"),
    path("admin/<int:pk>/", AdminOrderDetailView.as_view(), name="admin-order-detail"),
    path("admin/<int:pk>/status/", AdminOrderStatusUpdateView.as_view(), name="admin-order-status"),
    path("admin/<int:pk>/history/", AdminOrderHistoryView.as_view(), name="admin-order-history"),
    path("admin/<int:pk>/payment/", AdminOrderPaymentUpdateView.as_view(), name="admin-order-payment-update"),
    path("admin/<int:pk>/payment/history/", AdminOrderPaymentHistoryView.as_view(), name="admin-order-payment-history"),
]