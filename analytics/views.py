from decimal import Decimal

from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsAdminRole

from . import params, services


def to_json_safe(value):
    """Decimals become strings ("5000.00"), like every other API in this
    project. DRF's JSON encoder would otherwise turn them into floats."""
    if isinstance(value, Decimal):
        return format(value, "f")

    if isinstance(value, dict):
        return {key: to_json_safe(item) for key, item in value.items()}

    if isinstance(value, (list, tuple)):
        return [to_json_safe(item) for item in value]

    return value


class AnalyticsView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def respond(self, payload):
        return Response(to_json_safe(payload))


class OverviewView(AnalyticsView):
    def get(self, request):
        from_date, to_date = params.parse_date_range(request.query_params)
        threshold = params.parse_threshold(request.query_params)

        return self.respond(services.overview(from_date, to_date, threshold))


class SalesSeriesView(AnalyticsView):
    def get(self, request):
        from_date, to_date = params.parse_date_range(request.query_params)
        interval = params.parse_interval(
            request.query_params, from_date, to_date
        )

        return self.respond(services.sales_series(from_date, to_date, interval))


class TopProductsView(AnalyticsView):
    def get(self, request):
        from_date, to_date = params.parse_date_range(request.query_params)
        metric, unit = params.parse_metric_and_unit(request.query_params)
        limit = params.parse_limit(request.query_params, default=10, maximum=100)

        return self.respond(
            services.top_products(from_date, to_date, metric, unit, limit)
        )


class CategorySalesView(AnalyticsView):
    def get(self, request):
        from_date, to_date = params.parse_date_range(request.query_params)

        return self.respond(services.category_sales(from_date, to_date))


class InventoryView(AnalyticsView):
    def get(self, request):
        threshold = params.parse_threshold(request.query_params)
        limit = params.parse_limit(request.query_params, default=50, maximum=200)

        return self.respond(services.inventory(threshold, limit))

