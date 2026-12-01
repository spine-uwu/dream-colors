"""Staff/account management. All rules live here; views stay thin."""
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from rest_framework.authtoken.models import Token

from .models import User, UserAuditLog

try:  # psycopg 3
    from psycopg.errors import UniqueViolation
except ImportError:  # pragma: no cover
    UniqueViolation = None

PROFILE_FIELDS = ("first_name", "last_name", "email", "phone_number")
UPDATABLE_FIELDS = PROFILE_FIELDS + ("role", "is_active")

DUPLICATE_MESSAGE = (
    "A user with this username, email or phone number already exists."
)


def _is_unique_violation(exc):
    return UniqueViolation is not None and isinstance(
        exc.__cause__, UniqueViolation
    )


def _audit(actor, target, action, changes=None):
    UserAuditLog.objects.create(
        actor=actor,
        target=target,
        target_username=target.username,
        action=action,
        changes=changes or {},
    )


def _validate_new_password(password, user, field):
    try:
        validate_password(password, user)
    except ValidationError as exc:
        raise ValidationError({field: list(exc.messages)})


def _lock_editable_target(user_id):
    """Lock the account row; superuser accounts are never editable here."""
    target = User.objects.select_for_update().get(pk=user_id)

    if target.is_superuser:
        raise ValidationError(
            "Superuser accounts cannot be modified through this API."
        )

    return target


def create_user_by_admin(
    actor,
    *,
    username,
    email,
    password,
    role,
    first_name="",
    last_name="",
    phone_number=None,
):
    if role not in User.Role.values:
        raise ValidationError({"role": "Invalid role."})

    # Accounts created here can never be superusers or Django Admin staff.
    user = User(
        username=username,
        email=email,
        first_name=first_name,
        last_name=last_name,
        phone_number=phone_number,
        role=role,
        is_active=True,
        is_staff=False,
        is_superuser=False,
    )

    _validate_new_password(password, user, "password")
    user.set_password(password)

    try:
        with transaction.atomic():
            user.save()
            _audit(actor, user, UserAuditLog.Action.CREATED,
                   {"role": [None, role]})
    except IntegrityError as exc:
        if not _is_unique_violation(exc):
            raise

        raise ValidationError(DUPLICATE_MESSAGE)

    return user


def update_user_by_admin(actor, user_id, **changes):
    changes = {k: v for k, v in changes.items() if k in UPDATABLE_FIELDS}

    if "role" in changes and changes["role"] not in User.Role.values:
        raise ValidationError({"role": "Invalid role."})

    try:
        with transaction.atomic():
            target = _lock_editable_target(user_id)

            changed = {
                field: value
                for field, value in changes.items()
                if getattr(target, field) != value
            }

            if not changed:
                return target

            before = {field: getattr(target, field) for field in changed}

            for field, value in changed.items():
                setattr(target, field, value)

            target.save(update_fields=[*changed, "updated_at"])

            Action = UserAuditLog.Action

            if "role" in changed:
                _audit(actor, target, Action.ROLE_CHANGED,
                       {"role": [before["role"], changed["role"]]})

            if "is_active" in changed:
                _audit(
                    actor, target,
                    Action.ACTIVATED if changed["is_active"] else Action.DEACTIVATED,
                )

            profile = {
                field: [before[field], changed[field]]
                for field in changed
                if field in PROFILE_FIELDS
            }

            if profile:
                _audit(actor, target, Action.PROFILE_UPDATED, profile)

            # A new role or a deactivation takes effect immediately: the
            # person must log in again.
            if "role" in changed or changed.get("is_active") is False:
                Token.objects.filter(user=target).delete()

            return target
    except IntegrityError as exc:
        if not _is_unique_violation(exc):
            raise

        raise ValidationError(DUPLICATE_MESSAGE)


def reset_password_by_admin(actor, user_id, new_password):
    with transaction.atomic():
        target = _lock_editable_target(user_id)

        _validate_new_password(new_password, target, "new_password")

        target.set_password(new_password)
        target.save(update_fields=["password", "updated_at"])

        Token.objects.filter(user=target).delete()

        _audit(actor, target, UserAuditLog.Action.PASSWORD_RESET)

    return target
