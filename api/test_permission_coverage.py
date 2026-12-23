"""Fails when a route is added without explicit permissions.

DRF's default permission is AllowAny, so a view that forgets
`permission_classes` is silently public. This test lists every public
route explicitly; anything else must require authentication.
"""
from django.test import SimpleTestCase
from django.urls import URLResolver, get_resolver
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.views import APIView

from products.permissions import IsAdminOrReadOnly
from users.permissions import IsAdminReadSuperuserWrite, IsAdminRole, IsSuperUser

PUBLIC_ROUTES = {
    "user/register/",
    "user/login/",
    "api/products/",
    "api/products/<int:pk>/",
    "health/",
    "health/ready/",
    # Password recovery for signed-out users (rate limited; no enumeration).
    "user/password/forgot/",
    "user/password/reset/",
    # Payment gateway callbacks: public by necessity; each one re-verifies
    # the payment with the gateway before changing anything.
    "api/payments/sslcommerz/success/",
    "api/payments/sslcommerz/fail/",
    "api/payments/sslcommerz/cancel/",
    "api/payments/sslcommerz/ipn/",
}

# Public to read (GET), admin-only to write.
PUBLIC_READ_ADMIN_WRITE_ROUTES = {
    "api/category/",
    "api/category/<int:pk>/",
    "api/brand/",
    "api/brand/<int:pk>/",
}


def api_views(patterns, prefix=""):
    for entry in patterns:
        if isinstance(entry, URLResolver):
            yield from api_views(entry.url_patterns, prefix + str(entry.pattern))
        else:
            view_class = getattr(entry.callback, "cls", None)
            if view_class is not None and issubclass(view_class, APIView):
                yield prefix + str(entry.pattern), view_class


class PermissionCoverageTests(SimpleTestCase):

    def setUp(self):
        self.views = dict(api_views(get_resolver().url_patterns))

    def test_routes_were_discovered(self):
        self.assertGreater(len(self.views), 30)

    def test_only_listed_routes_are_fully_public(self):
        public = {
            route for route, view in self.views.items()
            if not view.permission_classes or AllowAny in view.permission_classes
        }
        self.assertEqual(
            public, PUBLIC_ROUTES,
            "Unexpected public routes. Add explicit permission_classes.",
        )

    def test_read_public_routes_are_exactly_the_listed_ones(self):
        read_public = {
            route for route, view in self.views.items()
            if IsAdminOrReadOnly in view.permission_classes
            and hasattr(view, "get")
        }
        self.assertEqual(read_public, PUBLIC_READ_ADMIN_WRITE_ROUTES)

    def test_every_other_route_requires_login(self):
        exempt = PUBLIC_ROUTES | PUBLIC_READ_ADMIN_WRITE_ROUTES
        for route, view in self.views.items():
            if route in exempt:
                continue
            classes = set(view.permission_classes)
            self.assertTrue(
                classes & {IsAuthenticated, IsAdminRole, IsSuperUser,
                        IsAdminReadSuperuserWrite, IsAdminOrReadOnly},
                f"{route} ({view.__name__}) has no authentication requirement",
            )

    def test_user_write_routes_are_superuser_only(self):
        """Creating/changing accounts and resetting passwords: superusers only."""
        superuser_write = {
            "user/admin/users/": IsAdminReadSuperuserWrite,
            "user/admin/users/<int:pk>/": IsAdminReadSuperuserWrite,
            "user/admin/users/<int:pk>/set-password/": IsSuperUser,
        }
        for route, permission in superuser_write.items():
            self.assertIn(permission, self.views[route].permission_classes, route)

    def test_admin_management_routes_require_admin_role(self):
        for route, view in self.views.items():
            if "/admin/" in f"/{route}":
                self.assertTrue(
                    set(view.permission_classes)
                    & {IsAdminRole, IsSuperUser, IsAdminReadSuperuserWrite},
                    f"{route} ({view.__name__}) must require an admin permission",
                )
    def test_unlabelled_views_are_private_by_default(self):
        """A view that forgets permission_classes must not be public."""
        from rest_framework.settings import api_settings

        self.assertEqual(api_settings.DEFAULT_PERMISSION_CLASSES, [IsAuthenticated])