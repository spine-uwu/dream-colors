from django.contrib import admin

from .models import Cart, CartItem


class CartItemInline(admin.TabularInline):
    model = CartItem
    extra = 0
    readonly_fields = (
        "product",
        "quantity",
        "created_at",
        "updated_at",
    )
    can_delete = False


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    list_display = (
        "CartId",
        "user",
        "created_at",
        "updated_at",
    )

    search_fields = (
        "user__username",
        "user__email",
    )

    readonly_fields = (
        "user",
        "created_at",
        "updated_at",
    )

    inlines = [CartItemInline]


@admin.register(CartItem)
class CartItemAdmin(admin.ModelAdmin):
    list_display = (
        "CartItemId",
        "cart",
        "product",
        "quantity",
        "updated_at",
    )

    list_select_related = (
        "cart",
        "product",
        "cart__user",
    )

    readonly_fields = (
        "cart",
        "product",
        "quantity",
        "created_at",
        "updated_at",
    )


