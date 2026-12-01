from django.test import TestCase
from rest_framework.test import APIClient

from orders.tests.helpers import make_user
from users.models import User

REGISTER = "/user/register/"
STRONG = "Velvet-Orchid-7291"


class RegistrationHardeningTests(TestCase):

    def register(self, **extra):
        payload = {"username": "newuser", "email": "new@example.com",
                   "password": STRONG, **extra}
        return APIClient().post(REGISTER, payload, format="json")

    def test_weak_passwords_are_rejected(self):
        for weak in ("12345678", "password", "password12345", "qwertyuiop", "11111111"):
            response = self.register(password=weak)
            self.assertEqual(response.status_code, 400, weak)
            self.assertIn("password", response.json())
        self.assertFalse(User.objects.exists())

    def test_password_similar_to_username_or_email_is_rejected(self):
        self.assertEqual(self.register(username="johnsmith42", password="johnsmith42").status_code, 400)
        self.assertEqual(self.register(email="rahimuddin@example.com", password="rahimuddin").status_code, 400)

    def test_strong_password_accepted(self):
        self.assertEqual(self.register().status_code, 201)

    def test_email_is_normalised_to_lowercase(self):
        self.register(email="Mixed.Case@Example.COM")
        self.assertEqual(User.objects.get().email, "mixed.case@example.com")

    def test_duplicate_username_or_email_ignoring_case_is_rejected(self):
        self.register()
        self.assertEqual(self.register(username="NEWUSER", email="other@example.com").status_code, 400)
        self.assertEqual(self.register(username="second", email="NEW@example.com").status_code, 400)
        self.assertEqual(User.objects.count(), 1)

    def test_phone_is_validated_normalised_and_unique(self):
        ok = self.register(phone_number="+8801712345678")
        self.assertEqual(ok.status_code, 201)
        self.assertEqual(ok.json()["phone_number"], "01712345678")
        for bad in ("12345", "abc", "0171234567", "02712345678"):
            self.assertEqual(
                self.register(username=f"u{bad}", email=f"{bad}@example.com", phone_number=bad).status_code,
                400, bad)
        duplicate = self.register(username="second", email="second@example.com", phone_number="01712345678")
        self.assertEqual(duplicate.status_code, 400)

    def test_phone_is_optional(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(User.objects.get().phone_number)

    def test_two_users_without_phone_do_not_collide(self):
        self.register()
        self.assertEqual(self.register(username="second", email="second@example.com").status_code, 201)

    def test_legacy_mixed_case_email_still_blocks_duplicates(self):
        # Accounts created before emails were lowercased may be stored mixed-case.
        make_user(username="legacy", email="Legacy.User@Example.com")
        response = self.register(username="another", email="legacy.user@example.com")
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.json())