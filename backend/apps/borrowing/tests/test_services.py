from datetime import timedelta
from unittest.mock import patch

from django.core.management import call_command
from django.db import OperationalError
from django.test import TestCase
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.borrowing import constants as C
from apps.borrowing import services
from apps.borrowing.models import BorrowingLine, Loan, OverdueOverride
from apps.borrowing.tests.base import BorrowingTestBase, open_lines
from apps.inventory.constants import (
    STATE_AVAILABLE, STATE_BORROWED, STATE_RESERVED,
)
from apps.inventory.models import Equipment, EquipmentStateTransition
from config.api_errors import ApiError


class EligibilityAndSubmissionTests(BorrowingTestBase):
    def test_submission_creates_pending_request_without_changing_equipment(self):
        now = timezone.now()
        req, items = self.submit(count=2, now=now)
        self.assertEqual(req.status, C.REQUEST_PENDING)
        self.assertEqual(len(req.lines.all()), 2)
        self.assertEqual([l.status for l in req.lines.order_by("id")], ["PENDING", "PENDING"])
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_AVAILABLE)
        self.assertEqual(open_lines(self.student).count(), 2)
        event = AuditEvent.objects.get(action="REQUEST_SUBMITTED", target_id=req.id)
        self.assertEqual(event.actor_id, self.student.id)

    def test_submission_refuses_unavailable_archived_open_line_and_duplicates(self):
        e1 = self.equipment("E1")
        e2 = self.equipment("E2")
        services.submit_request(self.student, [e1.id])
        with self.assertRaises(ApiError) as ctx:
            services.submit_request(self.student, [e1.id])
        self.assertEqual(ctx.exception.api_code, "EQUIPMENT_ALREADY_IN_ACTIVE_REQUEST")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(
            ctx.exception.api_details[0]["meta"]["request_id"],
            open_lines(self.student).first().request_id)
        # Duplicate
        with self.assertRaises(ApiError) as ctx:
            services.submit_request(self.student2, [e2.id, e2.id])
        self.assertEqual(ctx.exception.api_code, "VALIDATION_ERROR")
        # Unknown
        with self.assertRaises(ApiError):
            services.submit_request(self.student2, [999999])
        # Archived: create then archive equipment not in any open request
        e3 = self.equipment("E3")
        from apps.inventory import services as inv
        inv.archive_equipment(self.admin, e3.id, reason="Old")
        with self.assertRaises(ApiError) as ctx:
            services.submit_request(self.student2, [e3.id])
        self.assertEqual(ctx.exception.api_code, "ITEM_ARCHIVED")
        # Equipment under maintenance
        e4 = inv.register_equipment(
            self.admin, name="Broken", category_id=self.category.id,
            initial_condition_code="DAMAGED", notes="cracked")
        with self.assertRaises(ApiError) as ctx:
            services.submit_request(self.student2, [e4.id])
        self.assertEqual(ctx.exception.api_code, "EQUIPMENT_NOT_AVAILABLE")
        self.assertEqual(open_lines(self.student2).count(), 0)

    def test_quota_three_open_lines_blocks_submission(self):
        req, _ = self.submit(count=3)
        self.assertEqual(open_lines(self.student).count(), 3)
        extra = self.equipment("Extra")
        with self.assertRaises(ApiError) as ctx:
            services.submit_request(self.student, [extra.id])
        self.assertEqual(ctx.exception.api_code, "QUOTA_EXCEEDED")
        self.assertEqual(ctx.exception.status_code, 409)
        elig = services.get_eligibility(self.student)
        self.assertFalse(elig["can_submit_request"])
        self.assertEqual(elig["active_loan_count"], 3)
        self.assertIn("QUOTA_REACHED", [r["code"] for r in elig["blocking_reasons"]])
        # A 2-line submission with 1 existing line would exceed too
        req2, _ = self.submit(borrower=self.student2, count=1, key="s2")
        e_a = self.equipment("A")
        e_b = self.equipment("B")
        e_c = self.equipment("C")
        with self.assertRaises(ApiError) as ctx:
            services.submit_request(self.student2, [e_a.id, e_b.id, e_c.id])
        self.assertEqual(ctx.exception.api_code, "QUOTA_EXCEEDED")

    def test_overdue_block_and_admin_override_visibility(self):
        req, items = self.submit(count=1, now=timezone.now() - timedelta(days=2))
        services.approve_request(self.staff_approve, req.id)
        due = timezone.now() + timedelta(days=1)
        services.pickup_request(
            self.staff_pickup, req.id,
            lines=[{"line_id": req.lines.first().id, "due_at": due}],
            identity_confirmed=True, physical_items_confirmed=True)
        future = due + timedelta(days=2)
        elig = services.get_eligibility(self.student, now=future)
        self.assertFalse(elig["can_submit_request"])
        self.assertEqual(elig["overdue_loan_count"], 1)
        self.assertIn("OVERDUE_LOAN", [r["code"] for r in elig["blocking_reasons"]])
        with self.assertRaises(ApiError) as ctx:
            services.submit_request(self.student, [self.equipment().id], now=future)
        self.assertEqual(ctx.exception.api_code, "OVERDUE_BLOCK")
        # Admin override unblocks new requests and is visible in eligibility.
        override = services.grant_overdue_override(
            self.admin, self.student.id, reason="Agreed return date", now=future)
        elig = services.get_eligibility(self.student, now=future)
        self.assertTrue(elig["can_submit_request"])
        self.assertEqual(elig["active_overdue_override"].id, override.id)
        new_item = self.equipment("AfterOverride")
        req2 = services.submit_request(self.student, [new_item.id], now=future)
        self.assertEqual(req2.status, "PENDING")
        # Overdue loan remains visible and unchanged
        self.assertEqual(BorrowingLine.objects.get(request=req).status, C.LINE_ON_LOAN)

    def test_override_rules_self_admin_expiry_revoke_and_audit(self):
        now = timezone.now()
        with self.assertRaises(ApiError) as ctx:
            services.grant_overdue_override(
                self.staff_approve, self.student.id, reason="nope", now=now)
        self.assertEqual(ctx.exception.api_code, "ADMIN_REQUIRED")
        with self.assertRaises(ApiError) as ctx:
            services.grant_overdue_override(self.admin, self.admin.id, reason="self", now=now)
        self.assertEqual(ctx.exception.api_code, "SELF_OVERRIDE_FORBIDDEN")
        with self.assertRaises(ApiError):
            services.grant_overdue_override(self.admin, self.student.id, reason=" ", now=now)
        with self.assertRaises(ApiError):
            services.grant_overdue_override(
                self.admin, self.student.id, reason="bad expiry",
                expires_at=now - timedelta(minutes=1), now=now)
        override = services.grant_overdue_override(
            self.admin, self.student.id, reason="temporary",
            expires_at=now + timedelta(hours=2), now=now)
        self.assertTrue(AuditEvent.objects.filter(
            action="OVERDUE_OVERRIDE_GRANTED", target_id=override.id).exists())
        self.assertIsNotNone(services._active_override(self.student.id, now))
        self.assertIsNotNone(services._active_override(
            self.student.id, now + timedelta(hours=1)))
        self.assertIsNone(services._active_override(
            self.student.id, now + timedelta(hours=2)))
        revoke_time = now + timedelta(minutes=30)
        revoked = services.revoke_overdue_override(
            self.admin, override.id, reason="Returned", now=revoke_time)
        self.assertEqual(revoked.revoked_by_id, self.admin.id)
        self.assertTrue(AuditEvent.objects.filter(
            action="OVERDUE_OVERRIDE_REVOKED", target_id=override.id).exists())
        with self.assertRaises(ApiError) as ctx:
            services.revoke_overdue_override(
                self.admin, override.id, reason="again", now=revoke_time)
        self.assertEqual(ctx.exception.api_code, "ALREADY_REVOKED")
        with self.assertRaises(ApiError) as ctx:
            services.revoke_overdue_override(
                self.staff_approve, override.id, reason="x", now=revoke_time)
        self.assertEqual(ctx.exception.api_code, "ADMIN_REQUIRED")


class ApprovalRejectionAndReservationTests(BorrowingTestBase):
    def test_approval_reserves_all_lines_for_48_hours_and_audits(self):
        now = timezone.now()
        req, items = self.submit(count=2, now=now)
        approved = services.approve_request(
            self.staff_approve, req.id, note="Collect at desk", now=now)
        self.assertEqual(approved.status, "APPROVED")
        self.assertEqual(approved.decided_by_id, self.staff_approve.id)
        self.assertEqual(approved.decision_note, "Collect at desk")
        for line in approved.lines.order_by("id"):
            self.assertEqual(line.status, C.LINE_RESERVED)
            self.assertEqual(line.reserved_at, now)
            self.assertEqual(line.reserved_until, now + timedelta(hours=48))
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_RESERVED)
            trans = EquipmentStateTransition.objects.filter(
                equipment=item, source_type="REQUEST_APPROVAL").get()
            self.assertEqual(trans.source_id, req.id)
            self.assertEqual(trans.actor_id, self.staff_approve.id)
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_APPROVED", target_id=req.id).exists())

    def test_approval_permission_self_quota_and_conflict(self):
        req, items = self.submit()
        with self.assertRaises(ApiError) as ctx:
            services.approve_request(self.student, req.id)
        self.assertEqual(ctx.exception.api_code, "PERMISSION_DENIED")
        # Staff requester cannot self-approve
        self_actor = self.staff_pickup
        req_self, _ = self.submit(borrower=self.staff_approve, key="self")
        from apps.accounts.models import StaffPermission
        StaffPermission.objects.create(
            account=self.staff_approve, permission_code="PROCESS_PICKUP",
            granted_by=self.admin)
        with self.assertRaises(ApiError) as ctx:
            services.approve_request(self.staff_approve, req_self.id)
        self.assertEqual(ctx.exception.api_code, "SELF_APPROVAL_FORBIDDEN")
        # Already decided -> REQUEST_NOT_PENDING
        services.approve_request(self.staff_approve, req.id)
        with self.assertRaises(ApiError) as ctx:
            services.approve_request(self.staff_approve, req.id)
        self.assertEqual(ctx.exception.api_code, "REQUEST_NOT_PENDING")
        # Quota violation via direct DB manipulation (open lines > 3)
        req2, _ = self.submit(borrower=self.external, count=1, key="ext")
        # Make the request old/approved status without reservation? Instead add extra lines
        # to another request to push open count over quota at approval time.
        req3, _ = self.submit(borrower=self.external, count=1, key="ext2")
        # external now has 2 open lines; inject a third pending line directly via another request
        extra_item = self.equipment("QuotaExtra")
        extra_item2 = self.equipment("QuotaExtra2")
        from apps.borrowing.models import BorrowingRequest
        extra_req = BorrowingRequest.objects.create(
            requester=self.external, submitted_at=timezone.now())
        BorrowingLine.objects.create(
            request=extra_req, equipment=extra_item, status="PENDING",
            requested_at=timezone.now())
        BorrowingLine.objects.create(
            request=extra_req, equipment=extra_item2, status="PENDING",
            requested_at=timezone.now())
        with self.assertRaises(ApiError) as ctx:
            services.approve_request(self.staff_approve, req3.id)
        self.assertEqual(ctx.exception.api_code, "QUOTA_EXCEEDED")
        # A line changed out from under a pending request -> conflict, nothing reserved
        req4, items4 = self.submit(borrower=self.student2, key="s2")
        line4 = req4.lines.get()
        BorrowingLine.objects.filter(pk=line4.pk).update(
            status=C.LINE_CANCELLED, close_reason=C.CLOSE_CANCELLED,
            closed_at=timezone.now())
        with self.assertRaises(ApiError) as ctx:
            services.approve_request(self.staff_approve, req4.id)
        self.assertEqual(ctx.exception.api_code, "CONCURRENT_MODIFICATION")
        req4.refresh_from_db()
        self.assertEqual(req4.status, "PENDING")
        items4[0].refresh_from_db()
        self.assertEqual(items4[0].state, STATE_AVAILABLE)

    def test_approval_unavailable_and_rollback_on_failure(self):
        req, items = self.submit(count=2)
        # Make second item unavailable after submission
        items[1].state = STATE_BORROWED
        Equipment.objects.filter(pk=items[1].pk).update(state=STATE_BORROWED)
        with self.assertRaises(ApiError) as ctx:
            services.approve_request(self.staff_approve, req.id)
        self.assertEqual(ctx.exception.api_code, "EQUIPMENT_NOT_AVAILABLE")
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")
        items[0].refresh_from_db()
        self.assertEqual(items[0].state, STATE_AVAILABLE)
        # Forced audit failure rolls back all reservation changes.
        Equipment.objects.filter(pk=items[1].pk).update(state=STATE_AVAILABLE)
        with patch("apps.borrowing.services.create_event",
                   side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                services.approve_request(self.staff_approve, req.id)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")
        self.assertEqual(
            BorrowingLine.objects.filter(request=req, status="PENDING").count(), 2)
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_AVAILABLE)
        self.assertEqual(EquipmentStateTransition.objects.filter(
            source_type="REQUEST_APPROVAL").count(), 0)

class LifecycleTests(BorrowingTestBase):
    def test_reject_and_cancel_rules(self):
        req, items = self.submit()
        services.reject_request(self.staff_approve, req.id, reason="Class reserved")
        req.refresh_from_db()
        self.assertEqual(req.status, "REJECTED")
        self.assertEqual(req.decision_note, "Class reserved")
        line = req.lines.get()
        self.assertEqual(line.status, C.LINE_CANCELLED)
        self.assertEqual(line.close_reason, C.CLOSE_REJECTED)
        items[0].refresh_from_db()
        self.assertEqual(items[0].state, STATE_AVAILABLE)
        # Reject again not pending
        with self.assertRaises(ApiError) as ctx:
            services.reject_request(self.staff_approve, req.id, reason="Again")
        self.assertEqual(ctx.exception.api_code, "REQUEST_NOT_PENDING")
        # Requester cancel only
        req2, items2 = self.submit(borrower=self.student2, key="cancel")
        with self.assertRaises(ApiError) as ctx:
            services.cancel_request(self.student, req2.id, reason="Mine")
        self.assertEqual(ctx.exception.api_code, "OBJECT_ACCESS_DENIED")
        with self.assertRaises(ApiError) as ctx:
            services.cancel_request(self.staff_plain, req2.id, reason="Staff")
        self.assertEqual(ctx.exception.api_code, "PERMISSION_DENIED")
        cancelled = services.cancel_request(self.student2, req2.id, reason="Changed mind")
        self.assertEqual(cancelled.status, "CANCELLED")
        self.assertEqual(cancelled.cancellation_reason, "Changed mind")
        self.assertEqual(cancelled.lines.get().close_reason, C.CLOSE_CANCELLED)
        items2[0].refresh_from_db()
        self.assertEqual(items2[0].state, STATE_AVAILABLE)
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_CANCELLED", target_id=req2.id).exists())
        # Self-rejection
        own, _ = self.submit(borrower=self.staff_approve, key="own")
        with self.assertRaises(ApiError) as ctx:
            services.reject_request(self.staff_approve, own.id, reason="self")
        self.assertEqual(ctx.exception.api_code, "SELF_REJECTION_FORBIDDEN")

    def test_staff_cancel_reservation_releases_items_and_refuses_after_pickup(self):
        req, items = self.submit(count=2)
        services.approve_request(self.staff_approve, req.id)
        cancelled = services.cancel_reservation(
            self.staff_approve, req.id, reason="Not collected")
        self.assertEqual(cancelled.status, "CANCELLED")
        for line in cancelled.lines.all():
            self.assertEqual(line.status, C.LINE_CANCELLED)
            self.assertEqual(line.close_reason, C.CLOSE_CANCELLED)
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_AVAILABLE)
            trans = EquipmentStateTransition.objects.filter(
                equipment=item, source_type="STAFF_CANCELLATION").get()
            self.assertEqual(trans.actor_id, self.staff_approve.id)
        with self.assertRaises(ApiError) as ctx:
            services.cancel_reservation(self.staff_approve, req.id, reason="again")
        self.assertEqual(ctx.exception.api_code, "REQUEST_NOT_CANCELLABLE")
        # After pickup cancel refused
        req2, _ = self.submit(key="pick")
        services.approve_request(self.staff_approve, req2.id)
        services.pickup_request(
            self.staff_pickup, req2.id,
            lines=[{"line_id": req2.lines.get().id,
                    "due_at": timezone.now() + timedelta(days=2)}],
            identity_confirmed=True, physical_items_confirmed=True)
        with self.assertRaises(ApiError) as ctx:
            services.cancel_reservation(self.staff_approve, req2.id, reason="late")
        self.assertEqual(ctx.exception.api_code, "REQUEST_NOT_CANCELLABLE")
        # Lacking permission
        req3, _ = self.submit(key="perm")
        services.approve_request(self.staff_approve, req3.id)
        with self.assertRaises(ApiError) as ctx:
            services.cancel_reservation(self.staff_pickup, req3.id, reason="no")
        self.assertEqual(ctx.exception.api_code, "PERMISSION_DENIED")


class PickupTests(BorrowingTestBase):
    def test_pickup_creates_loan_sets_due_dates_and_audits(self):
        req, items = self.submit(count=2)
        services.approve_request(self.staff_approve, req.id)
        now = timezone.now()
        due = now + timedelta(days=7)
        lines = list(req.lines.order_by("id"))
        fulfilled = services.pickup_request(
            self.staff_pickup, req.id,
            lines=[{"line_id": line.id, "due_at": due} for line in lines],
            identity_confirmed=True, physical_items_confirmed=True,
            note="ID checked", now=now)
        self.assertEqual(fulfilled.status, "FULFILLED")
        loan = Loan.objects.get(request=req)
        self.assertEqual(loan.status, "OPEN")
        for line in fulfilled.lines.order_by("id"):
            self.assertEqual(line.status, C.LINE_ON_LOAN)
            self.assertEqual(line.loan_id, loan.id)
            self.assertEqual(line.released_by_id, self.staff_pickup.id)
            self.assertEqual(line.due_at, due)
            self.assertEqual(line.picked_up_at, now)
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_BORROWED)
        pickup_event = AuditEvent.objects.get(action="PICKUP_CONFIRMED", target_id=req.id)
        self.assertEqual(pickup_event.actor_id, self.staff_pickup.id)
        self.assertTrue(pickup_event.after_values["identity_confirmed"])
        self.assertTrue(pickup_event.after_values["physical_items_confirmed"])
        self.assertEqual(pickup_event.after_values["note"], "ID checked")
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_FULFILLED", target_id=req.id).exists())

    def test_pickup_refusals_leave_reservation_intact(self):
        now = timezone.now()
        req, items = self.submit(count=1, now=now)
        line = req.lines.get()
        due = now + timedelta(days=3)
        # Not approved
        with self.assertRaises(ApiError) as ctx:
            services.pickup_request(
                self.staff_pickup, req.id,
                lines=[{"line_id": line.id, "due_at": due}],
                identity_confirmed=True, physical_items_confirmed=True, now=now)
        self.assertEqual(ctx.exception.api_code, "REQUEST_NOT_APPROVED")
        services.approve_request(self.staff_approve, req.id, now=now)
        # Missing/false confirmations
        with self.assertRaises(ApiError) as ctx:
            services.pickup_request(
                self.staff_pickup, req.id,
                lines=[{"line_id": line.id, "due_at": due}],
                identity_confirmed=False, physical_items_confirmed=True, now=now)
        self.assertEqual(ctx.exception.api_code, "CONFIRMATION_REQUIRED")
        # Missing permission
        with self.assertRaises(ApiError) as ctx:
            services.pickup_request(
                self.staff_approve, req.id,
                lines=[{"line_id": line.id, "due_at": due}],
                identity_confirmed=True, physical_items_confirmed=True, now=now)
        self.assertEqual(ctx.exception.api_code, "PERMISSION_DENIED")
        # Invalid due dates
        for bad_due in (None, now - timedelta(minutes=1), now + timedelta(days=14, seconds=1)):
            with self.assertRaises(ApiError) as ctx:
                services.pickup_request(
                    self.staff_pickup, req.id,
                    lines=[{"line_id": line.id, "due_at": bad_due}],
                    identity_confirmed=True, physical_items_confirmed=True, now=now)
            self.assertEqual(ctx.exception.api_code, "INVALID_DUE_DATE")
        # Unknown line
        with self.assertRaises(ApiError) as ctx:
            services.pickup_request(
                self.staff_pickup, req.id,
                lines=[{"line_id": 999999, "due_at": due}],
                identity_confirmed=True, physical_items_confirmed=True, now=now)
        self.assertEqual(ctx.exception.api_code, "VALIDATION_ERROR")
        # Boundary exactly 14 days is allowed
        boundary = now + timedelta(days=14)
        # Partial pickup refusal with 2 lines
        req2, _ = self.submit(borrower=self.student2, count=2, key="partial", now=now)
        services.approve_request(self.staff_approve, req2.id, now=now)
        l2 = list(req2.lines.order_by("id"))
        with self.assertRaises(ApiError) as ctx:
            services.pickup_request(
                self.staff_pickup, req2.id,
                lines=[{"line_id": l2[0].id, "due_at": due}],
                identity_confirmed=True, physical_items_confirmed=True, now=now)
        self.assertEqual(ctx.exception.api_code, "PARTIAL_PICKUP_NOT_SUPPORTED")
        # Self pickup
        own, _ = self.submit(borrower=self.staff_pickup, key="selfpick", now=now)
        services.approve_request(self.staff_approve, own.id, now=now)
        from apps.accounts.models import StaffPermission
        StaffPermission.objects.create(
            account=self.staff_pickup, permission_code="APPROVE_REQUEST",
            granted_by=self.admin)
        with self.assertRaises(ApiError) as ctx:
            services.pickup_request(
                self.staff_pickup, own.id,
                lines=[{"line_id": own.lines.get().id, "due_at": due}],
                identity_confirmed=True, physical_items_confirmed=True, now=now)
        self.assertEqual(ctx.exception.api_code, "SELF_PICKUP_FORBIDDEN")
        # Expired reservation refused even before job runs
        expired_time = now + timedelta(hours=48)
        with self.assertRaises(ApiError) as ctx:
            services.pickup_request(
                self.staff_pickup, req.id,
                lines=[{"line_id": line.id, "due_at": boundary}],
                identity_confirmed=True, physical_items_confirmed=True,
                now=expired_time)
        self.assertEqual(ctx.exception.api_code, "RESERVATION_EXPIRED")
        # Reservation still intact
        req.refresh_from_db()
        self.assertEqual(req.status, "APPROVED")
        line.refresh_from_db()
        self.assertEqual(line.status, C.LINE_RESERVED)
        items[0].refresh_from_db()
        self.assertEqual(items[0].state, STATE_RESERVED)

    def test_pickup_rolls_back_on_forced_failure(self):
        now = timezone.now()
        req, items = self.submit(now=now)
        services.approve_request(self.staff_approve, req.id, now=now)
        line = req.lines.get()
        with patch("apps.borrowing.services.create_event",
                   side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                services.pickup_request(
                    self.staff_pickup, req.id,
                    lines=[{"line_id": line.id, "due_at": now + timedelta(days=2)}],
                    identity_confirmed=True, physical_items_confirmed=True, now=now)
        req.refresh_from_db()
        self.assertEqual(req.status, "APPROVED")
        line.refresh_from_db()
        self.assertEqual(line.status, C.LINE_RESERVED)
        self.assertEqual(Loan.objects.count(), 0)
        items[0].refresh_from_db()
        self.assertEqual(items[0].state, STATE_RESERVED)


class ExpiryTests(BorrowingTestBase):
    def test_reservation_expiry_job_boundary_and_idempotency(self):
        now = timezone.now()
        req, items = self.submit(count=2, now=now)
        services.approve_request(self.staff_approve, req.id, now=now)
        before = now + timedelta(hours=48) - timedelta(seconds=1)
        result = services.expire_uncollected_reservations(now=before)
        self.assertEqual(result, {"expired_lines": 0, "expired_requests": 0})
        self.assertEqual(
            BorrowingLine.objects.filter(request=req, status="RESERVED").count(), 2)
        at_expiry = now + timedelta(hours=48)
        result = services.expire_uncollected_reservations(now=at_expiry)
        self.assertEqual(result, {"expired_lines": 2, "expired_requests": 1})
        req.refresh_from_db()
        self.assertEqual(req.status, "EXPIRED")
        self.assertEqual(req.closed_at, at_expiry)
        for line in req.lines.all():
            self.assertEqual(line.status, C.LINE_EXPIRED)
            self.assertEqual(line.close_reason, C.CLOSE_EXPIRED)
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_AVAILABLE)
            trans = EquipmentStateTransition.objects.filter(
                equipment=item, source_type="RESERVATION_EXPIRY").get()
            self.assertIsNone(trans.actor_id)
        from apps.audit.models import AuditEvent
        events = AuditEvent.objects.filter(action="RESERVATION_EXPIRED", target_id=req.id)
        self.assertEqual(events.count(), 3)
        for event in events:
            self.assertIsNone(event.actor_id)
            self.assertEqual(event.actor_role_snapshot, "SYSTEM")
        # Second run is a no-op.
        result = services.expire_uncollected_reservations(now=at_expiry + timedelta(hours=1))
        self.assertEqual(result, {"expired_lines": 0, "expired_requests": 0})
        self.assertEqual(EquipmentStateTransition.objects.filter(
            source_type="RESERVATION_EXPIRY").count(), 2)
        self.assertEqual(AuditEvent.objects.filter(
            action="RESERVATION_EXPIRED", target_id=req.id).count(), 3)

    def test_pending_request_expiry_at_seven_days_without_equipment_change(self):
        now = timezone.now()
        req, items = self.submit(count=2, now=now)
        before = now + timedelta(days=7) - timedelta(seconds=1)
        result = services.expire_pending_requests(now=before)
        self.assertEqual(result, {"expired_requests": 0})
        at_expiry = now + timedelta(days=7)
        result = services.expire_pending_requests(now=at_expiry)
        self.assertEqual(result, {"expired_requests": 1})
        req.refresh_from_db()
        self.assertEqual(req.status, "EXPIRED")
        self.assertEqual(req.closed_at, at_expiry)
        for line in req.lines.all():
            self.assertEqual(line.status, C.LINE_EXPIRED)
            self.assertEqual(line.close_reason, C.CLOSE_EXPIRED)
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_AVAILABLE)
        self.assertEqual(EquipmentStateTransition.objects.filter(
            source_type="RESERVATION_EXPIRY").count(), 0)
        event = AuditEvent.objects.get(action="REQUEST_PENDING_EXPIRED", target_id=req.id)
        self.assertEqual(event.actor_role_snapshot, "SYSTEM")
        self.assertEqual(services.expire_pending_requests(
            now=at_expiry + timedelta(days=1)), {"expired_requests": 0})
        self.assertEqual(AuditEvent.objects.filter(
            action="REQUEST_PENDING_EXPIRED", target_id=req.id).count(), 1)

    def test_management_commands_are_injectable_and_idempotent(self):
        now = timezone.now().replace(microsecond=0)
        req, _ = self.submit(now=now)
        services.approve_request(self.staff_approve, req.id, now=now)
        at = (now + timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
        call_command("expire_reservations", "--now", at, verbosity=0)
        req.refresh_from_db()
        self.assertEqual(req.status, "EXPIRED")
        call_command("expire_reservations", "--now", at, verbosity=0)
        self.assertEqual(EquipmentStateTransition.objects.filter(
            source_type="RESERVATION_EXPIRY").count(), 1)
        req2, _ = self.submit(borrower=self.student2, now=now, key="pending")
        at7 = (now + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        call_command("expire_pending_requests", "--now", at7, verbosity=0)
        req2.refresh_from_db()
        self.assertEqual(req2.status, "EXPIRED")


class RetryHelperTests(TestCase):
    def test_retries_retryable_failure_then_succeeds(self):
        attempts = []

        def flaky():
            attempts.append(1)
            if len(attempts) < 3:
                raise OperationalError("deadlock detected")
            return "ok"

        with patch("apps.borrowing.services.time.sleep"):
            self.assertEqual(services._run_with_retry(flaky), "ok")
        self.assertEqual(len(attempts), 3)

    def test_exhausted_retries_map_to_503_with_retry_after(self):
        attempts = []

        def deadlock():
            attempts.append(1)
            raise OperationalError("deadlock detected")

        with patch("apps.borrowing.services.time.sleep"):
            with self.assertRaises(ApiError) as ctx:
                services._run_with_retry(deadlock, attempts=4)
        self.assertEqual(len(attempts), 4)
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.api_code, "SERVICE_UNAVAILABLE")
        self.assertEqual(ctx.exception.headers.get("Retry-After"), "1")

    def test_non_retryable_operational_error_is_not_retried(self):
        attempts = []

        def broken():
            attempts.append(1)
            raise OperationalError("no such table")

        with self.assertRaises(OperationalError):
            services._run_with_retry(broken)
        self.assertEqual(len(attempts), 1)
