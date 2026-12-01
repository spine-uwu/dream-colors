from rest_framework.throttling import SimpleRateThrottle


class PaymentInitiateThrottle(SimpleRateThrottle):
    """Limits payment attempts per signed-in user."""

    scope = "payment_initiate"

    def get_cache_key(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return None

        return self.cache_format % {"scope": self.scope, "ident": request.user.pk}


class PaymentCallbackThrottle(SimpleRateThrottle):
    """Limits the public gateway callbacks per client IP address."""

    scope = "payment_callback"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope, "ident": self.get_ident(request),
        }