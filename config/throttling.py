"""Rate limiting that stays correct with several worker processes.

Django REST Framework's built-in throttles keep a history list per client in
the cache and rewrite it on every request. With a per-process cache every
worker counts separately (3 workers = 3x the limit), and even with a shared
cache two simultaneous requests can read the same history and both pass.

These throttles use one atomic counter per client per time window instead
(Redis INCR), so all workers share one limit and parallel requests cannot
slip past it.

Behaviour worth knowing
-----------------------
* Fixed windows: a client can use its limit just before and just after a
  window boundary (at most 2x briefly). Sensitive scopes therefore also have
  a longer window (login has per-minute and per-hour limits).
* Blocked requests still count, but only inside the window they were made
  in, so a flood of rejected requests carries nothing over into the next one.
* If the cache is unreachable the throttle FAILS OPEN: requests are allowed
  and the problem is logged. The alternative is a Redis outage taking the
  whole API (including login and checkout) down with it.
"""
import hashlib
import logging
import time

from rest_framework.throttling import SimpleRateThrottle

logger = logging.getLogger(__name__)

_WARN_EVERY_SECONDS = 60
_last_warning = None          # time of the last log line, or None if there was none yet


def _warn_cache_unavailable():
    """Log that rate limiting is off, at most once a minute per process."""
    global _last_warning

    now = time.monotonic()

    if _last_warning is None or now - _last_warning >= _WARN_EVERY_SECONDS:
        _last_warning = now
        logger.error(
            "Rate limiting is NOT being enforced: the cache is unreachable.",
            exc_info=True,
        )


class FixedWindowThrottle(SimpleRateThrottle):
    """Atomic fixed-window counter. Subclasses define scope and get_cache_key."""

    def allow_request(self, request, view):
        if self.rate is None:
            return True

        self.key = self.get_cache_key(request, view)

        if self.key is None:
            return True

        self.now = self.timer()
        window = int(self.now // self.duration)
        self.window_end = (window + 1) * self.duration
        counter = f"{self.key}:{window}"

        try:
            count = self._increment(counter)

        except Exception:
            _warn_cache_unavailable()
            return True

        return count <= self.num_requests

    def _increment(self, counter):
        ttl = int(self.duration) + 1

        # add() only succeeds for the first request in the window.
        if self.cache.add(counter, 1, ttl):
            return 1

        try:
            return self.cache.incr(counter)
        except ValueError:
            # The key expired between add() and incr(): start a new count.
            if self.cache.add(counter, 1, ttl):
                return 1

            return self.cache.incr(counter)

    def wait(self):
        return max(self.window_end - self.now, 1.0)


class StopAtFirstLimitMixin:
    """For views with a short and a long limit (per minute and per hour).

    DRF checks every throttle on every request, so a request blocked by the
    per-minute limit would still be charged to the per-hour one, and a few
    impatient retries could use up the hour. This stops at the first limit
    that fires: list the shortest windows first.
    """

    def check_throttles(self, request):
        for throttle in self.get_throttles():
            if not throttle.allow_request(request, self):
                self.throttled(request, throttle.wait())


# ----------------------------------------------------------------------
# who is being limited
# ----------------------------------------------------------------------

class IPScopeThrottle(FixedWindowThrottle):
    """One limit per client IP address."""

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope, "ident": self.get_ident(request),
        }


class UserScopeThrottle(FixedWindowThrottle):
    """One limit per signed-in user. Anonymous requests are not counted."""

    def get_cache_key(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return None

        return self.cache_format % {
            "scope": self.scope, "ident": request.user.pk,
        }


class BodyFieldThrottle(FixedWindowThrottle):
    """One limit per value of a request-body field (a username, an email).

    The value is lower-cased and hashed, so it is never stored in the cache
    as text and 'Alice' and ' alice ' share one counter. Requests without a
    usable value are not counted here (another throttle covers them).
    """

    field = None

    def get_cache_key(self, request, view):
        data = request.data
        value = data.get(self.field) if hasattr(data, "get") else None

        if not isinstance(value, str) or not value.strip():
            return None

        digest = hashlib.sha256(value.strip().lower().encode()).hexdigest()

        return self.cache_format % {"scope": self.scope, "ident": digest}


# ----------------------------------------------------------------------
# project-wide defaults (see REST_FRAMEWORK in settings)
# ----------------------------------------------------------------------

class AnonThrottle(FixedWindowThrottle):
    """Signed-out clients, per IP address."""

    scope = "anon"

    def get_cache_key(self, request, view):
        if request.user and request.user.is_authenticated:
            return None

        return self.cache_format % {
            "scope": self.scope, "ident": self.get_ident(request),
        }


class UserThrottle(FixedWindowThrottle):
    """Signed-in clients, per user."""

    scope = "user"

    def get_cache_key(self, request, view):
        if request.user and request.user.is_authenticated:
            ident = request.user.pk
        else:
            ident = self.get_ident(request)

        return self.cache_format % {"scope": self.scope, "ident": ident}