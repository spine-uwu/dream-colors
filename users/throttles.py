import hashlib

from rest_framework.throttling import SimpleRateThrottle


class LoginIPThrottle(SimpleRateThrottle):
    """Limits login attempts per client IP address."""

    scope = "login"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope, "ident": self.get_ident(request),
        }


class LoginUsernameThrottle(SimpleRateThrottle):
    """Limits login attempts per submitted username, so one account cannot
    be brute-forced from many IP addresses."""

    scope = "login_user"

    def get_cache_key(self, request, view):
        data = request.data
        username = data.get("username") if hasattr(data, "get") else None

        if not isinstance(username, str) or not username.strip():
            return None

        digest = hashlib.sha256(username.strip().lower().encode()).hexdigest()

        return self.cache_format % {"scope": self.scope, "ident": digest}


class RegisterThrottle(SimpleRateThrottle):
    """Limits account creation per client IP address."""

    scope = "register"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope, "ident": self.get_ident(request),
        }