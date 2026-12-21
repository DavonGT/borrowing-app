from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.accounts.constants import (
    ROLE_ADMIN,
    ROLE_STAFF,
    ROLE_STUDENT,
    STAFF_PERMISSION_CODES,
)
from apps.accounts.models import Account, StaffPermission


class StaffPermissionModelTests(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_user(
            username="admin", full_name="Admin", role=ROLE_ADMIN, password="valid-password-123")
        self.staff = Account.objects.create_user(
            username="staff", full_name="Staff", role=ROLE_STAFF, password="valid-password-123")
        self.student = Account.objects.create_user(
            username="student", full_name="Student", role=ROLE_STUDENT, password="valid-password-123")

    def test_grant_and_effective_permissions(self):
        StaffPermission.objects.create(
            account=self.staff, permission_code="APPROVE_REQUEST", granted_by=self.admin)
        StaffPermission.objects.create(
            account=self.staff, permission_code="VIEW_REPORTS", granted_by=self.admin)
        self.assertEqual(self.staff.effective_permissions(), ["APPROVE_REQUEST", "VIEW_REPORTS"])
        self.assertEqual(
            set(STAFF_PERMISSION_CODES),
            {"APPROVE_REQUEST", "PROCESS_PICKUP", "PROCESS_RETURN",
             "RESOLVE_MAINTENANCE", "VIEW_REPORTS"},
        )

    def test_active_grant_is_unique_per_account_and_code(self):
        StaffPermission.objects.create(
            account=self.staff, permission_code="APPROVE_REQUEST", granted_by=self.admin)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                StaffPermission.objects.create(
                    account=self.staff, permission_code="APPROVE_REQUEST", granted_by=self.admin)

    def test_revoked_grant_allows_new_grant(self):
        old = StaffPermission.objects.create(
            account=self.staff, permission_code="APPROVE_REQUEST", granted_by=self.admin)
        old.revoked_at = timezone.now()
        old.revoked_by = self.admin
        old.revoke_reason = "Reassigned duties"
        old.save()
        new = StaffPermission.objects.create(
            account=self.staff, permission_code="APPROVE_REQUEST", granted_by=self.admin)
        self.assertNotEqual(old.pk, new.pk)
        self.assertEqual(self.staff.effective_permissions(), ["APPROVE_REQUEST"])

    def test_invalid_code_cannot_persist(self):
        permission = StaffPermission(
            account=self.staff, permission_code="MANAGE_USERS", granted_by=self.admin)
        with self.assertRaises(ValidationError):
            permission.full_clean()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                permission.save()

    def test_role_self_grant_and_revocation_validation(self):
        wrong_role = StaffPermission(
            account=self.student, permission_code="VIEW_REPORTS", granted_by=self.admin)
        with self.assertRaises(ValidationError):
            wrong_role.full_clean()

        self_grant = StaffPermission(
            account=self.admin, permission_code="VIEW_REPORTS", granted_by=self.admin)
        with self.assertRaises(ValidationError):
            self_grant.full_clean()

        no_reason = StaffPermission(
            account=self.staff, permission_code="VIEW_REPORTS", granted_by=self.admin,
            revoked_at=timezone.now(), revoked_by=self.admin)
        with self.assertRaises(ValidationError):
            no_reason.full_clean()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                no_reason.save()
