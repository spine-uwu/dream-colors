from django.test import TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from orders.tests.helpers import auth_client, make_admin, make_user
from users.models import User, UserAuditLog

LIST = "/user/admin/users/"
STRONG = "Velvet-Orchid-7291"
STRONG_2 = "Copper-Lantern-5530"


class UserManagementBase(TestCase):

    def setUp(self):
        self.superuser = User.objects.create_superuser("root", "root@example.com", "Root-Pass-48201")
        self.root = auth_client(self.superuser)
        self.admin_user = make_admin()
        self.admin = auth_client(self.admin_user)
        self.customer_user = make_user()
        self.customer = auth_client(self.customer_user)
        self.seller = auth_client(make_user(role=User.Role.SELLER))
        self.anon = APIClient()

    def payload(self, **extra):
        return {"username": "newstaff", "email": "staff@example.com",
                "password": STRONG, "role": "ADMIN", **extra}

    def create(self, client=None, **extra):
        return (client or self.root).post(LIST, self.payload(**extra), format="json")

    def detail(self, user):
        return f"{LIST}{user.pk}/"


class PermissionTests(UserManagementBase):

    def test_matrix(self):
        target = make_user()
        reads = [("get", LIST), ("get", self.detail(target)), ("get", f"{self.detail(target)}audit/")]
        writes = [
            ("post", LIST, self.payload()),
            ("patch", self.detail(target), {"first_name": "X"}),
            ("post", f"{self.detail(target)}set-password/", {"new_password": STRONG}),
        ]
        for client, read_status, write_status in (
            (self.anon, 401, 401), (self.customer, 403, 403), (self.seller, 403, 403),
            (self.admin, 200, 403),
        ):
            for method, url in reads:
                self.assertEqual(getattr(client, method)(url).status_code, read_status, (method, url, read_status))
            for method, url, body in writes:
                self.assertEqual(getattr(client, method)(url, body, format="json").status_code, write_status, (method, url))
        target.refresh_from_db()
        self.assertEqual(target.first_name, "")
        self.assertFalse(User.objects.filter(username="newstaff").exists())

    def test_superuser_can_do_everything(self):
        target = make_user()
        self.assertEqual(self.root.get(LIST).status_code, 200)
        self.assertEqual(self.create().status_code, 201)
        self.assertEqual(self.root.patch(self.detail(target), {"first_name": "X"}, format="json").status_code, 200)
        self.assertEqual(self.root.post(f"{self.detail(target)}set-password/", {"new_password": STRONG}, format="json").status_code, 200)

    def test_put_and_delete_are_not_offered(self):
        target = make_user()
        for method in ("put", "delete"):
            self.assertEqual(getattr(self.root, method)(self.detail(target), {}, format="json").status_code, 405)
        self.assertTrue(User.objects.filter(pk=target.pk).exists())

    def test_admin_role_cannot_escalate_via_any_endpoint(self):
        # An ADMIN-role user is not a superuser: all writes stay blocked even on their own account.
        response = self.admin.patch(self.detail(self.admin_user), {"role": "ADMIN", "is_active": True}, format="json")
        self.assertEqual(response.status_code, 403)


class CreateStaffTests(UserManagementBase):

    def test_create_admin_account(self):
        response = self.create(first_name="Rahim", phone_number="01712345678")
        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual((data["username"], data["role"], data["phone_number"]), ("newstaff", "ADMIN", "01712345678"))
        self.assertNotIn("password", data)
        user = User.objects.get(username="newstaff")
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.is_staff)   # no Django Admin access
        self.assertNotEqual(user.password, STRONG)
        self.assertTrue(user.check_password(STRONG))

    def test_new_admin_can_log_in_and_use_admin_api_but_not_manage_users(self):
        self.create()
        login = APIClient().post("/user/login/", {"username": "newstaff", "password": STRONG}, format="json")
        self.assertEqual(login.status_code, 200)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {login.json()['token']}")
        self.assertEqual(client.get("/api/orders/admin/").status_code, 200)
        self.assertEqual(client.post(LIST, self.payload(username="x", email="x@example.com"), format="json").status_code, 403)

    def test_privilege_flags_in_payload_are_ignored(self):
        self.create(is_superuser=True, is_staff=True)
        user = User.objects.get(username="newstaff")
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.is_staff)

    def test_roles(self):
        for role in ("CUSTOMER", "SELLER", "ADMIN"):
            response = self.create(username=f"u_{role}", email=f"{role}@example.com", role=role)
            self.assertEqual(response.status_code, 201, role)
            self.assertEqual(response.json()["role"], role)

    def test_validation(self):
        cases = [
            {"role": "SUPERUSER"}, {"role": ""}, {"password": "12345678"}, {"password": "password"},
            {"password": "short"}, {"username": ""}, {"username": "bad name!"}, {"email": "not-an-email"},
            {"phone_number": "12345"}, {"phone_number": "0171234567"},
        ]
        for extra in cases:
            self.assertEqual(self.create(**extra).status_code, 400, extra)
        self.assertFalse(User.objects.filter(username="newstaff").exists())

    def test_missing_required_fields(self):
        for field in ("username", "email", "password", "role"):
            data = self.payload()
            del data[field]
            self.assertEqual(self.root.post(LIST, data, format="json").status_code, 400, field)

    def test_password_similar_to_username_is_rejected(self):
        self.assertEqual(self.create(username="rahimuddin", email="r@example.com", password="rahimuddin").status_code, 400)

    def test_duplicates_ignoring_case_are_rejected(self):
        self.create(phone_number="01712345678")
        for extra in ({"username": "NEWSTAFF", "email": "a@example.com"},
                      {"username": "other", "email": "STAFF@example.com"},
                      {"username": "other", "email": "a@example.com", "phone_number": "+8801712345678"}):
            self.assertEqual(self.create(**extra).status_code, 400, extra)
        self.assertEqual(User.objects.filter(email__iexact="staff@example.com").count(), 1)
        self.assertEqual(User.objects.filter(username__iexact="newstaff").count(), 1)

    def test_email_stored_lowercase(self):
        self.create(email="Staff.Name@Example.COM")
        self.assertEqual(User.objects.get(username="newstaff").email, "staff.name@example.com")

    def test_creation_is_audited_without_password(self):
        self.create()
        entry = UserAuditLog.objects.get()
        self.assertEqual((entry.action, entry.actor, entry.target_username), ("CREATED", self.superuser, "newstaff"))
        self.assertEqual(entry.changes, {"role": [None, "ADMIN"]})
        self.assertNotIn(STRONG, str(entry.changes))


class UpdateUserTests(UserManagementBase):

    def setUp(self):
        super().setUp()
        self.target = make_user(first_name="Old")
        self.target_client = auth_client(self.target)

    def patch(self, body, user=None):
        return self.root.patch(self.detail(user or self.target), body, format="json")

    def test_role_change_takes_effect_immediately_and_forces_relogin(self):
        self.assertEqual(self.target_client.get("/api/orders/admin/").status_code, 403)
        response = self.patch({"role": "ADMIN"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"], "ADMIN")
        # old token is revoked...
        self.assertFalse(Token.objects.filter(user=self.target).exists())
        self.assertEqual(self.target_client.get("/api/orders/admin/").status_code, 401)
        # ...and a fresh login carries the new privileges
        login = APIClient().post("/user/login/", {"username": self.target.username, "password": "password12345"}, format="json")
        fresh = APIClient()
        fresh.credentials(HTTP_AUTHORIZATION=f"Token {login.json()['token']}")
        self.assertEqual(fresh.get("/api/orders/admin/").status_code, 200)

    def test_demotion_revokes_admin_access(self):
        admin_client = self.admin
        self.assertEqual(admin_client.get("/api/orders/admin/").status_code, 200)
        self.patch({"role": "CUSTOMER"}, user=self.admin_user)
        self.assertEqual(admin_client.get("/api/orders/admin/").status_code, 401)

    def test_deactivate_blocks_login_and_revokes_token_then_reactivate(self):
        self.assertEqual(self.patch({"is_active": False}).status_code, 200)
        self.assertEqual(self.target_client.get("/user/addresses/").status_code, 401)
        login = APIClient().post("/user/login/", {"username": self.target.username, "password": "password12345"}, format="json")
        self.assertEqual(login.status_code, 401)
        self.patch({"is_active": True})
        login = APIClient().post("/user/login/", {"username": self.target.username, "password": "password12345"}, format="json")
        self.assertEqual(login.status_code, 200)

    def test_profile_update_keeps_session(self):
        self.patch({"first_name": "New", "last_name": "Name"})
        self.target.refresh_from_db()
        self.assertEqual((self.target.first_name, self.target.last_name), ("New", "Name"))
        self.assertTrue(Token.objects.filter(user=self.target).exists())

    def test_email_phone_updates_are_normalised(self):
        self.patch({"email": "New.Mail@Example.com", "phone_number": "8801812345678"})
        self.target.refresh_from_db()
        self.assertEqual((self.target.email, self.target.phone_number), ("new.mail@example.com", "01812345678"))

    def test_phone_can_be_cleared_with_null(self):
        self.patch({"phone_number": "01812345678"})
        self.assertEqual(self.patch({"phone_number": None}).status_code, 200)
        self.target.refresh_from_db()
        self.assertIsNone(self.target.phone_number)

    def test_duplicate_email_or_phone_rejected(self):
        other = make_user(phone_number="01912345678")
        self.assertEqual(self.patch({"email": other.email.upper()}).status_code, 400)
        self.assertEqual(self.patch({"phone_number": "01912345678"}).status_code, 400)
        self.assertEqual(self.patch({"email": self.target.email.upper()}).status_code, 200)  # own value

    def test_invalid_values_rejected(self):
        for body in ({"role": "GOD"}, {"is_active": "maybe"}, {"email": "bad"}, {"phone_number": "12"}):
            self.assertEqual(self.patch(body).status_code, 400, body)

    def test_privilege_fields_cannot_be_set(self):
        self.patch({"is_superuser": True, "is_staff": True, "username": "hijack", "password": "x"})
        self.target.refresh_from_db()
        self.assertFalse(self.target.is_superuser)
        self.assertFalse(self.target.is_staff)
        self.assertNotEqual(self.target.username, "hijack")

    def test_superuser_accounts_cannot_be_modified(self):
        other_root = User.objects.create_superuser("root2", "root2@example.com", "Root-Pass-48201")
        for body in ({"role": "CUSTOMER"}, {"is_active": False}, {"first_name": "x"}):
            self.assertEqual(self.patch(body, user=other_root).status_code, 400, body)
        self.assertEqual(self.patch({"is_active": False}, user=self.superuser).status_code, 400)  # no self-lockout
        other_root.refresh_from_db(); self.superuser.refresh_from_db()
        self.assertTrue(other_root.is_active and self.superuser.is_active)

    def test_unknown_user_is_404(self):
        self.assertEqual(self.root.patch(f"{LIST}999999/", {"first_name": "x"}, format="json").status_code, 404)
        self.assertEqual(self.root.get(f"{LIST}999999/").status_code, 404)

    def test_no_op_update_writes_no_audit_entries(self):
        self.patch({"first_name": "Old", "role": "CUSTOMER", "is_active": True})
        self.assertFalse(UserAuditLog.objects.exists())

    def test_audit_entries(self):
        self.patch({"role": "ADMIN", "first_name": "New", "is_active": False})
        entries = {e.action: e for e in UserAuditLog.objects.filter(target=self.target)}
        self.assertEqual(set(entries), {"ROLE_CHANGED", "DEACTIVATED", "PROFILE_UPDATED"})
        self.assertEqual(entries["ROLE_CHANGED"].changes, {"role": ["CUSTOMER", "ADMIN"]})
        self.assertEqual(entries["PROFILE_UPDATED"].changes, {"first_name": ["Old", "New"]})
        self.assertTrue(all(e.actor == self.superuser for e in entries.values()))
        self.patch({"is_active": True})
        self.assertTrue(UserAuditLog.objects.filter(target=self.target, action="ACTIVATED").exists())

    def test_failed_update_writes_nothing(self):
        other = make_user()
        self.patch({"role": "ADMIN", "email": other.email})
        self.target.refresh_from_db()
        self.assertEqual(self.target.role, "CUSTOMER")
        self.assertFalse(UserAuditLog.objects.exists())


class SetPasswordTests(UserManagementBase):

    def setUp(self):
        super().setUp()
        self.target = make_user()
        self.url = f"{self.detail(self.target)}set-password/"

    def test_reset_password(self):
        old_client = auth_client(self.target)
        response = self.root.post(self.url, {"new_password": STRONG_2}, format="json")
        self.assertEqual(response.status_code, 200)
        self.target.refresh_from_db()
        self.assertTrue(self.target.check_password(STRONG_2))
        self.assertEqual(old_client.get("/user/addresses/").status_code, 401)   # sessions revoked
        login = APIClient().post("/user/login/", {"username": self.target.username, "password": STRONG_2}, format="json")
        self.assertEqual(login.status_code, 200)

    def test_weak_passwords_rejected_and_nothing_changes(self):
        for weak in ("12345678", "password", "short", self.target.username):
            response = self.root.post(self.url, {"new_password": weak}, format="json")
            self.assertEqual(response.status_code, 400, weak)
            self.assertIn("new_password", response.json())
        self.target.refresh_from_db()
        self.assertTrue(self.target.check_password("password12345"))
        self.assertFalse(UserAuditLog.objects.exists())

    def test_missing_password_is_400(self):
        self.assertEqual(self.root.post(self.url, {}, format="json").status_code, 400)

    def test_superuser_target_blocked_and_unknown_is_404(self):
        self.assertEqual(self.root.post(f"{self.detail(self.superuser)}set-password/", {"new_password": STRONG_2}, format="json").status_code, 400)
        self.assertEqual(self.root.post(f"{LIST}999999/set-password/", {"new_password": STRONG_2}, format="json").status_code, 404)

    def test_audit_has_no_password(self):
        self.root.post(self.url, {"new_password": STRONG_2}, format="json")
        entry = UserAuditLog.objects.get()
        self.assertEqual((entry.action, entry.changes), ("PASSWORD_RESET", {}))
        self.assertNotIn(STRONG_2, self.root.get(f"{self.detail(self.target)}audit/").content.decode())


class ListAndAuditTests(UserManagementBase):

    def setUp(self):
        super().setUp()
        self.rahim = make_user(username="rahim", first_name="Rahim", phone_number="01712345678", email="rahim@example.com")
        self.karim = make_user(username="karim", first_name="Karim", email="karim@example.com", is_active=False)

    def usernames(self, **params):
        response = self.admin.get(LIST, params)
        self.assertEqual(response.status_code, 200, params)
        return sorted(r["username"] for r in response.json()["results"])

    def test_list_fields_never_include_secrets(self):
        row = self.admin.get(LIST).json()["results"][0]
        self.assertEqual(set(row), {"id", "username", "email", "phone_number", "first_name", "last_name",
                                    "role", "is_active", "is_superuser", "date_joined", "last_login"})
        self.assertNotIn("password", self.admin.get(LIST).content.decode())

    def test_search(self):
        self.assertEqual(self.usernames(search="rahim"), ["rahim"])
        self.assertEqual(self.usernames(search="01712345678"), ["rahim"])
        self.assertEqual(self.usernames(search="karim@example"), ["karim"])
        self.assertEqual(self.usernames(search="nobody-here"), [])

    def test_filters(self):
        self.assertIn(self.admin_user.username, self.usernames(role="ADMIN"))
        self.assertNotIn("rahim", self.usernames(role="ADMIN"))
        self.assertEqual(self.usernames(is_active="false"), ["karim"])
        self.assertNotIn("karim", self.usernames(is_active="true"))
        staff = self.usernames(staff="true")
        self.assertIn("root", staff); self.assertIn(self.admin_user.username, staff); self.assertNotIn("rahim", staff)
        customers = self.usernames(staff="false")
        self.assertIn("rahim", customers); self.assertNotIn("root", customers)
        self.assertEqual(self.admin.get(LIST, {"role": "GOD"}).status_code, 400)

    def test_ordering_and_pagination(self):
        asc = [r["username"] for r in self.admin.get(LIST, {"ordering": "username", "page_size": 100}).json()["results"]]
        self.assertEqual(asc, sorted(asc))
        page = self.admin.get(LIST, {"page_size": 2}).json()
        self.assertEqual(len(page["results"]), 2)
        self.assertIsNotNone(page["next"])
        capped = self.admin.get(LIST, {"page_size": 100000}).json()
        self.assertLessEqual(len(capped["results"]), 100)
        self.assertEqual(self.admin.get(LIST, {"ordering": "password"}).status_code, 200)

    def test_detail_for_admin(self):
        data = self.admin.get(self.detail(self.rahim)).json()
        self.assertEqual(data["username"], "rahim")
        self.assertNotIn("password", data)

    def test_audit_endpoint_newest_first_and_scoped(self):
        self.root.patch(self.detail(self.rahim), {"first_name": "A"}, format="json")
        self.root.patch(self.detail(self.rahim), {"role": "ADMIN"}, format="json")
        self.root.patch(self.detail(self.karim), {"first_name": "B"}, format="json")
        rows_ = self.admin.get(f"{self.detail(self.rahim)}audit/").json()["results"]
        self.assertEqual([r["action"] for r in rows_], ["ROLE_CHANGED", "PROFILE_UPDATED"])
        self.assertEqual(rows_[0]["actor_username"], "root")
        self.assertEqual(self.admin.get(f"{LIST}999999/audit/").status_code, 404)
        self.assertEqual(self.customer.get(f"{self.detail(self.rahim)}audit/").status_code, 403)