from django.test import TestCase
from rest_framework.test import APIClient

from orders.tests.helpers import auth_client
from users.models import User

REGISTER = "/user/register/"
LOGIN = "/user/login/"


class RegistrationSecurityTests(TestCase):

    def register(self, **extra):
        payload = {
            "username": "newuser",
            "email": "new@example.com",
            "password": "Velvet-Orchid-7291",
            **extra,
        }
        return APIClient().post(REGISTER, payload, format="json")

    def test_registration_creates_customer(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(User.objects.get(username="newuser").role, User.Role.CUSTOMER)
        self.assertNotIn("password", response.json())

    def test_role_in_payload_is_ignored(self):
        for role in ("ADMIN", "SELLER"):
            response = self.register(
                username=f"u_{role}", email=f"{role}@example.com", role=role
            )
            self.assertEqual(response.status_code, 201)
            user = User.objects.get(username=f"u_{role}")
            self.assertEqual(user.role, User.Role.CUSTOMER)
            self.assertEqual(response.json()["role"], "CUSTOMER")

    def test_privileged_flags_in_payload_are_ignored(self):
        self.register(is_superuser=True, is_staff=True)
        user = User.objects.get(username="newuser")
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.is_staff)

    def test_self_registered_user_cannot_reach_admin_api(self):
        self.register(role="ADMIN")
        client = auth_client(User.objects.get(username="newuser"))
        self.assertEqual(client.get("/api/orders/admin/").status_code, 403)

    def test_password_is_hashed(self):
        self.register()
        user = User.objects.get(username="newuser")
        self.assertNotEqual(user.password, "Velvet-Orchid-7291")
        self.assertTrue(user.check_password("Velvet-Orchid-7291"))

    def test_short_password_and_duplicate_email_rejected(self):
        self.assertEqual(self.register(password="short").status_code, 400)
        self.register()
        self.assertEqual(self.register(username="other").status_code, 400)
