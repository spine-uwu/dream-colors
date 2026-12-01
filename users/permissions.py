from rest_framework.permissions import SAFE_METHODS, BasePermission

from .models import User


class IsAdminRole(BasePermission):
    """Superusers and users with the ADMIN role.

    Single source of truth for management endpoints. A granular role
    system (inventory manager, order manager, ...) will replace this.
    """

    message = "You do not have permission to perform this action."

    def has_permission(self, request, view):
        user = request.user

        return bool(
            user
            and user.is_authenticated
            and user.is_active
            and (user.is_superuser or user.role == User.Role.ADMIN)
        )


class IsSuperUser(BasePermission):
    message = "Only a superuser can perform this action."

    def has_permission(self, request, view):
        user = request.user

        return bool(
            user
            and user.is_authenticated
            and user.is_active
            and user.is_superuser
        )


class IsAdminReadSuperuserWrite(BasePermission):
    """Admins may view; only superusers may create or change."""

    message = "Only a superuser can change user accounts."

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return IsAdminRole().has_permission(request, view)

        return IsSuperUser().has_permission(request, view)