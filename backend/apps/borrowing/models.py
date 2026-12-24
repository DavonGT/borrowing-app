"""Borrowing models: requests, lines, loans, overdue overrides (DATA_MODEL.md §3.7-3.9, 3.13)."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from apps.borrowing.constants import (
    CLOSED_LINE_STATUSES,
    CLOSE_REASONS,
    OPEN_LINE_STATUSES,
    REQUEST_STATUSES,
    RESERVATION_HOURS,
    MAX_LOAN_DAYS,
    MAX_ACTIVE_LOANS,
    LINE_STATUSES,
)


class RequestQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionError("Borrowing requests are changed only through the service layer.")

    def delete(self):
        raise PermissionError("Borrowing requests are retained as history and never deleted.")


class LineQuerySet(models.QuerySet):
    def delete(self):
        raise PermissionError("Borrowing lines are retained as history and never deleted.")


class BorrowingRequest(models.Model):
    requester = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, related_name="borrowing_requests")
    status = models.CharField(max_length=20, default="PENDING")
    submitted_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, null=True, blank=True,
        related_name="decided_borrowing_requests")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, null=True, blank=True,
        related_name="cancelled_borrowing_requests")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = RequestQuerySet.as_manager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=REQUEST_STATUSES), name="request_status_valid"),
            models.CheckConstraint(
                condition=Q(decided_by__isnull=True) | ~Q(decided_by=F("requester")),
                name="request_no_self_decision"),
            models.CheckConstraint(
                condition=(
                    ~Q(status="PENDING")
                    | Q(
                        decided_by__isnull=True,
                        decided_at__isnull=True,
                        decision_note__isnull=True,
                        cancelled_by__isnull=True,
                        cancelled_at__isnull=True,
                        cancellation_reason__isnull=True,
                        closed_at__isnull=True,
                    )
                ),
                name="request_pending_fields_null",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status__in=["APPROVED", "FULFILLED", "REJECTED"])
                    | Q(decided_by__isnull=False, decided_at__isnull=False)
                ),
                name="request_decided_fields_required",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status="REJECTED")
                    | (Q(decision_note__isnull=False) & ~Q(decision_note=""))
                ),
                name="request_rejected_requires_note",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status="CANCELLED")
                    | (
                        Q(cancelled_by__isnull=False)
                        & Q(cancelled_at__isnull=False)
                        & Q(cancellation_reason__isnull=False)
                        & ~Q(cancellation_reason="")
                    )
                ),
                name="request_cancelled_fields_required",
            ),
            models.CheckConstraint(
                condition=(
                    Q(cancelled_by__isnull=True, cancelled_at__isnull=True,
                      cancellation_reason__isnull=True)
                    | Q(status="CANCELLED")
                ),
                name="request_cancellation_only_cancelled",
            ),
            models.CheckConstraint(
                condition=~Q(status="EXPIRED") | Q(closed_at__isnull=False),
                name="request_expired_requires_closed",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status__in=["FULFILLED", "REJECTED", "CANCELLED", "EXPIRED"],
                      closed_at__isnull=False)
                    | Q(status__in=["PENDING", "APPROVED"], closed_at__isnull=True)
                ),
                name="request_closed_state_consistent",
            ),
            models.CheckConstraint(
                condition=Q(decided_at__isnull=True) | Q(decided_at__gte=F("submitted_at")),
                name="request_decided_after_submit",
            ),
            models.CheckConstraint(
                condition=Q(cancelled_at__isnull=True) | Q(cancelled_at__gte=F("submitted_at")),
                name="request_cancelled_after_submit",
            ),
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True) | Q(closed_at__gte=F("submitted_at")),
                name="request_closed_after_submit",
            ),
        ]
        indexes = [
            models.Index(fields=["requester", "-submitted_at"],
                         name="req_requester_submitted_idx"),
            models.Index(fields=["status", "submitted_at"],
                         name="request_status_submitted_idx"),
            models.Index(fields=["status", "closed_at"],
                         name="request_status_closed_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            previous = BorrowingRequest.objects.filter(pk=self.pk).values(
                "requester_id", "status", "submitted_at").first()
            if previous is not None:
                if previous["requester_id"] != self.requester_id:
                    raise ValidationError("Request requester is immutable.")
                if previous["status"] in ("FULFILLED", "REJECTED", "CANCELLED", "EXPIRED"):
                    raise ValidationError("Terminal borrowing requests are immutable.")
                if previous["submitted_at"] != self.submitted_at:
                    raise ValidationError("Request submission time is immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Borrowing requests are retained as history and never deleted.")

    def __str__(self):
        return f"request:{self.id}:{self.status}"


class Loan(models.Model):
    request = models.OneToOneField(
        BorrowingRequest, on_delete=models.RESTRICT, related_name="loan")
    opened_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True) | Q(closed_at__gte=F("opened_at")),
                name="loan_closed_after_open",
            ),
        ]
        indexes = [
            models.Index(fields=["opened_at"], name="loan_opened_idx"),
            models.Index(fields=["closed_at"], name="loan_closed_idx"),
            models.Index(fields=["opened_at"], condition=Q(closed_at__isnull=True),
                         name="loan_open_idx"),
        ]

    @property
    def status(self):
        return "OPEN" if self.closed_at is None else "CLOSED"

    def delete(self, *args, **kwargs):
        raise PermissionError("Loans are retained as history and never deleted.")

    def __str__(self):
        return f"loan:{self.id}:{self.status}"


class BorrowingLine(models.Model):
    request = models.ForeignKey(
        BorrowingRequest, on_delete=models.RESTRICT, related_name="lines")
    equipment = models.ForeignKey(
        "inventory.Equipment", on_delete=models.RESTRICT, related_name="borrowing_lines")
    status = models.CharField(max_length=20, default="PENDING")
    requested_at = models.DateTimeField(default=timezone.now)
    reserved_at = models.DateTimeField(null=True, blank=True)
    reserved_until = models.DateTimeField(null=True, blank=True)
    picked_up_at = models.DateTimeField(null=True, blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    released_by = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, null=True, blank=True,
        related_name="released_borrowing_lines")
    loan = models.ForeignKey(
        Loan, on_delete=models.RESTRICT, null=True, blank=True, related_name="lines")
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.CharField(max_length=20, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = LineQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["request", "equipment"], name="line_request_equipment_unique"),
            models.UniqueConstraint(
                fields=["equipment"], condition=Q(closed_at__isnull=True),
                name="line_one_open_per_equipment"),
            models.CheckConstraint(
                condition=Q(status__in=LINE_STATUSES), name="line_status_valid"),
            models.CheckConstraint(
                condition=Q(close_reason__isnull=True) | Q(close_reason__in=CLOSE_REASONS),
                name="line_close_reason_valid",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status="PENDING")
                    | Q(
                        reserved_at__isnull=True,
                        reserved_until__isnull=True,
                        picked_up_at__isnull=True,
                        due_at__isnull=True,
                        released_by__isnull=True,
                        loan__isnull=True,
                        closed_at__isnull=True,
                        close_reason__isnull=True,
                    )
                ),
                name="line_pending_fields_null",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status="RESERVED")
                    | Q(
                        reserved_at__isnull=False,
                        reserved_until__isnull=False,
                        picked_up_at__isnull=True,
                        due_at__isnull=True,
                        released_by__isnull=True,
                        loan__isnull=True,
                        closed_at__isnull=True,
                        close_reason__isnull=True,
                    )
                ),
                name="line_reserved_fields",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status="ON_LOAN")
                    | Q(
                        reserved_at__isnull=False,
                        reserved_until__isnull=False,
                        picked_up_at__isnull=False,
                        due_at__isnull=False,
                        released_by__isnull=False,
                        loan__isnull=False,
                        closed_at__isnull=True,
                        close_reason__isnull=True,
                    )
                ),
                name="line_on_loan_fields",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status__in=CLOSED_LINE_STATUSES,
                      closed_at__isnull=False, close_reason__isnull=False)
                    | Q(status__in=OPEN_LINE_STATUSES,
                        closed_at__isnull=True, close_reason__isnull=True)
                ),
                name="line_closed_fields_consistent",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status__in=["RETURNED", "LOST"])
                    | Q(
                        reserved_at__isnull=False,
                        reserved_until__isnull=False,
                        picked_up_at__isnull=False,
                        due_at__isnull=False,
                        released_by__isnull=False,
                        loan__isnull=False,
                    )
                ),
                name="line_closed_picked_fields_required",
            ),
            models.CheckConstraint(
                condition=~Q(status="RETURNED") | Q(close_reason="RETURNED"),
                name="line_returned_reason",
            ),
            models.CheckConstraint(
                condition=~Q(status="LOST") | Q(close_reason="LOST"),
                name="line_lost_reason",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status="CANCELLED")
                    | Q(close_reason__in=["CANCELLED", "REJECTED"])
                ),
                name="line_cancelled_reason",
            ),
            models.CheckConstraint(
                condition=~Q(status="EXPIRED") | Q(close_reason="EXPIRED"),
                name="line_expired_reason",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status__in=["CANCELLED", "EXPIRED"])
                    | Q(picked_up_at__isnull=True, due_at__isnull=True,
                        released_by__isnull=True, loan__isnull=True)
                ),
                name="line_cancelled_expired_unpicked",
            ),
            models.CheckConstraint(
                condition=(
                    Q(reserved_at__isnull=True)
                    | Q(reserved_until__isnull=False, reserved_until__gt=F("reserved_at"))
                ),
                name="line_reservation_window",
            ),
            models.CheckConstraint(
                condition=(
                    Q(due_at__isnull=True)
                    | (Q(picked_up_at__isnull=False) & Q(due_at__gt=F("picked_up_at")))
                ),
                name="line_due_after_pickup",
            ),
            models.CheckConstraint(
                condition=(
                    Q(closed_at__isnull=True) | Q(closed_at__gte=F("requested_at"))
                ),
                name="line_closed_after_requested",
            ),
        ]
        indexes = [
            models.Index(fields=["request", "status"], name="line_request_status_idx"),
            models.Index(fields=["equipment", "status"], name="line_equipment_status_idx"),
            models.Index(fields=["due_at"], name="line_due_idx"),
            models.Index(fields=["request", "closed_at"], name="line_request_closed_idx"),
        ]

    def clean(self):
        if self.reserved_at and self.reserved_until:
            if self.reserved_until != self.reserved_at + timedelta(hours=RESERVATION_HOURS):
                raise ValidationError(
                    "Reservation window must be exactly 48 hours after reserved_at.")
        if self.picked_up_at and self.due_at:
            if self.due_at <= self.picked_up_at:
                raise ValidationError("Due date must be after pickup time.")
            if self.due_at > self.picked_up_at + timedelta(days=MAX_LOAN_DAYS):
                raise ValidationError("Due date must not exceed 14 days after pickup.")

    def save(self, *args, **kwargs):
        self.clean()
        if not self._state.adding:
            previous = BorrowingLine.objects.filter(pk=self.pk).values(
                "request_id", "equipment_id", "requested_at").first()
            if previous is not None:
                if (
                    previous["request_id"] != self.request_id
                    or previous["equipment_id"] != self.equipment_id
                    or previous["requested_at"] != self.requested_at
                ):
                    raise ValidationError(
                        "Line request, equipment, and requested time are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Borrowing lines are retained as history and never deleted.")

    def __str__(self):
        return f"line:{self.id}:{self.status}"


class OverdueOverride(models.Model):
    borrower = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, related_name="overdue_overrides")
    granted_by = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, related_name="granted_overrides")
    reason = models.TextField()
    granted_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, null=True, blank=True,
        related_name="revoked_overrides")
    revoke_reason = models.TextField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~Q(reason=""), name="overdue_override_reason_required"),
            models.CheckConstraint(
                condition=(
                    Q(expires_at__isnull=True) | Q(expires_at__gt=F("granted_at"))
                ),
                name="overdue_override_expiry_after_grant",
            ),
            models.CheckConstraint(
                condition=~Q(granted_by=F("borrower")),
                name="overdue_override_no_self_grant",
            ),
            models.CheckConstraint(
                condition=(
                    Q(revoked_at__isnull=True, revoked_by__isnull=True,
                      revoke_reason__isnull=True)
                    | Q(revoked_at__isnull=False, revoked_by__isnull=False,
                        revoke_reason__isnull=False)
                    & ~Q(revoke_reason="")
                ),
                name="overdue_override_revocation_pair",
            ),
            models.CheckConstraint(
                condition=Q(revoked_at__isnull=True) | Q(revoked_at__gte=F("granted_at")),
                name="overdue_override_revoked_after_grant",
            ),
        ]
        indexes = [
            models.Index(fields=["borrower"], name="override_borrower_idx"),
            models.Index(
                fields=["borrower", "expires_at"],
                condition=Q(revoked_at__isnull=True),
                name="override_active_borrower_idx",
            ),
        ]

    def delete(self, *args, **kwargs):
        raise PermissionError("Overdue overrides are retained as history and never deleted.")

    def __str__(self):
        return f"override:{self.id}:{self.borrower_id}"
