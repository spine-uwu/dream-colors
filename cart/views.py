from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework import status
from .serializers import (
    CartSerializer,
    AddCartItemSerializer,
    UpdateCartItemSerializer
)
from .services import (
    get_or_create_cart,
    add_item,
    update_item_quantity,
    remove_item,
    clear_cart,
)
from .models import (Cart,
                    
                    )
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError as DRFValidationError


class CartViewandClear(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        cart = get_or_create_cart(request.user)

        cart = Cart.objects.prefetch_related(
            "items__product"
        ).get(pk=cart.pk)

        serializer = CartSerializer(cart)

        return Response(serializer.data)
    
    def delete(self, request):
        clear_cart(request.user)

        return Response(
            {"message": "Cart cleared successfully."},
            status=status.HTTP_200_OK,
        )


class CartItemCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = AddCartItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            cart_item = add_item(
                user=request.user,
                product_id=serializer.validated_data["product_id"],
                quantity=serializer.validated_data["quantity"],
            )
        except DjangoValidationError as exc:
            raise DRFValidationError(detail=exc.messages) from exc

        return Response(
            {
                "message": "Product added to cart successfully.",
                "CartItemId": cart_item.CartItemId,
            },
            status=status.HTTP_201_CREATED,
        )


class CartItemUpdateDeleteView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, item_id):
        serializer = UpdateCartItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            cart_item = update_item_quantity(
                user=request.user,
                item_id=item_id,
                quantity=serializer.validated_data["quantity"],
            )
        except DjangoValidationError as exc:
            raise DRFValidationError(detail=exc.messages) from exc

        return Response(
            {
                "message": "Cart item updated successfully.",
                "CartItemId": cart_item.CartItemId,
                "quantity": str(cart_item.quantity),
            },
            status=status.HTTP_200_OK,
        )
    
    def delete(self, request, item_id):
        try:
            remove_item(
                user=request.user,
                item_id=item_id,
            )
        except DjangoValidationError as exc:
            raise DRFValidationError(detail=exc.messages) from exc

        return Response(
            {"message": "Cart item removed successfully."},
            status=status.HTTP_200_OK,
        )









