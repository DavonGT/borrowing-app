from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts import services
from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF, ROLE_STUDENT
from apps.accounts.models import (
    Account,
    AuthAccessToken,
    AuthenticationThrottle,
    AuthRefreshToken,
    AuthSession,
    StaffPermission,
)
from apps.audit.models import AuditEvent
from config.api_errors import ApiError


class AuthApiTests(APITestCase):
    password = "valid-password-123"

    def setUp(self):
        self.student = Account.objects.create_user(
            username="student", full_name="Student One", email="student@example.edu",
            role=ROLE_STUDENT, password=self.password)
        self.staff = Account.objects.create_user(
            username="staff", full_name="Staff One", role=ROLE_STAFF,
            password=self.password)
        self.admin = Account.objects.create_user(
            username="admin", full_name="Admin One", role=ROLE_ADMIN,
            password=self.password)

    def login(self, username="student", password=None):
        return self.client.post(
            "/api/v1/auth/login/",
            {"username": username, "password": password or self.password},
            format="json",
        )

    def bearer(self, token):
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def test_login_success_response_headers_hash_and_me(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["token_type"], "Bearer")
        self.assertEqual(body["expires_at"], response["X-Token-Expires-At"])
        self.assertTrue(body["expires_at"].endswith("Z"))
        self.assertTrue(body["refresh_expires_at"].endswith("Z"))
        self.assertEqual(body["user"], {
            "id": self.student.id,
            "username": "student",
            "full_name": "Student One",
            "email": "student@example.edu",
            "role": ROLE_STUDENT,
            "borrower_type": "STUDENT",
            "is_active": True,
            "permissions": [],
        })
        self.assertNotIn("password", body)
        self.assertNotIn("password", body["user"])

        access_hash = services.hash_token(body["access_token"])
        refresh_hash = services.hash_token(body["refresh_token"])
        self.assertTrue(AuthAccessToken.objects.filter(token_hash=access_hash).exists())
        self.assertTrue(AuthRefreshToken.objects.filter(token_hash=refresh_hash).exists())
        self.assertFalse(AuthAccessToken.objects.filter(token_hash=body["access_token"]).exists())
        self.student.refresh_from_db()
        self.assertIsNotNone(self.student.last_login_at)

        me = self.client.get("/api/v1/me/", **self.bearer(body["access_token"]))
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json(), body["user"])
        self.assertEqual(me["X-Token-Expires-At"], response["X-Token-Expires-At"])
        self.assertIn("Authorization", me["Vary"])

    def test_staff_me_lists_only_active_effective_permissions(self):
        StaffPermission.objects.create(
            account=self.staff, permission_code="APPROVE_REQUEST", granted_by=self.admin)
        revoked = StaffPermission.objects.create(
            account=self.staff, permission_code="VIEW_REPORTS", granted_by=self.admin)
        revoked.revoked_by = self.admin
        revoked.revoked_at = timezone.now()
        revoked.revoke_reason = "test"
        revoked.save()
        response = self.login("staff")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["permissions"], ["APPROVE_REQUEST"])

    def test_login_validation_and_strict_fields(self):
        response = self.client.post("/api/v1/auth/login/", {"username": ""}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")
        fields = {item["field"] for item in response.json()["error"]["details"]}
        self.assertEqual(fields, {"username", "password"})

        response = self.client.post(
            "/api/v1/auth/login/",
            {"username": "student", "password": self.password, "role": "ADMIN"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")

    def test_wrong_password_generic_and_unknown_user_audited_safely(self):
        for username, expects_actor in [("student", True), ("missing-user", False)]:
            response = self.login(username, "wrong-password")
            self.assertEqual(response.status_code, 401)
            self.assertEqual(
                response.json()["error"]["message"], "Invalid username or password.")
            event = AuditEvent.objects.filter(action="AUTHENTICATION_FAILED").latest("id")
            self.assertEqual(event.result, "FAILURE")
            self.assertEqual(event.reason, "INVALID_CREDENTIALS")
            if expects_actor:
                self.assertEqual(event.actor_id, self.student.id)
            else:
                self.assertIsNone(event.actor_id)
                self.assertEqual(event.actor_role_snapshot, "UNKNOWN")
            self.assertNotIn("wrong-password", str(event.before_values) + str(event.after_values))

    def test_admin_mobile_login_refused_no_tokens(self):
        response = self.login("admin")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "ADMIN_MOBILE_NOT_PERMITTED")
        self.assertEqual(AuthSession.objects.filter(account=self.admin).count(), 0)
        event = AuditEvent.objects.filter(action="AUTHENTICATION_FAILED").latest("id")
        self.assertEqual(event.result, "DENIED")
        self.assertEqual(event.reason, "ADMIN_MOBILE_NOT_PERMITTED")

    def test_inactive_account_checks_password_before_inactive_response(self):
        self.student.is_active = False
        self.student.deactivated_at = timezone.now()
        self.student.save()
        wrong = self.login("student", "wrong-password")
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.json()["error"]["code"], "INVALID_CREDENTIALS")
        correct = self.login("student")
        self.assertEqual(correct.status_code, 403)
        self.assertEqual(correct.json()["error"]["code"], "ACCOUNT_INACTIVE")
        self.assertEqual(AuthSession.objects.filter(account=self.student).count(), 0)

    def test_lockout_threshold_retry_after_and_reset_on_success(self):
        for attempt in range(1, 5):
            response = self.login("student", "wrong-password")
            self.assertEqual(response.status_code, 401, attempt)
        fifth = self.login("student", "wrong-password")
        self.assertEqual(fifth.status_code, 429)
        self.assertEqual(fifth.json()["error"]["code"], "RATE_LIMITED")
        self.assertTrue(int(fifth["Retry-After"]) > 0)

        locked_correct = self.login("student")
        self.assertEqual(locked_correct.status_code, 429)
        self.assertEqual(AuthSession.objects.filter(account=self.student).count(), 0)

        AuthenticationThrottle.objects.update(
            locked_until=timezone.now() - timedelta(seconds=1),
            window_started_at=timezone.now() - timedelta(minutes=20),
        )
        unlocked = self.login("student")
        self.assertEqual(unlocked.status_code, 200)
        self.assertEqual(AuthenticationThrottle.objects.count(), 0)

    def test_expired_lock_and_window_allows_retry_and_counts_again(self):
        for _ in range(5):
            self.login("student", "wrong-password")
        AuthenticationThrottle.objects.update(
            locked_until=timezone.now() - timedelta(seconds=1),
            window_started_at=timezone.now() - timedelta(minutes=16),
        )
        first = self.login("student", "wrong-password")
        self.assertEqual(first.status_code, 401)
        row = AuthenticationThrottle.objects.get(scope="ACCOUNT")
        self.assertEqual(row.failure_count, 1)
        self.assertIsNone(row.locked_until)

    def test_refresh_rotates_tokens_and_reuse_revokes_session(self):
        login = self.login().json()
        old_access = login["access_token"]
        old_refresh = login["refresh_token"]

        refreshed = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": old_refresh}, format="json")
        self.assertEqual(refreshed.status_code, 200)
        body = refreshed.json()
        self.assertNotIn("user", body)
        self.assertEqual(
            set(body), {"access_token", "token_type", "expires_at", "refresh_token",
                        "refresh_expires_at"})
        self.assertEqual(body["expires_at"], refreshed["X-Token-Expires-At"])
        self.assertNotEqual(body["access_token"], old_access)
        self.assertNotEqual(body["refresh_token"], old_refresh)

        old_me = self.client.get("/api/v1/me/", **self.bearer(old_access))
        self.assertEqual(old_me.status_code, 401)
        self.assertEqual(old_me.json()["error"]["code"], "INVALID_TOKEN")

        replay = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": old_refresh}, format="json")
        self.assertEqual(replay.status_code, 401)
        self.assertEqual(replay.json()["error"]["code"], "INVALID_REFRESH_TOKEN")
        session = AuthSession.objects.get(account=self.student)
        self.assertEqual(session.revoke_reason, "REUSE_DETECTED")
        self.assertIsNotNone(session.revoked_at)
        reuse_event = AuditEvent.objects.filter(reason="REFRESH_TOKEN_REUSE").get()
        self.assertEqual(reuse_event.target_type, "AUTH_SESSION")
        self.assertEqual(reuse_event.target_id, session.id)

        new_me = self.client.get("/api/v1/me/", **self.bearer(body["access_token"]))
        self.assertEqual(new_me.status_code, 401)
        new_refresh = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": body["refresh_token"]}, format="json")
        self.assertEqual(new_refresh.status_code, 401)

    def test_refresh_unknown_expired_and_validation(self):
        unknown = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": "unknown"}, format="json")
        self.assertEqual(unknown.status_code, 401)
        self.assertEqual(unknown.json()["error"]["code"], "INVALID_REFRESH_TOKEN")
        event = AuditEvent.objects.filter(action="AUTHENTICATION_FAILED").latest("id")
        self.assertIsNone(event.actor_id)
        self.assertEqual(event.actor_role_snapshot, "UNKNOWN")

        invalid = self.client.post("/api/v1/auth/refresh/", {}, format="json")
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json()["error"]["code"], "VALIDATION_ERROR")

        login = self.login().json()
        AuthRefreshToken.objects.filter(
            token_hash=services.hash_token(login["refresh_token"])).update(
                issued_at=timezone.now() - timedelta(days=8),
                expires_at=timezone.now() - timedelta(seconds=1))
        expired = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": login["refresh_token"]}, format="json")
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(expired.json()["error"]["code"], "REFRESH_TOKEN_EXPIRED")
        session = AuthSession.objects.get(account=self.student)
        self.assertEqual(session.revoke_reason, "EXPIRED")
        self.assertIsNotNone(AuthRefreshToken.objects.get(
            session=session, rotated_at__isnull=True, revoked_at__isnull=False).revoked_at)

    def test_refresh_failures_are_rate_limited_per_source(self):
        for attempt in range(1, 5):
            response = self.client.post(
                "/api/v1/auth/refresh/", {"refresh_token": "bad-token"}, format="json")
            self.assertEqual(response.status_code, 401, attempt)
        fifth = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": "bad-token"}, format="json")
        self.assertEqual(fifth.status_code, 429)
        self.assertEqual(fifth.json()["error"]["code"], "RATE_LIMITED")
        self.assertIn("Retry-After", fifth)
        self.assertEqual(
            AuditEvent.objects.filter(
                action="AUTHENTICATION_FAILED", reason="INVALID_REFRESH_TOKEN").count(), 5)

        login = self.login().json()
        blocked = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": login["refresh_token"]}, format="json")
        self.assertEqual(blocked.status_code, 429)

        AuthenticationThrottle.objects.filter(scope="REFRESH_SOURCE").update(
            locked_until=timezone.now() - timedelta(seconds=1),
            window_started_at=timezone.now() - timedelta(minutes=20),
        )
        allowed = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": login["refresh_token"]}, format="json")
        self.assertEqual(allowed.status_code, 200)

    def test_token_errors_and_logout_only_current_session(self):
        first = self.login().json()
        second = self.login().json()

        missing = self.client.get("/api/v1/me/")
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(missing.json()["error"]["code"], "AUTHENTICATION_REQUIRED")
        for header in ["Bearer", "Token abc", "Bearer a b"]:
            malformed = self.client.get("/api/v1/me/", HTTP_AUTHORIZATION=header)
            self.assertEqual(malformed.status_code, 401)
            self.assertEqual(malformed.json()["error"]["code"], "AUTHENTICATION_REQUIRED")
        unknown = self.client.get("/api/v1/me/", **self.bearer("does-not-exist"))
        self.assertEqual(unknown.status_code, 401)
        self.assertEqual(unknown.json()["error"]["code"], "INVALID_TOKEN")

        AuthAccessToken.objects.filter(
            token_hash=services.hash_token(second["access_token"])).update(
                issued_at=timezone.now() - timedelta(hours=1),
                expires_at=timezone.now() - timedelta(seconds=1))
        expired = self.client.get("/api/v1/me/", **self.bearer(second["access_token"]))
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(expired.json()["error"]["code"], "TOKEN_EXPIRED")

        logout = self.client.post(
            "/api/v1/auth/logout/", **self.bearer(first["access_token"]))
        self.assertEqual(logout.status_code, 204)
        self.assertEqual(logout.content, b"")
        after_logout = self.client.get("/api/v1/me/", **self.bearer(first["access_token"]))
        self.assertEqual(after_logout.status_code, 401)
        self.assertEqual(after_logout.json()["error"]["code"], "INVALID_TOKEN")

        still_valid = self.client.get("/api/v1/me/", **self.bearer(second["access_token"]))
        # second access token expired above, so verify via its refresh token's new access
        self.assertEqual(still_valid.status_code, 401)
        refreshed = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": second["refresh_token"]}, format="json")
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(
            self.client.get(
                "/api/v1/me/", **self.bearer(refreshed.json()["access_token"])).status_code, 200)

    def test_access_token_for_deactivated_or_promoted_account_is_revoked(self):
        token = self.login().json()
        self.student.is_active = False
        self.student.deactivated_at = timezone.now()
        self.student.save()
        response = self.client.get("/api/v1/me/", **self.bearer(token["access_token"]))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "ACCOUNT_INACTIVE")
        session = AuthSession.objects.get(account=self.student)
        self.assertEqual(session.revoke_reason, "DEACTIVATED")
        again = self.client.get("/api/v1/me/", **self.bearer(token["access_token"]))
        self.assertEqual(again.status_code, 401)
        self.assertEqual(again.json()["error"]["code"], "INVALID_TOKEN")

        staff_token = self.login("staff").json()
        self.staff.role = ROLE_ADMIN
        self.staff.borrower_type = "DEPARTMENT_STAFF"
        self.staff.save()
        promoted = self.client.get("/api/v1/me/", **self.bearer(staff_token["access_token"]))
        self.assertEqual(promoted.status_code, 403)
        self.assertEqual(promoted.json()["error"]["code"], "ADMIN_MOBILE_NOT_PERMITTED")

    def test_refresh_rejects_inactive_account_and_revokes_session(self):
        login = self.login().json()
        self.student.is_active = False
        self.student.deactivated_at = timezone.now()
        self.student.save()
        response = self.client.post(
            "/api/v1/auth/refresh/", {"refresh_token": login["refresh_token"]}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "ACCOUNT_INACTIVE")
        session = AuthSession.objects.get(account=self.student)
        self.assertEqual(session.revoke_reason, "DEACTIVATED")

    def test_deactivation_service_permissions_audit_and_idempotence(self):
        login = self.login().json()
        with self.assertRaises(ApiError) as ctx:
            services.deactivate_account(self.student, actor=self.staff, reason="nope")
        self.assertEqual(ctx.exception.api_code, "ADMIN_REQUIRED")
        self.assertEqual(ctx.exception.status_code, 403)

        services.deactivate_account(self.student, actor=self.admin, reason="left department")
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertIsNotNone(self.student.deactivated_at)
        self.assertEqual(AuthSession.objects.get(account=self.student).revoke_reason, "DEACTIVATED")
        self.assertEqual(
            self.client.get("/api/v1/me/", **self.bearer(login["access_token"])).status_code, 401)
        event = AuditEvent.objects.get(action="ACCOUNT_DEACTIVATED")
        self.assertEqual(event.actor_id, self.admin.id)
        self.assertEqual(event.target_id, self.student.id)
        self.assertEqual(event.reason, "left department")
        self.assertEqual(event.before_values, {"is_active": True, "deactivated_at": None})
        self.assertFalse(event.after_values["is_active"])

        services.deactivate_account(self.student, actor=self.admin)
        self.assertEqual(AuditEvent.objects.filter(action="ACCOUNT_DEACTIVATED").count(), 1)
        self.assertTrue(Account.objects.filter(pk=self.student.pk).exists())
