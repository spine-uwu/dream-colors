from django.conf import settings
from django.core.checks import Error, Warning, register


@register()
def payment_configuration(app_configs, **kwargs):
    problems = []

    if not settings.PAYMENTS_ENABLED:
        return problems

    if not settings.SSLCOMMERZ_STORE_ID or not settings.SSLCOMMERZ_STORE_PASSWORD:
        problems.append(Error(
            "PAYMENTS_ENABLED is on but SSLCOMMERZ_STORE_ID or "
            "SSLCOMMERZ_STORE_PASSWORD is missing.",
            id="payments.E001",
        ))

    if not settings.DEBUG:
        if settings.SSLCOMMERZ_SANDBOX:
            problems.append(Warning(
                "SSLCOMMERZ_SANDBOX is on while DEBUG is off: customers "
                "would pay with test money. Set SSLCOMMERZ_SANDBOX=false "
                "with your live credentials.",
                id="payments.W001",
            ))

        for name in ("PAYMENT_PUBLIC_BASE_URL", "PAYMENT_FRONTEND_RESULT_URL"):
            if not getattr(settings, name).startswith("https://"):
                problems.append(Warning(
                    f"{name} should be an https:// URL in production.",
                    id="payments.W002",
                ))

    return problems