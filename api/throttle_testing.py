"""Helpers for tests that exercise rate limits (test support only).

Throttle windows follow the wall clock: a new minute starts at :00. A test
that happens to straddle a minute boundary would see its counter reset in the
middle and fail, roughly one run in a hundred. So tests freeze the throttle
clock at the start of an hour: every window (minute or hour) then begins at
that instant and nothing can cross a boundary by accident. A test that needs
time to pass patches the clock again inside this context.
"""
import contextlib
from unittest import mock

from rest_framework.throttling import SimpleRateThrottle

FROZEN_NOW = 997_200.0            # a multiple of 3600 seconds

HIGH = "1000000/min"

SCOPES = (
    "anon", "user", "login", "login_user", "login_hour", "login_user_hour",
    "register", "payment_initiate", "payment_callback", "password_change",
    "password_forgot_ip", "password_forgot_email", "password_reset",
    "checkout", "image_upload", "probe",
)


@contextlib.contextmanager
def throttle_rates(**overrides):
    """Every scope effectively unlimited, except those given; clock frozen."""
    rates = {scope: HIGH for scope in SCOPES}
    rates.update(overrides)

    with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", rates), \
            mock.patch.object(SimpleRateThrottle, "timer", lambda throttle: FROZEN_NOW):
        yield