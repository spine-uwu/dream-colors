from django.test import TestCase

from orders.tests.helpers import auth_client, make_address, make_user
from users.models import UserAddress
from users.validators import normalize_bd_mobile
from django.core.exceptions import ValidationError

URL = "/user/addresses/"


class NormalizePhoneTests(TestCase):

    def test_accepted_formats_normalise_to_local(self):
        for raw in ("01712345678", "8801712345678", "+8801712345678",
                    "+880 1712-345678", " 01712 345678 "):
            self.assertEqual(normalize_bd_mobile(raw), "01712345678", raw)

    def test_rejected_values(self):
        for raw in ("", None, "0171234567", "017123456789", "02712345678",
                    "01212345678", "abcdefghijk", "+8801712345678 9", "0171234567a"):
            with self.assertRaises(ValidationError, msg=raw):
                normalize_bd_mobile(raw)


class AddressApiTests(TestCase):

    def setUp(self):
        self.user = make_user()
        self.client = auth_client(self.user)

    def payload(self, **extra):
        return {"address_details": "House 5, Road 3", "city": "Dhaka",
                "phone_number": "01712345678", **extra}

    def test_requires_authentication(self):
        from rest_framework.test import APIClient
        self.assertEqual(APIClient().get(URL).status_code, 401)

    def test_create_requires_phone(self):
        data = self.payload()
        del data["phone_number"]
        response = self.client.post(URL, data, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("phone_number", response.json())

    def test_create_rejects_invalid_phone(self):
        for bad in ("", "12345", "0171234567", "hello"):
            response = self.client.post(URL, self.payload(phone_number=bad), format="json")
            self.assertEqual(response.status_code, 400, bad)
        self.assertEqual(UserAddress.objects.count(), 0)

    def test_create_normalises_and_returns_phone(self):
        response = self.client.post(URL, self.payload(phone_number="+8801712345678"), format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["phone_number"], "01712345678")
        self.assertEqual(UserAddress.objects.get().phone_number, "01712345678")
        self.assertEqual(UserAddress.objects.get().user, self.user)

    def test_list_only_returns_own_addresses(self):
        make_address(self.user)
        make_address(make_user())
        rows = self.client.get(URL).json()
        rows = rows["results"] if isinstance(rows, dict) else rows
        self.assertEqual(len(rows), 1)

    def test_other_users_address_is_404(self):
        other = make_address(make_user())
        url = f"{URL}{other.pk}/"
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.patch(url, {"city": "X"}, format="json").status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.assertTrue(UserAddress.objects.filter(pk=other.pk).exists())

    def test_patch_can_update_phone_and_validates_it(self):
        address = make_address(self.user, phone="")
        url = f"{URL}{address.pk}/"
        self.assertEqual(
            self.client.patch(url, {"phone_number": "bad"}, format="json").status_code, 400)
        response = self.client.patch(url, {"phone_number": "01812345678"}, format="json")
        self.assertEqual(response.status_code, 200)
        address.refresh_from_db()
        self.assertEqual(address.phone_number, "01812345678")

    def test_patch_without_phone_keeps_existing_phone(self):
        address = make_address(self.user)
        self.client.patch(f"{URL}{address.pk}/", {"city": "Sylhet"}, format="json")
        address.refresh_from_db()
        self.assertEqual((address.city, address.phone_number), ("Sylhet", "01712345678"))
