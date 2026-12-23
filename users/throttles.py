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

class PasswordChangeThrottle(SimpleRateThrottle):
    """Limits password changes per signed-in user (guards the old password)."""

    scope = "password_change"

    def get_cache_key(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return None

        return self.cache_format % {"scope": self.scope, "ident": request.user.pk}


class PasswordForgotIPThrottle(SimpleRateThrottle):
    """Limits reset-email requests per client IP address."""

    scope = "password_forgot_ip"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope, "ident": self.get_ident(request),
        }


class PasswordForgotEmailThrottle(SimpleRateThrottle):
    """Limits reset emails per address, so nobody can flood an inbox."""

    scope = "password_forgot_email"

    def get_cache_key(self, request, view):
        data = request.data
        email = data.get("email") if hasattr(data, "get") else None

        if not isinstance(email, str) or not email.strip():
            return None

        digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()

        return self.cache_format % {"scope": self.scope, "ident": digest}


class PasswordResetThrottle(SimpleRateThrottle):
    """Limits reset attempts per client IP address."""

    scope = "password_reset"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope, "ident": self.get_ident(request),
        }