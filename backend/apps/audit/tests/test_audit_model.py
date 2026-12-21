from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.accounts.constants import ROLE_ADMIN, ROLE_STUDENT
from apps.accounts.models import Account
from apps.audit.models import AuditEvent
from apps.audit.services import create_event


class AuditModelTests(TestCase):
    def setUp(self):
        self.student = Account.objects.create_user(
            username="student", full_name="Student", role=ROLE_STUDENT,
            password="valid-password-123")
        self.admin = Account.objects.create_user(
            username="admin", full_name="Admin", role=ROLE_ADMIN,
            password="valid-password-123")

    def test_service_creates_human_system_and_unknown_events(self):
        event = create_event(
            action="ACCOUNT_DEACTIVATED",
            target_type="ACCOUNT",
            target_id=self.student.id,
            actor=self.admin,
            before_values={"is_active": True},
            after_values={"is_active": False},
            reason="test",
            request_correlation_id="req-1",
        )
        self.assertEqual(event.actor_role_snapshot, ROLE_ADMIN)
        self.assertEqual(event.result, "SUCCESS")
        self.assertFalse(event._state.adding)

        system = create_event(
            action="REQUEST_PENDING_EXPIRED",
            target_type="BORROWING_REQUEST",
            target_id=5,
            result="SUCCESS",
            actor=None,
            actor_role_snapshot="SYSTEM",
        )
        self.assertEqual(system.actor_role_snapshot, "SYSTEM")

        unknown = create_event(
            action="AUTHENTICATION_FAILED",
            target_type="ACCOUNT",
            result="FAILURE",
            actor=None,
            actor_role_snapshot="UNKNOWN",
            reason="INVALID_CREDENTIALS",
        )
        self.assertIsNone(unknown.actor)

    def test_append_only_refuses_update_delete_and_resave(self):
        event = create_event(
            action="ACCOUNT_CREATED",
            target_type="ACCOUNT",
            target_id=self.student.id,
            actor=self.admin,
        )
        with self.assertRaises(ValidationError):
            event.save()
        with self.assertRaises(PermissionError):
            event.delete()
        with self.assertRaises(PermissionError):
            AuditEvent.objects.filter(pk=event.pk).update(reason="changed")
        with self.assertRaises(PermissionError):
            AuditEvent.objects.filter(pk=event.pk).delete()

    def test_service_rejects_sensitive_keys_and_unknown_actions(self):
        with self.assertRaises(ValueError):
            create_event(
                action="ACCOUNT_CREATED", target_type="ACCOUNT", actor=self.admin,
                after_values={"password_hash": "leak"})
        with self.assertRaises(ValueError):
            create_event(
                action="ACCOUNT_CREATED", target_type="ACCOUNT", actor=self.admin,
                before_values={"nested": [{"refresh_token": "leak"}]})
        with self.assertRaises(ValueError):
            create_event(action="NOT_AN_ACTION", target_type="ACCOUNT", actor=self.admin)
        with self.assertRaises(ValueError):
            create_event(
                action="ACCOUNT_CREATED", target_type="ACCOUNT", actor=self.admin,
                result="MAYBE")

    def test_database_constraints_reject_inconsistent_actor_and_action(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AuditEvent.objects.create(
                    action="ACCOUNT_CREATED", target_type="ACCOUNT",
                    actor=None, actor_role_snapshot="SYSTEM", result="SUCCESS")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AuditEvent.objects.create(
                    action="AUTHENTICATION_FAILED", target_type="ACCOUNT",
                    actor=None, actor_role_snapshot="SYSTEM", result="FAILURE")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AuditEvent.objects.create(
                    action="NOT_AN_ACTION", target_type="ACCOUNT",
                    actor=self.admin, actor_role_snapshot=ROLE_ADMIN, result="SUCCESS")
