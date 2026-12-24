from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.borrowing.constants import (
    CLOSE_CANCELLED, CLOSE_EXPIRED, CLOSE_REJECTED,
    LINE_CANCELLED, LINE_EXPIRED, LINE_ON_LOAN, LINE_PENDING, LINE_RESERVED,
    REQUEST_APPROVED, REQUEST_CANCELLED, REQUEST_EXPIRED, REQUEST_PENDING,
)
from apps.borrowing.models import (
    BorrowingLine, BorrowingRequest, Loan, OverdueOverride,
)
from apps.borrowing.tests.base import BorrowingTestBase, open_lines


class BorrowingModelTests(BorrowingTestBase):
    def test_request_constraints_reject_incoherent_states(self):
        req = BorrowingRequest.objects.create(requester=self.student, submitted_at=timezone.now())
        # PENDING fields must be null; decision fields are invalid.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingRequest.objects.create(
                    requester=self.student, status=REQUEST_PENDING,
                    decided_by=self.staff_approve, decided_at=timezone.now())
        # No self-decision.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingRequest.objects.create(
                    requester=self.student, status=REQUEST_APPROVED,
                    decided_by=self.student, decided_at=timezone.now())
        # Rejected requires a reason.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingRequest.objects.create(
                    requester=self.student, status="REJECTED",
                    decided_by=self.staff_approve, decided_at=timezone.now(),
                    closed_at=timezone.now())
        # Cancelled requires cancellation fields.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingRequest.objects.create(
                    requester=self.student, status=REQUEST_CANCELLED,
                    closed_at=timezone.now())
        # Expired requires closed_at.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingRequest.objects.create(
                    requester=self.student, status=REQUEST_EXPIRED)
        self.assertEqual(req.status, REQUEST_PENDING)
        with self.assertRaises(PermissionError):
            req.delete()

    def test_line_partial_unique_open_equipment_and_reservation_window(self):
        req, items = self.submit(count=1)
        equipment = items[0]
        now = timezone.now()
        # One open line per equipment.
        other = BorrowingRequest.objects.create(requester=self.student2, submitted_at=now)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingLine.objects.create(
                    request=other, equipment=equipment, status=LINE_PENDING,
                    requested_at=now)
        line = BorrowingLine.objects.get(request=req)
        # Exact 48 hour reservation window.
        with self.assertRaises(ValidationError):
            line.status = LINE_RESERVED
            line.reserved_at = now
            line.reserved_until = now + timedelta(hours=47)
            line.save()
        # ON_LOAN requires loan, pickup, due date.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingLine.objects.filter(pk=line.pk).update(
                    status=LINE_ON_LOAN, reserved_at=now,
                    reserved_until=now + timedelta(hours=48))
        # Closed requires close_reason.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingLine.objects.filter(pk=line.pk).update(
                    status=LINE_CANCELLED, closed_at=now, close_reason=None)
        with self.assertRaises(PermissionError):
            line.delete()

    def test_closed_reason_and_unpicked_constraints(self):
        req, items = self.submit(count=1)
        now = timezone.now()
        line = BorrowingLine.objects.get(request=req)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingLine.objects.filter(pk=line.pk).update(
                    status=LINE_CANCELLED, closed_at=now, close_reason=CLOSE_REJECTED,
                    picked_up_at=now, due_at=now + timedelta(days=1))
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BorrowingLine.objects.filter(pk=line.pk).update(
                    status=LINE_EXPIRED, closed_at=now, close_reason=CLOSE_EXPIRED,
                    picked_up_at=now, due_at=now + timedelta(days=1))

    def test_loan_and_override_constraints(self):
        req, _ = self.submit()
        now = timezone.now()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Loan.objects.create(request=req, opened_at=now, closed_at=now - timedelta(seconds=1))
        with self.assertRaises(PermissionError):
            Loan.objects.create(request=req, opened_at=now).delete()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OverdueOverride.objects.create(
                    borrower=self.student, granted_by=self.student, reason="x", granted_at=now)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OverdueOverride.objects.create(
                    borrower=self.student, granted_by=self.admin, reason="", granted_at=now)
        override = OverdueOverride.objects.create(
            borrower=self.student, granted_by=self.admin, reason="reason", granted_at=now)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OverdueOverride.objects.filter(pk=override.pk).update(
                    revoked_at=now, revoked_by=None, revoke_reason=None)
        with self.assertRaises(PermissionError):
            override.delete()
