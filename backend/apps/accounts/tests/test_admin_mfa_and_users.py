from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts import admin_security, services, totp
from apps.accounts.constants import (
    ROLE_ADMIN,
    ROLE_EXTERNAL_BORROWER,
    ROLE_STAFF,
    ROLE_STUDENT,
)
from apps.accounts.crypto import decrypt_secret, encrypt_secret
from apps.accounts.models import (
    Account,
    AuthSession,
    AuthenticationThrottle,
    MfaCredential,
    MfaRecoveryCode,
    PasswordResetToken,
    StaffPermission,
)
from apps.audit.models import AuditEvent
from config.api_errors import ApiError

PASSWORD = "valid-password-123"


def _code(secret, offset=0):
    step = totp.current_step() + offset
    return totp.code_for_step(totp.decode_secret(secret), step), step


class AdminWebTestMixin:
    def make_admin(self, username="admin", password=PASSWORD):
        return Account.objects.create_superuser(
            username=username, full_name=f"{username.title()} Admin", password=password)

    def enroll_admin(self, username="admin", password=PASSWORD):
        admin = self.make_admin(username, password)
        client = self.client_class()
        response = client.post("/administration/login/", {"username": username, "password": password})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/administration/mfa/enroll/", response["Location"])
        response = client.get("/administration/mfa/enroll/")
        self.assertEqual(response.status_code, 200)
        secret = response.context["secret"]
        code, step = _code(secret)
        response = client.post("/administration/mfa/enroll/", {"code": code})
        self.assertEqual(response.status_code, 302, getattr(response, "context", None))
        self.assertIn("/administration/mfa/enroll/complete/", response["Location"])
        complete = client.get("/administration/mfa/enroll/complete/")
        codes = complete.context["recovery_codes"]
        return admin, client, secret, codes, step

    def web_login_admin(self, client, username, password, code):
        response = client.post("/administration/login/", {"username": username, "password": password})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/administration/mfa/challenge/", response["Location"])
        response = client.post("/administration/mfa/challenge/", {"code": code})
        return response

    def login_staff(self, client, username="staff", password=PASSWORD):
        response = client.post("/administration/login/", {"username": username, "password": password})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/administration/")
        return response


class MfaEnrollmentAndChallengeTests(AdminWebTestMixin, TestCase):
    def test_first_admin_login_forces_enrollment_and_codes_are_hashed_once(self):
        admin = self.make_admin()
        client = self.client_class()
        response = client.post("/administration/login/", {"username": "admin", "password": PASSWORD})
        self.assertIn("/administration/mfa/enroll/", response["Location"])
        # No admin surface is accessible before enrollment completes.
        self.assertEqual(client.get("/administration/").status_code, 302)
        self.assertEqual(client.get("/administration/users/").status_code, 302)

        response = client.get("/administration/mfa/enroll/")
        self.assertEqual(response.status_code, 200)
        secret = response.context["secret"]
        self.assertContains(response, secret)
        credential = MfaCredential.objects.get(account=admin)
        self.assertIsNone(credential.confirmed_at)
        self.assertNotIn(secret.encode(), credential.secret_encrypted)
        self.assertEqual(decrypt_secret(credential.secret_encrypted).decode(), secret)

        bad = client.post("/administration/mfa/enroll/", {"code": "000000"})
        self.assertEqual(bad.status_code, 400)
        credential.refresh_from_db()
        self.assertIsNone(credential.confirmed_at)

        code, step = _code(secret)
        response = client.post("/administration/mfa/enroll/", {"code": code})
        self.assertEqual(response.status_code, 302)
        credential.refresh_from_db()
        self.assertEqual(credential.confirmed_at is not None, True)
        self.assertEqual(credential.last_used_step, step)

        complete = client.get("/administration/mfa/enroll/complete/")
        codes = complete.context["recovery_codes"]
        self.assertEqual(len(codes), 10)
        self.assertEqual(MfaRecoveryCode.objects.filter(account=admin).count(), 10)
        self.assertFalse(MfaRecoveryCode.objects.filter(code_hash__in=codes).exists())
        # Second view of completion page does not redisplay codes.
        again = client.get("/administration/mfa/enroll/complete/")
        self.assertEqual(again.status_code, 302)
        self.assertTrue(AuditEvent.objects.filter(action="MFA_ENROLLED", target_id=admin.id).exists())
        event = AuditEvent.objects.filter(action="MFA_ENROLLED").first()
        serialized = str(event.before_values) + str(event.after_values) + str(event.reason)
        self.assertNotIn(secret, serialized)
        self.assertNotIn(codes[0], serialized)
        # Enrolled admin can access dashboard after completion without re-entering TOTP.
        self.assertEqual(client.get("/administration/").status_code, 200)

    def test_later_login_requires_valid_totp_and_rejects_replay(self):
        admin, setup_client, secret, codes, enroll_step = self.enroll_admin()
        client = self.client_class()
        response = client.post("/administration/login/", {"username": "admin", "password": PASSWORD})
        self.assertIn("/administration/mfa/challenge/", response["Location"])
        self.assertEqual(client.get("/administration/").status_code, 302)

        # Reusing the enrollment step code is refused.
        response = client.post("/administration/mfa/challenge/", {"code": _code(secret, 0)[0]})
        self.assertNotEqual(response.status_code, 302)

        code_later, step_later = _code(secret, 1)
        response = self.web_login_admin(client, "admin", PASSWORD, code_later)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/administration/")
        self.assertEqual(client.get("/administration/").status_code, 200)

        # Replay of the same accepted code in a fresh session is refused.
        client2 = self.client_class()
        client2.post("/administration/login/", {"username": "admin", "password": PASSWORD})
        replay = client2.post("/administration/mfa/challenge/", {"code": code_later})
        self.assertEqual(replay.status_code, 401)
        self.assertIn("error", replay.context)
        self.assertEqual(client2.get("/administration/").status_code, 302)
        admin.refresh_from_db()
        self.assertIsNotNone(admin.last_login_at)

    def test_recovery_code_is_single_use_and_allows_login(self):
        admin, _, secret, codes, _ = self.enroll_admin()
        client = self.client_class()
        client.post("/administration/login/", {"username": "admin", "password": PASSWORD})
        response = client.post("/administration/mfa/challenge/", {"code": codes[0]})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.get("/administration/").status_code, 200)
        self.assertTrue(MfaRecoveryCode.objects.filter(
            account=admin, used_at__isnull=False).exists())

        client2 = self.client_class()
        client2.post("/administration/login/", {"username": "admin", "password": PASSWORD})
        reuse = client2.post("/administration/mfa/challenge/", {"code": codes[0]})
        self.assertEqual(reuse.status_code, 401)
        self.assertEqual(client2.get("/administration/").status_code, 302)

    def test_failed_totp_counts_toward_lockout(self):
        admin, _, _, _, _ = self.enroll_admin("admin")
        client = self.client_class()
        client.post("/administration/login/", {"username": "admin", "password": PASSWORD})
        for _ in range(5):
            response = client.post("/administration/mfa/challenge/", {"code": "111111"})
        self.assertEqual(response.status_code, 429)
        # Even a valid-shape code is refused while temporary lock is active.
        locked = client.post("/administration/mfa/challenge/", {"code": "123456"})
        self.assertEqual(locked.status_code, 429)

    def test_another_admin_can_reset_mfa_but_self_reset_refused(self):
        target, _, _, _, _ = self.enroll_admin("admin")
        other = self.make_admin("admin2")
        admin_security.start_mfa_enrollment(other)
        # Direct service: self reset refused.
        with self.assertRaises(ApiError) as ctx:
            admin_security.reset_mfa_enrollment(target, target, "lost phone")
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(ApiError):
            admin_security.reset_mfa_enrollment(other, target, "")
        admin_security.reset_mfa_enrollment(other, target, "identity verified in person")
        self.assertFalse(MfaCredential.objects.filter(account=target).exists())
        self.assertTrue(AuditEvent.objects.filter(action="MFA_ENROLLMENT_RESET",
                                                  actor=other, target_id=target.id).exists())
        client = self.client_class()
        response = client.post("/administration/login/", {"username": "admin", "password": PASSWORD})
        self.assertIn("/administration/mfa/enroll/", response["Location"])

    def test_regenerate_recovery_codes_invalidates_old_and_audits(self):
        admin, _, _, codes, _ = self.enroll_admin()
        fresh = admin_security.regenerate_recovery_codes(admin, admin, "routine")
        self.assertEqual(len(fresh), 10)
        self.assertEqual(MfaRecoveryCode.objects.filter(account=admin).count(), 10)
        self.assertTrue(AuditEvent.objects.filter(
            action="MFA_RECOVERY_CODES_REGENERATED", actor=admin).exists())
        # Old code no longer works.
        client = self.client_class()
        client.post("/administration/login/", {"username": "admin", "password": PASSWORD})
        self.assertEqual(client.post("/administration/mfa/challenge/",
                                     {"code": codes[0]}).status_code, 401)

    def test_mfa_secret_encryption_roundtrip_and_key_length(self):
        encrypted = encrypt_secret(b"SECRET-MATERIAL")
        self.assertNotIn(b"SECRET-MATERIAL", encrypted)
        self.assertEqual(decrypt_secret(encrypted), b"SECRET-MATERIAL")
        tampered = encrypted[:-1] + bytes([encrypted[-1] ^ 1])
        with self.assertRaises(ValueError):
            decrypt_secret(tampered)
        with override_settings(MFA_ENCRYPTION_KEY="short"):
            with self.assertRaises(ValueError):
                encrypt_secret(b"x")


class PasswordRecoveryTests(AdminWebTestMixin, TestCase):
    def test_reset_flow_token_hashed_single_use_revokes_sessions_and_audits(self):
        admin = self.make_admin()
        staff = Account.objects.create_user(
            username="staff", full_name="Staff One", role=ROLE_STAFF, password=PASSWORD)
        reset = admin_security.initiate_password_reset(admin, staff)
        raw = reset["token"]
        token_row = PasswordResetToken.objects.get(account=staff)
        self.assertNotEqual(token_row.token_hash, raw)
        self.assertEqual(token_row.token_hash, services.hash_token(raw))
        self.assertTrue(AuditEvent.objects.filter(
            action="PASSWORD_RESET_INITIATED", actor=admin, target_id=staff.id).exists())

        # Create an active mobile session to verify revocation.
        api_client = APIClient()
        login = api_client.post("/api/v1/auth/login/",
                                {"username": "staff", "password": PASSWORD}, format="json")
        self.assertEqual(login.status_code, 200)
        access = login.json()["access_token"]

        weak = self.client.post("/administration/reset-password/", {
            "token": raw, "new_password": "short", "confirm_password": "short"})
        self.assertEqual(weak.status_code, 400)
        token_row.refresh_from_db()
        self.assertIsNone(token_row.used_at)
        self.assertTrue(AuditEvent.objects.filter(
            action="AUTHENTICATION_FAILED", reason="PASSWORD_POLICY_REJECTED").exists())

        new_password = "A-very-strong-new-password-2026!"
        response = self.client.post("/administration/reset-password/", {
            "token": raw, "new_password": new_password, "confirm_password": new_password})
        self.assertEqual(response.status_code, 200)
        token_row.refresh_from_db()
        self.assertIsNotNone(token_row.used_at)
        staff.refresh_from_db()
        self.assertTrue(staff.check_password(new_password))
        self.assertFalse(staff.check_password(PASSWORD))
        self.assertTrue(AuditEvent.objects.filter(
            action="PASSWORD_RESET_COMPLETED", actor=staff).exists())
        # Old access token/session revoked.
        me = api_client.get("/api/v1/me/", HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertEqual(me.status_code, 401)
        self.assertFalse(AuthSession.objects.filter(
            account=staff, revoked_at__isnull=True).exists())

        reuse = self.client.post("/administration/reset-password/", {
            "token": raw, "new_password": new_password, "confirm_password": new_password})
        self.assertEqual(reuse.status_code, 400)
        self.assertTrue(AuditEvent.objects.filter(
            action="AUTHENTICATION_FAILED", reason="RESET_TOKEN_REUSED").exists())
        # New password logs in.
        refreshed = api_client.post("/api/v1/auth/login/", {
            "username": "staff", "password": new_password}, format="json")
        self.assertEqual(refreshed.status_code, 200)

    def test_expired_and_unknown_reset_tokens_audited(self):
        admin = self.make_admin()
        target = Account.objects.create_user(
            username="target", full_name="Target User", role=ROLE_STUDENT, password=PASSWORD)
        reset = admin_security.initiate_password_reset(admin, target)
        PasswordResetToken.objects.filter(account=target).update(
            created_at=timezone.now() - timedelta(hours=1),
            expires_at=timezone.now() - timedelta(seconds=1))
        with self.assertRaises(ApiError) as ctx:
            admin_security.complete_password_reset(
                reset["token"], "A-very-strong-new-password-2026!")
        self.assertEqual(ctx.exception.api_code, "INVALID_RESET_TOKEN")
        self.assertTrue(AuditEvent.objects.filter(
            action="AUTHENTICATION_FAILED", reason="RESET_TOKEN_EXPIRED",
            target_id=target.id).exists())
        with self.assertRaises(ApiError):
            admin_security.complete_password_reset(
                "not-a-real-token", "A-very-strong-new-password-2026!")
        self.assertTrue(AuditEvent.objects.filter(
            action="AUTHENTICATION_FAILED", reason="INVALID_RESET_TOKEN",
            actor__isnull=True, actor_role_snapshot="UNKNOWN").exists())

    def test_admin_user_management_pages_and_actions(self):
        admin, client, secret, codes, step = self.enroll_admin()
        # Create staff through web form and render reset token once.
        new = client.post("/administration/users/new/", {
            "username": "newstaff", "full_name": "New Staff", "email": "n@example.edu",
            "role": ROLE_STAFF, "reason": ""})
        self.assertEqual(new.status_code, 302)
        target = Account.objects.get(username="newstaff")
        self.assertFalse(target.has_usable_password())
        detail_url = f"/administration/users/{target.id}/"
        detail = client.get(detail_url)
        self.assertEqual(detail.status_code, 200)

        grant = client.post(detail_url, {"action": "grant_permission",
                                         "permission_code": "PROCESS_RETURN"})
        self.assertEqual(grant.status_code, 302)
        perm = StaffPermission.objects.get(account=target, revoked_at__isnull=True)
        self.assertEqual(perm.permission_code, "PROCESS_RETURN")
        self.assertTrue(AuditEvent.objects.filter(
            action="PERMISSION_GRANTED", actor=admin, target_id=target.id).exists())

        revoke = client.post(detail_url, {"action": "revoke_permission",
                                          "permission_code": "PROCESS_RETURN",
                                          "reason": "no longer needed"})
        self.assertEqual(revoke.status_code, 302)
        perm.refresh_from_db()
        self.assertIsNotNone(perm.revoked_at)
        self.assertTrue(AuditEvent.objects.filter(
            action="PERMISSION_REVOKED", actor=admin, target_id=target.id).exists())

        # Reset token displayed once in rendered response and not stored in audit.
        reset = client.post(detail_url, {"action": "initiate_reset"})
        self.assertEqual(reset.status_code, 200)
        token = reset.context["reset_token_once"]
        self.assertNotIn(token, str(list(AuditEvent.objects.values_list("reason", flat=True))))

        role_change = client.post(detail_url, {"action": "change_role",
                                               "role": ROLE_ADMIN, "reason": "promotion"})
        self.assertEqual(role_change.status_code, 302)
        target.refresh_from_db()
        self.assertEqual(target.role, ROLE_ADMIN)

        deactivate = client.post(detail_url, {"action": "deactivate", "reason": "left"})
        self.assertEqual(deactivate.status_code, 302)
        target.refresh_from_db()
        self.assertFalse(target.is_active)
        self.assertTrue(AuditEvent.objects.filter(
            action="ACCOUNT_DEACTIVATED", target_id=target.id).exists())

    def test_staff_external_borrower_creation_and_authorization(self):
        admin = self.make_admin()
        staff = Account.objects.create_user(
            username="staff", full_name="Staff One", role=ROLE_STAFF, password=PASSWORD)
        student = Account.objects.create_user(
            username="student", full_name="Student One", role=ROLE_STUDENT, password=PASSWORD)

        # Student cannot sign in to the web administration surface.
        c = self.client_class()
        refused = c.post("/administration/login/", {"username": "student", "password": PASSWORD})
        self.assertEqual(refused.status_code, 403)

        c = self.client_class()
        self.login_staff(c)
        self.assertEqual(c.get("/administration/").status_code, 200)
        self.assertEqual(c.get("/administration/users/").status_code, 403)
        self.assertEqual(c.get("/administration/users/new/").status_code, 403)
        created = c.post("/administration/external-borrowers/new/", {
            "username": "ext1", "full_name": "External One", "email": "ext@example.org"})
        self.assertEqual(created.status_code, 200, getattr(created, "context", None))
        ext = Account.objects.get(username="ext1")
        self.assertEqual(ext.role, ROLE_EXTERNAL_BORROWER)
        self.assertEqual(ext.borrower_type, "EXTERNAL")
        self.assertEqual(list(ext.effective_permissions()), [])
        self.assertFalse(StaffPermission.objects.filter(account=ext).exists())
        self.assertFalse(ext.has_usable_password())
        self.assertTrue(AuditEvent.objects.filter(
            action="ACCOUNT_CREATED", actor=staff, target_id=ext.id).exists())
        dup = c.post("/administration/external-borrowers/new/", {
            "username": "EXT1", "full_name": "Duplicate"})
        self.assertEqual(dup.status_code, 400)
        # Staff cannot create privileged roles through the service.
        with self.assertRaises(ApiError) as ctx:
            admin_security.create_account(staff, "xstaff", "X Staff", role=ROLE_STAFF)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(ApiError):
            admin_security.create_account(student, "x2", "X Two")

        # Admin initiates reset; external borrower completes and authenticates as borrower only.
        reset = admin_security.initiate_password_reset(admin, ext)
        admin_security.complete_password_reset(reset["token"], "Borrower-Secret-2026!")
        api = APIClient()
        login = api.post("/api/v1/auth/login/",
                         {"username": "ext1", "password": "Borrower-Secret-2026!"}, format="json")
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json()["user"]["role"], ROLE_EXTERNAL_BORROWER)
        self.assertEqual(login.json()["user"]["permissions"], [])
        self.assertEqual(api.get("/api/v1/me/",
                                 HTTP_AUTHORIZATION=f"Bearer {login.json()['access_token']}").status_code, 200)

    def test_unlock_deactivation_and_role_guards(self):
        admin = self.make_admin()
        target = Account.objects.create_user(
            username="staff", full_name="Staff One", role=ROLE_STAFF, password=PASSWORD)
        # Trigger a lock through failed mobile login (account key).
        api_client = APIClient()
        for _ in range(5):
            api_client.post("/api/v1/auth/login/",
                            {"username": "staff", "password": "wrong-password-123"}, format="json")
        self.assertTrue(AuthenticationThrottle.objects.filter(scope="ACCOUNT").exists())
        self.assertTrue(admin_security.unlock_account(admin, target))
        self.assertFalse(AuthenticationThrottle.objects.filter(scope="ACCOUNT").exists())
        self.assertTrue(AuditEvent.objects.filter(action="ACCOUNT_UNLOCKED").exists())
        ok = APIClient().post("/api/v1/auth/login/",
                              {"username": "staff", "password": PASSWORD},
                              format="json", REMOTE_ADDR="198.51.100.2")
        self.assertEqual(ok.status_code, 200)

        # Session expiry: stale session is flushed.
        client = self.client_class()
        response = APIClient().post("/api/v1/auth/login/",
                                    {"username": "staff", "password": PASSWORD}, format="json")
        session = client.session
        session["web_account_id"] = target.id
        session["web_login_at"] = (timezone.now() - timedelta(hours=9)).isoformat()
        session["web_last_seen"] = timezone.now().isoformat()
        session["web_mfa_verified"] = False
        session.save()
        self.assertEqual(client.get("/administration/").status_code, 302)

        # Last admin cannot be demoted, self role change refused.
        with self.assertRaises(ApiError):
            admin_security.change_account_role(admin, admin, ROLE_STAFF, reason="x")
        with self.assertRaises(ApiError):
            admin_security.create_account(admin, "admin2", "Second Admin", role=ROLE_ADMIN)
        second = admin_security.create_account(
            admin, "admin2", "Second Admin", role=ROLE_ADMIN, reason="backup")
        admin_security.change_account_role(admin, second, ROLE_STAFF, reason="demotion")
        second.refresh_from_db()
        self.assertEqual(second.role, ROLE_STAFF)

    def test_admin_role_change_ends_mfa_and_clears_credentials(self):
        target, _, _, _, _ = self.enroll_admin("admin")
        other = self.make_admin("admin2")
        admin_security.start_mfa_enrollment(other)
        admin_security.change_account_role(other, target, ROLE_STAFF, reason="role change")
        self.assertFalse(MfaCredential.objects.filter(account=target).exists())
        self.assertFalse(MfaRecoveryCode.objects.filter(account=target).exists())
