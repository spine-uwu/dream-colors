import django_filters

from .models import Product


class AdminProductFilter(django_filters.FilterSet):
    in_stock = django_filters.BooleanFilter(method="filter_in_stock")
    max_stock = django_filters.NumberFilter(
        field_name="stock_quantity", lookup_expr="lte"
    )

    class Meta:
        model = Product
        fields = ["category", "brand", "is_active", "unit_of_measure"]

    def filter_in_stock(self, queryset, name, value):
        if value:
            return queryset.filter(stock_quantity__gt=0)

        return queryset.filter(stock_quantity__lte=0)