"""Password change and reset. Rules live here; views stay thin.

Design
------
* Forgot-password never reveals whether an account exists: same answer
  either way, and a failing mail server is hidden from the caller.
* Reset links are Django's signed, time-limited, single-use tokens. They are
  bound to the account's current password hash, so using one (or changing
  the password any other way) invalidates it.
* Every failure of a reset link looks the same to the caller.
* Any password change signs the account out everywhere.
"""
import logging
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework.authtoken.models import Token

from .models import User, UserAuditLog

logger = logging.getLogger(__name__)

INVALID_LINK = "This password reset link is invalid or has expired."


class InvalidResetLink(Exception):
    """Every way a reset link can be wrong looks the same to the caller."""


def _audit(user, action):
    UserAuditLog.objects.create(
        actor=user, target=user, target_username=user.username,
        action=action, changes={},
    )


def _greeting(user):
    return user.first_name or user.username


def _send(user, subject, body):
    """Send an email; a mail-server problem must never break the request."""
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [user.email])
    except Exception:
        logger.exception("Could not send a password email (user id %s)", user.pk)


def _validate_new_password(password, user):
    try:
        validate_password(password, user)
    except ValidationError as exc:
        raise ValidationError({"new_password": list(exc.messages)})


# ----------------------------------------------------------------------
# change (signed in)
# ----------------------------------------------------------------------

def change_password(user, old_password, new_password):
    """Change a signed-in user's password; returns a fresh API token.

    Every other session is signed out; the caller keeps working with the
    returned token.
    """
    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=user.pk)

        # Checked under the lock so concurrent requests cannot both succeed
        # with the same old password.
        if not locked.check_password(old_password):
            raise ValidationError({"old_password": "Incorrect password."})

        if old_password == new_password:
            raise ValidationError(
                {"new_password": "The new password must be different from the old one."}
            )

        _validate_new_password(new_password, locked)

        locked.set_password(new_password)
        locked.save(update_fields=["password", "updated_at"])

        Token.objects.filter(user=locked).delete()
        token = Token.objects.create(user=locked)

        _audit(locked, UserAuditLog.Action.PASSWORD_CHANGED)

    _notify_changed(locked)

    return token


# ----------------------------------------------------------------------
# forgot / reset (signed out)
# ----------------------------------------------------------------------

def _reset_link(user):
    query = urlencode({
        "uid": urlsafe_base64_encode(force_bytes(user.pk)),
        "token": default_token_generator.make_token(user),
    })
    base = settings.PASSWORD_RESET_FRONTEND_URL
    separator = "&" if "?" in base else "?"

    return f"{base}{separator}{query}"


def request_password_reset(email):
    """Email a reset link if an active account has this address.

    Returns nothing, whatever happens: callers must answer identically.
    """
    email = (email or "").strip()

    if not email or len(email) > 254:
        return

    for user in User.objects.filter(email__iexact=email, is_active=True):
        minutes = settings.PASSWORD_RESET_TIMEOUT // 60

        _send(
            user,
            "Reset your Dream Colors password",
            f"Hello {_greeting(user)},\n\n"
            "We received a request to reset your password. Use this link to "
            f"choose a new one (it works once and expires in {minutes} minutes):\n\n"
            f"{_reset_link(user)}\n\n"
            "If you did not ask for this, you can ignore this email: your "
            "password has not been changed.\n",
        )


def _user_from_uid(uid):
    try:
        pk = int(force_str(urlsafe_base64_decode(uid)))
    except (TypeError, ValueError, OverflowError, UnicodeDecodeError):
        return None

    return User.objects.filter(pk=pk, is_active=True).first()


def reset_password(uid, token, new_password):
    """Set a new password from an emailed link."""
    user = _user_from_uid(uid)

    if user is None or not default_token_generator.check_token(user, token):
        raise InvalidResetLink(INVALID_LINK)

    _validate_new_password(new_password, user)

    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=user.pk)

        # Checked again under the lock: the first request changes the
        # password hash, which makes the link unusable for any other.
        if not locked.is_active or not default_token_generator.check_token(locked, token):
            raise InvalidResetLink(INVALID_LINK)

        locked.set_password(new_password)
        locked.save(update_fields=["password", "updated_at"])

        Token.objects.filter(user=locked).delete()

        _audit(locked, UserAuditLog.Action.PASSWORD_RESET_BY_USER)

    _notify_changed(locked)

    return locked


def _notify_changed(user):
    _send(
        user,
        "Your Dream Colors password was changed",
        f"Hello {_greeting(user)},\n\n"
        "The password for your account was just changed and you have been "
        "signed out on your other devices.\n\n"
        "If this was not you, reset your password straight away and contact us.\n",
    )