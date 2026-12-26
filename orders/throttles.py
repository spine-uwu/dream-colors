from config.throttling import UserScopeThrottle


class CheckoutThrottle(UserScopeThrottle):
    """Orders placed per signed-in user. Real customers place a few orders
    a day; this only stops scripts and runaway retry loops."""

    scope = "checkout"