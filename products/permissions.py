from rest_framework.permissions import BasePermission, SAFE_METHODS

from users.permissions import IsAdminRole  # noqa: F401  (re-exported)


class IsAdminOrReadOnly(BasePermission):

    def has_permission(self, request, view):

        if request.method in SAFE_METHODS:
            return True

        return IsAdminRole().has_permission(request, view)
