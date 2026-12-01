import django_filters

from .models import Payment


class AdminPaymentFilter(django_filters.FilterSet):
    status = django_filters.ChoiceFilter(choices=Payment.Status.choices)
    order = django_filters.NumberFilter(field_name="order_id")
    review_required = django_filters.BooleanFilter()

    class Meta:
        model = Payment
        fields = ["status", "order", "review_required", "provider"]