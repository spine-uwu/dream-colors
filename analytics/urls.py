from django.urls import path

from .views import (
    CategorySalesView,
    InventoryView,
    OverviewView,
    SalesSeriesView,
    TopProductsView,
)

urlpatterns = [
    path("overview/", OverviewView.as_view(), name="analytics-overview"),
    path("sales/", SalesSeriesView.as_view(), name="analytics-sales"),
    path("top-products/", TopProductsView.as_view(), name="analytics-top-products"),
    path("category-sales/", CategorySalesView.as_view(), name="analytics-category-sales"),
    path("inventory/", InventoryView.as_view(), name="analytics-inventory"),
]
