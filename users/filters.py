import django_filters
from django.db.models import Q

from .models import User


class AdminUserFilter(django_filters.FilterSet):
    role = django_filters.ChoiceFilter(choices=User.Role.choices)
    is_active = django_filters.BooleanFilter()
    staff = django_filters.BooleanFilter(method="filter_staff")

    class Meta:
        model = User
        fields = ["role", "is_active"]

    def filter_staff(self, queryset, name, value):
        is_staff_account = ~Q(role=User.Role.CUSTOMER) | Q(is_superuser=True)

        if value:
            return queryset.filter(is_staff_account)

        return queryset.exclude(is_staff_account)
