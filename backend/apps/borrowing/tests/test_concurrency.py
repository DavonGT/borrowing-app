"""PostgreSQL row-locking concurrency tests for M3 (skipped on SQLite).

SQLite does not provide real ``SELECT ... FOR UPDATE`` locking or row-level concurrent writes,
so these tests are gated to the PostgreSQL profile and must be run with
``DJANGO_TEST_DB=postgresql`` and valid database credentials.
"""
from __future__ import annotations

import threading
import unittest
from datetime import timedelta

from django.db import close_old_connections, connection
from django.test import TransactionTestCase
from django.utils import timezone

from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF, ROLE_STUDENT
from apps.accounts.models import Account, StaffPermission
from apps.audit.models import AuditEvent
from apps.borrowing import constants as C
from apps.borrowing import services
from apps.borrowing.models import BorrowingLine, BorrowingRequest, Loan
from apps.inventory import services as inventory_services
from apps.inventory.constants import STATE_AVAILABLE, STATE_BORROWED, STATE_RESERVED
from config.api_errors import ApiError

PASSWORD = "valid-password-123"


def run_concurrently(*functions):
    barrier = threading.Barrier(len(functions))
    outcomes = [None] * len(functions)
    lock = threading.Lock()

    def worker(index, function):
        close_old_connections()
        try:
            barrier.wait(timeout=15)
            try:
                value = function()
                outcome = ("ok", value)
            except ApiError as exc:
                outcome = ("error", exc.api_code, exc.status_code)
        except Exception as exc:  # pragma: no cover - surfaced by assertion below
            outcome = ("unexpected", f"{type(exc).__name__}: {exc}")
        finally:
            with lock:
                outcomes[index] = outcome
            close_old_connections()

    threads = [
        threading.Thread(target=worker, args=(index, function), daemon=True)
        for index, function in enumerate(functions)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    for thread in threads:
        if thread.is_alive():
            raise AssertionError("Concurrent worker did not finish within 30 seconds.")
    return outcomes


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "PostgreSQL row-locking tests require DJANGO_TEST_DB=postgresql credentials.",
)
class BorrowingPostgresConcurrencyTests(TransactionTestCase):
    reset_sequences = False

    def setUp(self):
        self.admin = Account.objects.create_user(
            username="pg_admin", full_name="PG Admin", role=ROLE_ADMIN, password=PASSWORD)
        self.student_a = Account.objects.create_user(
            username="pg_student_a", full_name="Student A", role=ROLE_STUDENT,
            password=PASSWORD)
        self.student_b = Account.objects.create_user(
            username="pg_student_b", full_name="Student B", role=ROLE_STUDENT,
            password=PASSWORD)
        self.approver_a = self._staff("pg_approver_a", "APPROVE_REQUEST")
        self.approver_b = self._staff("pg_approver_b", "APPROVE_REQUEST")
        self.pickup_a = self._staff("pg_pickup_a", "PROCESS_PICKUP")
        self.pickup_b = self._staff("pg_pickup_b", "PROCESS_PICKUP")
        self.category = inventory_services.create_category(self.admin, name="PG Cameras")
        self.counter = 0

    def _staff(self, username, permission):
        account = Account.objects.create_user(
            username=username, full_name=username.replace("_", " ").title(),
            role=ROLE_STAFF, password=PASSWORD)
        StaffPermission.objects.create(
            account=account, permission_code=permission, granted_by=self.admin)
        return account

    def _equipment(self, name):
        self.counter += 1
        return inventory_services.register_equipment(
            self.admin, name=f"{name}-{self.counter}", category_id=self.category.id,
            initial_condition_code="GOOD", description=f"{name} description")

    def _assert_one_success_one_error(self, outcomes, expected_error):
        successes = [o for o in outcomes if o[0] == "ok"]
        errors = [o for o in outcomes if o[0] == "error"]
        unexpected = [o for o in outcomes if o[0] == "unexpected"]
        self.assertEqual(unexpected, [])
        self.assertEqual(len(successes), 1, outcomes)
        self.assertEqual(len(errors), 1, outcomes)
        self.assertEqual(errors[0][1], expected_error, outcomes)
        self.assertEqual(errors[0][2], 409)

    def test_concurrent_submission_same_item_yields_one_open_line(self):
        item = self._equipment("Same Item")

        outcomes = run_concurrently(
            lambda: services.submit_request(self.student_a, [item.id]).id,
            lambda: services.submit_request(self.student_b, [item.id]).id,
        )
        self._assert_one_success_one_error(outcomes, "EQUIPMENT_ALREADY_IN_ACTIVE_REQUEST")
        self.assertEqual(BorrowingRequest.objects.count(), 1)
        self.assertEqual(
            BorrowingLine.objects.filter(equipment=item, closed_at__isnull=True).count(), 1)
        item.refresh_from_db()
        self.assertEqual(item.state, STATE_AVAILABLE)

    def test_concurrent_approval_same_request_yields_one_reservation(self):
        item = self._equipment("Approval Item")
        req = services.submit_request(self.student_a, [item.id])

        outcomes = run_concurrently(
            lambda: services.approve_request(self.approver_a, req.id).id,
            lambda: services.approve_request(self.approver_b, req.id).id,
        )
        self._assert_one_success_one_error(outcomes, "REQUEST_NOT_PENDING")
        req.refresh_from_db()
        self.assertEqual(req.status, C.REQUEST_APPROVED)
        self.assertEqual(
            AuditEvent.objects.filter(
                action="REQUEST_APPROVED", target_id=req.id).count(), 1)
        self.assertEqual(BorrowingLine.objects.filter(
            request=req, status=C.LINE_RESERVED).count(), 1)
        item.refresh_from_db()
        self.assertEqual(item.state, STATE_RESERVED)

    def test_concurrent_pickup_same_request_yields_one_loan(self):
        item = self._equipment("Pickup Item")
        req = services.submit_request(self.student_a, [item.id])
        services.approve_request(self.approver_a, req.id)
        line = req.lines.get()
        due = timezone.now() + timedelta(days=2)

        def pickup(staff):
            result = services.pickup_request(
                staff, req.id,
                lines=[{"line_id": line.id, "due_at": due}],
                identity_confirmed=True, physical_items_confirmed=True)
            return result.id

        outcomes = run_concurrently(
            lambda: pickup(self.pickup_a),
            lambda: pickup(self.pickup_b),
        )
        self._assert_one_success_one_error(outcomes, "REQUEST_NOT_APPROVED")
        req.refresh_from_db()
        self.assertEqual(req.status, C.REQUEST_FULFILLED)
        self.assertEqual(Loan.objects.filter(request=req).count(), 1)
        line.refresh_from_db()
        self.assertEqual(line.status, C.LINE_ON_LOAN)
        self.assertEqual(
            AuditEvent.objects.filter(
                action="PICKUP_CONFIRMED", target_id=req.id).count(), 1)
        item.refresh_from_db()
        self.assertEqual(item.state, STATE_BORROWED)

    def test_concurrent_quota_boundary_allows_only_one_extra_line(self):
        existing_items = [self._equipment("Existing A"), self._equipment("Existing B")]
        services.submit_request(self.student_a, [item.id for item in existing_items])
        extra_a = self._equipment("Extra A")
        extra_b = self._equipment("Extra B")

        outcomes = run_concurrently(
            lambda: services.submit_request(self.student_a, [extra_a.id]).id,
            lambda: services.submit_request(self.student_a, [extra_b.id]).id,
        )
        self._assert_one_success_one_error(outcomes, "QUOTA_EXCEEDED")
        self.assertEqual(BorrowingRequest.objects.count(), 2)
        self.assertEqual(
            BorrowingLine.objects.filter(
                request__requester=self.student_a, closed_at__isnull=True).count(),
            C.MAX_ACTIVE_LOANS)
