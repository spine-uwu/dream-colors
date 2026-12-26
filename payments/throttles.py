from config.throttling import IPScopeThrottle, UserScopeThrottle


class PaymentInitiateThrottle(UserScopeThrottle):
    """Payment attempts per signed-in user."""

    scope = "payment_initiate"


class PaymentCallbackThrottle(IPScopeThrottle):
    """The public gateway callbacks per client IP address."""

    scope = "payment_callback"