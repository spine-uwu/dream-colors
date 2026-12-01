from django.contrib import admin
from .models import StockMovement
from .models import Product, Category, Brand, ProductImage


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'is_active', 'created_at', 'updated_at')
    search_fields = ('name','CategoryId')
    prepopulated_fields = {'slug': ('name',)}
    list_filter = ('is_active',)

@admin.register(Brand)
class BrandAdmin(admin.ModelAdmin):
    list_display = ('name', 'is_active', 'created_at')
    search_fields = ('name','BrandId')
    prepopulated_fields = {'slug': ('name',)}
    list_filter = ('is_active',)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    """Stock changes only through StockMovement (the inventory service);
    the unit is fixed once a product exists."""

    list_display = ('name', 'category', 'brand','is_available', 'price', 'created_at', 'updated_at')
    search_fields = ('name','ProductId')
    prepopulated_fields = {'slug': ('name',)}
    list_filter = ("is_active", "unit_of_measure",'category', 'brand')

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ("stock_quantity",)

        return ("stock_quantity", "unit_of_measure")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProductImage)
class ProductImageAdmin(admin.ModelAdmin):
    list_display = ('product', 'is_primary', 'created_at')
    list_filter = ('is_primary',)



@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    """The stock ledger is append-only through the inventory service."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    list_display = (
        "id",
        "product",
        "movement_type",
        "quantity",
        "source",
        "created_at",
    )
    list_filter = ("movement_type", "source")
    search_fields = ("product__name", "source_reference")
