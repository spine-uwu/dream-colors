from django.urls import include, path
from .views import (CartViewandClear, 
                    CartItemCreateView,
                    CartItemUpdateDeleteView)

urlpatterns = [
    path("", CartViewandClear.as_view(), name="cart-detail"),
    path(
        "items/",
        CartItemCreateView.as_view(),
        name="cart-item-create"),
    path(
        "items/<int:item_id>/",
        CartItemUpdateDeleteView.as_view(),
        name="cart-item-update"),

]
