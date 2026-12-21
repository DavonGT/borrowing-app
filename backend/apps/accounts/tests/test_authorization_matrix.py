from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts import services
from apps.accounts.constants import (
    ROLE_ADMIN,
    ROLE_EXTERNAL_BORROWER,
    ROLE_STAFF,
    ROLE_STUDENT,
    STAFF_PERMISSION_CODES,
)
from apps.accounts.models import Account, MfaCredential, StaffPermission
from apps.accounts.web_session import revoke_web_sessions

PASSWORD = "valid-password-123"


def _bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@override_settings(ROOT_URLCONF="config.tests.matrix_urls")
class BackendAuthorizationMatrixTests(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_superuser(
            username="admin", full_name="Admin One", password=PASSWORD)
        self.staff = Account.objects.create_user(
            username="staff", full_name="Staff One", role=ROLE_STAFF, password=PASSWORD)
        self.student = Account.objects.create_user(
            username="student", full_name="Student One", role=ROLE_STUDENT, password=PASSWORD)
        self.external = Account.objects.create_user(
            username="external", full_name="External One", role=ROLE_EXTERNAL_BORROWER,
            password=PASSWORD)

    def _login(self, username, password=PASSWORD, extra=None):
        data = {"username": username, "password": password}
        data.update(extra or {})
        response = APIClient().post("/api/v1/auth/login/", data, format="json")
        return response

    def _token(self, username):
        response = self._login(username)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["access_token"]

    def test_login_role_table_and_role_tampering(self):
        for username, expected_role in [
            ("student", ROLE_STUDENT),
            ("external", ROLE_EXTERNAL_BORROWER),
            ("staff", ROLE_STAFF),
        ]:
            response = self._login(username)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["user"]["role"], expected_role)
            self.assertNotIn("password", response.json()["user"])
        admin = self._login("admin")
        self.assertEqual(admin.status_code, 403)
        self.assertEqual(admin.json()["error"]["code"], "ADMIN_MOBILE_NOT_PERMITTED")
        # Client-supplied role claims cannot elevate or change identity.
        tampered = self._login("student", extra={"role": "ADMIN", "permissions": ["MANAGE_USERS"]})
        self.assertEqual(tampered.status_code, 400)
        self.assertEqual(tampered.json()["error"]["code"], "VALIDATION_ERROR")
        tampered_param = APIClient().post(
            "/api/v1/auth/login/?role=ADMIN",
            {"username": "student", "password": PASSWORD}, format="json")
        self.assertEqual(tampered_param.status_code, 200)
        self.assertEqual(tampered_param.json()["user"]["role"], ROLE_STUDENT)

    def test_me_authentication_table(self):
        anon = APIClient().get("/api/v1/me/")
        self.assertEqual(anon.status_code, 401)
        self.assertEqual(anon.json()["error"]["code"], "AUTHENTICATION_REQUIRED")

        for account in (self.student, self.external, self.staff):
            token = self._token(account.username)
            response = APIClient().get(
                f"/api/v1/me/?role=ADMIN&account_id={self.admin.id}", **_bearer(token))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["id"], account.id)
            self.assertEqual(response.json()["role"], account.role)

        # A forged/misissued administrator bearer token is refused on every mobile call.
        result = services._create_session_tokens(self.admin, timezone.now())
        admin_token = result[2]
        forbidden = APIClient().get("/api/v1/me/", **_bearer(admin_token))
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(forbidden.json()["error"]["code"], "ADMIN_MOBILE_NOT_PERMITTED")

        # Deactivated account tokens are refused immediately.
        token = self._token("student")
        self.student.is_active = False
        self.student.deactivated_at = timezone.now()
        self.student.save(update_fields=["is_active", "deactivated_at"])
        inactive = APIClient().get("/api/v1/me/", **_bearer(token))
        self.assertEqual(inactive.status_code, 403)
        self.assertEqual(inactive.json()["error"]["code"], "ACCOUNT_INACTIVE")

    def test_logout_requires_authentication_and_revokes_only_current_session(self):
        c = APIClient()
        login = c.post("/api/v1/auth/login/",
                       {"username": "student", "password": PASSWORD}, format="json").json()
        other = self._login("student").json()
        self.assertEqual(APIClient().post("/api/v1/auth/logout/").status_code, 401)
        self.assertEqual(
            c.post("/api/v1/auth/logout/", **_bearer(login["access_token"])).status_code, 204)
        self.assertEqual(
            c.get("/api/v1/me/", **_bearer(login["access_token"])).status_code, 401)
        self.assertEqual(APIClient().get(
            "/api/v1/me/", **_bearer(other["access_token"])).status_code, 200)

    def test_refresh_unknown_or_revoked_denied(self):
        response = APIClient().post("/api/v1/auth/refresh/", {"refresh_token": "bogus"},
                                    format="json")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "INVALID_REFRESH_TOKEN")

    def test_each_staff_permission_code_api_matrix(self):
        for code in STAFF_PERMISSION_CODES:
            url = f"/api/v1/auth/matrix/{code.lower()}/"
            granted = StaffPermission.objects.create(
                account=self.staff, permission_code=code, granted_by=self.admin)
            # Allowed: active STAFF holding the grant and ADMIN (implicit).
            staff_client = APIClient()
            staff_token = self._token("staff")
            self.assertEqual(
                staff_client.get(f"{url}?role=ADMIN", **_bearer(staff_token)).status_code, 200,
                code)
            # Borrowers are refused even with spoofed permission fields/query params.
            for username in ("student", "external"):
                denied = APIClient().get(
                    f"{url}?permission_code={code}&role=STAFF",
                    **_bearer(self._token(username)))
                self.assertEqual(denied.status_code, 403, (code, username))
                self.assertEqual(denied.json()["error"]["code"], "PERMISSION_DENIED")
            # Revocation takes effect on the next call.
            granted.revoked_by = self.admin
            granted.revoked_at = timezone.now()
            granted.revoke_reason = "matrix test"
            granted.save()
            denied = APIClient().get(url, **_bearer(staff_token))
            self.assertEqual(denied.status_code, 403, code)
            self.assertEqual(denied.json()["error"]["code"], "PERMISSION_DENIED")

    def test_deactivated_staff_denied_on_every_capability(self):
        token = self._token("staff")
        for code in STAFF_PERMISSION_CODES:
            StaffPermission.objects.create(
                account=self.staff, permission_code=code, granted_by=self.admin)
        self.staff.is_active = False
        self.staff.deactivated_at = timezone.now()
        self.staff.save(update_fields=["is_active", "deactivated_at"])
        for code in STAFF_PERMISSION_CODES:
            response = APIClient().get(
                f"/api/v1/auth/matrix/{code.lower()}/", **_bearer(token))
            self.assertIn(response.status_code, (401, 403))
            if response.status_code == 403:
                self.assertEqual(response.json()["error"]["code"], "ACCOUNT_INACTIVE")

    def test_object_level_ownership_scoping(self):
        token = self._token("student")
        ok = APIClient().get(f"/api/v1/auth/owned/?owner={self.student.id}", **_bearer(token))
        self.assertEqual(ok.status_code, 200)
        other = APIClient().get(f"/api/v1/auth/owned/?owner={self.admin.id}", **_bearer(token))
        self.assertEqual(other.status_code, 403)
        self.assertEqual(other.json()["error"]["code"], "OBJECT_ACCESS_DENIED")

    def test_web_surface_role_and_mfa_gate_matrix(self):
        # Anonymous users are redirected to login for every protected admin URL.
        for url in ["/administration/", "/administration/users/", "/administration/users/new/",
                    "/administration/external-borrowers/new/"]:
            response = APIClient().get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn("/administration/login/", response["Location"])

        # Student/inactive accounts are refused at web login.
        refused = APIClient().post(
            "/administration/login/", {"username": "student", "password": PASSWORD})
        self.assertEqual(refused.status_code, 403)
        self.student.is_active = False
        self.student.deactivated_at = timezone.now()
        self.student.save(update_fields=["is_active", "deactivated_at"])
        refused_inactive = APIClient().post(
            "/administration/login/", {"username": "student", "password": PASSWORD})
        self.assertEqual(refused_inactive.status_code, 403)

        # Staff can sign in without MFA but cannot access administrator-only URLs.
        staff_client = APIClient()
        staff_client.post("/administration/login/", {"username": "staff", "password": PASSWORD})
        self.assertEqual(staff_client.get("/administration/").status_code, 200)
        self.assertEqual(staff_client.get("/administration/external-borrowers/new/").status_code, 200)
        self.assertEqual(staff_client.get("/administration/users/").status_code, 403)
        self.assertEqual(staff_client.get("/administration/users/new/").status_code, 403)
        self.assertEqual(staff_client.get(f"/administration/users/{self.student.id}/").status_code, 403)

        # Administrator without MFA cannot reach any admin page.
        admin_client = APIClient()
        admin_client.post("/administration/login/", {"username": "admin", "password": PASSWORD})
        self.assertEqual(admin_client.get("/administration/").status_code, 302)
        self.assertEqual(admin_client.get("/administration/users/").status_code, 302)
        self.assertEqual(admin_client.get("/administration/users/new/").status_code, 302)
