from datetime import timedelta

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.accounts.constants import ROLE_ADMIN, ROLE_EXTERNAL_BORROWER, ROLE_STAFF, ROLE_STUDENT
from apps.accounts.models import Account


class AccountModelTests(TestCase):
    def test_roles_and_borrower_types_and_hashed_password(self):
        account = Account.objects.create_user(
            username="jdelacruz", full_name="Juan Dela Cruz", role=ROLE_STUDENT,
            email="juan@example.edu", password="valid-password-123",
        )
        self.assertEqual(account.borrower_type, "STUDENT")
        self.assertNotEqual(account.password, "valid-password-123")
        self.assertIn("$", account.password)
        self.assertTrue(account.check_password("valid-password-123"))
        self.assertEqual(account.email, "juan@example.edu")
        self.assertIsNotNone(account.created_at)
        self.assertIsNotNone(account.updated_at)

        for role, username, expected in [
            (ROLE_EXTERNAL_BORROWER, "external1", "EXTERNAL"),
            (ROLE_STAFF, "staff1", "DEPARTMENT_STAFF"),
            (ROLE_ADMIN, "admin1", "DEPARTMENT_STAFF"),
        ]:
            created = Account.objects.create_user(
                username=username, full_name="Test Person", role=role, password="valid-password-123")
            self.assertEqual(created.borrower_type, expected)
            self.assertEqual(created.effective_permissions(), [] if role != ROLE_ADMIN else created.effective_permissions())
            if role == ROLE_ADMIN:
                self.assertIn("MANAGE_USERS", created.effective_permissions())
            else:
                self.assertEqual(created.effective_permissions(), [])

    def test_username_is_case_insensitively_unique(self):
        Account.objects.create_user(
            username="Juan", full_name="Juan", role=ROLE_STUDENT, password="valid-password-123")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Account.objects.create_user(
                    username="juan", full_name="Other", role=ROLE_STUDENT, password="valid-password-123")

    def test_role_borrower_type_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            Account.objects.create_user(
                username="bad1", full_name="Bad", role=ROLE_STUDENT,
                borrower_type="EXTERNAL", password="valid-password-123")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Account.objects.create(
                    username="bad2", full_name="Bad", role=ROLE_STUDENT,
                    borrower_type="EXTERNAL", password="x")

    def test_deactivation_and_login_timestamp_checks(self):
        account = Account.objects.create_user(
            username="deact", full_name="Deact", role=ROLE_STUDENT, password="valid-password-123")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                account.is_active = False
                account.save()
        account.is_active = False
        account.deactivated_at = timezone.now()
        account.save()
        self.assertIsNotNone(account.deactivated_at)

    def test_last_login_cannot_precede_creation(self):
        account = Account.objects.create_user(
            username="late", full_name="Late", role=ROLE_STUDENT, password="valid-password-123")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                account.last_login_at = account.created_at - timedelta(seconds=1)
                account.save()
        account.last_login_at = account.created_at + timedelta(seconds=1)
        account.save()
        self.assertIsNotNone(account.last_login_at)
