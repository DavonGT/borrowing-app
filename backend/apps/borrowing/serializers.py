"""Wire representations and request serializers for borrowing resources (API_SPECIFICATION §6-7)."""
from __future__ import annotations

from django.utils import timezone
from rest_framework import serializers

from apps.accounts.models import Account
from apps.borrowing import constants as C
from apps.borrowing.models import BorrowingLine, BorrowingRequest, Loan, OverdueOverride
from apps.inventory.constants import IDENTIFIER_ACTIVE, IDENTIFIER_ASSET_CODE
from apps.inventory.models import EquipmentIdentifier
from apps.inventory.serializers import (
    CategorySummarySerializer,
    UserSummarySerializer,
    format_timestamp,
)
from config.api_errors import ApiError
from config.serializers import StrictSerializer


def _active_asset_code(equipment):
    prefetched = getattr(equipment, "active_identifiers", None)
    if prefetched is not None:
        for identifier in prefetched:
            if getattr(identifier, "identifier_type", None) == IDENTIFIER_ASSET_CODE:
                return identifier.value
    return (
        EquipmentIdentifier.objects.filter(
            equipment=equipment, identifier_type=IDENTIFIER_ASSET_CODE,
            status=IDENTIFIER_ACTIVE).values_list("value", flat=True).first()
    )


class EquipmentSummarySerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    asset_code = serializers.SerializerMethodField()
    state = serializers.CharField(read_only=True)
    category = CategorySummarySerializer(read_only=True)

    def get_asset_code(self, equipment):
        return _active_asset_code(equipment)


class BorrowingLineSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    equipment = EquipmentSummarySerializer(read_only=True)
    status = serializers.CharField(read_only=True)
    requested_at = serializers.SerializerMethodField()
    reserved_at = serializers.SerializerMethodField()
    reserved_until = serializers.SerializerMethodField()
    picked_up_at = serializers.SerializerMethodField()
    due_at = serializers.SerializerMethodField()
    released_by = serializers.SerializerMethodField()
    loan_id = serializers.IntegerField(read_only=True, allow_null=True)
    closed_at = serializers.SerializerMethodField()
    close_reason = serializers.CharField(read_only=True, allow_null=True)
    return_field = serializers.SerializerMethodField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "return_field" in self.fields:
            self.fields["return"] = self.fields.pop("return_field")

    def get_requested_at(self, line):
        return format_timestamp(line.requested_at)

    def get_reserved_at(self, line):
        return format_timestamp(line.reserved_at)

    def get_reserved_until(self, line):
        return format_timestamp(line.reserved_until)

    def get_picked_up_at(self, line):
        return format_timestamp(line.picked_up_at)

    def get_due_at(self, line):
        return format_timestamp(line.due_at)

    def get_released_by(self, line):
        if line.released_by_id is None:
            return None
        return UserSummarySerializer(line.released_by).data

    def get_closed_at(self, line):
        return format_timestamp(line.closed_at)

    def get_return_field(self, line):
        # Return summaries arrive with M4; for now no return details exist.
        return None


class LoanSummarySerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    status = serializers.CharField(read_only=True)
    opened_at = serializers.SerializerMethodField()
    closed_at = serializers.SerializerMethodField()

    def get_opened_at(self, loan):
        return format_timestamp(loan.opened_at)

    def get_closed_at(self, loan):
        return format_timestamp(loan.closed_at)


class BorrowingRequestSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    status = serializers.CharField(read_only=True)
    requester = UserSummarySerializer(read_only=True)
    submitted_at = serializers.SerializerMethodField()
    decided_by = serializers.SerializerMethodField()
    decided_at = serializers.SerializerMethodField()
    decision_note = serializers.CharField(read_only=True, allow_null=True)
    cancelled_by = serializers.SerializerMethodField()
    cancelled_at = serializers.SerializerMethodField()
    cancellation_reason = serializers.CharField(read_only=True, allow_null=True)
    closed_at = serializers.SerializerMethodField()
    lines = serializers.SerializerMethodField()
    loan = serializers.SerializerMethodField()

    def get_submitted_at(self, request):
        return format_timestamp(request.submitted_at)

    def get_decided_by(self, request):
        if request.decided_by_id is None:
            return None
        return UserSummarySerializer(request.decided_by).data

    def get_decided_at(self, request):
        return format_timestamp(request.decided_at)

    def get_cancelled_by(self, request):
        if request.cancelled_by_id is None:
            return None
        return UserSummarySerializer(request.cancelled_by).data

    def get_cancelled_at(self, request):
        return format_timestamp(request.cancelled_at)

    def get_closed_at(self, request):
        return format_timestamp(request.closed_at)

    def get_lines(self, request):
        lines = sorted(request.lines.all(), key=lambda line: line.id)
        return BorrowingLineSerializer(lines, many=True).data

    def get_loan(self, request):
        loan = getattr(request, "loan", None)
        if loan is None:
            return None
        return LoanSummarySerializer(loan).data


class LoanSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    request_id = serializers.IntegerField(read_only=True)
    status = serializers.CharField(read_only=True)
    opened_at = serializers.SerializerMethodField()
    closed_at = serializers.SerializerMethodField()
    borrower = serializers.SerializerMethodField()
    overdue = serializers.SerializerMethodField()
    days_overdue = serializers.SerializerMethodField()
    lines = serializers.SerializerMethodField()

    def _now(self):
        return self.context.get("now") or timezone.now()

    def _open_lines(self, loan):
        lines = sorted(loan.lines.all(), key=lambda line: line.id)
        return [line for line in lines if line.closed_at is None]

    def get_opened_at(self, loan):
        return format_timestamp(loan.opened_at)

    def get_closed_at(self, loan):
        return format_timestamp(loan.closed_at)

    def get_borrower(self, loan):
        return UserSummarySerializer(loan.request.requester).data

    def get_overdue(self, loan):
        now = self._now()
        return any(
            line.due_at is not None and line.due_at < now
            for line in self._open_lines(loan)
        )

    def get_days_overdue(self, loan):
        now = self._now()
        days = 0
        for line in self._open_lines(loan):
            if line.due_at is not None and line.due_at < now:
                days = max(days, int((now - line.due_at).total_seconds() // 86400))
        return days

    def get_lines(self, loan):
        lines = sorted(loan.lines.all(), key=lambda line: line.id)
        return BorrowingLineSerializer(lines, many=True).data


class OverdueOverrideSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    borrower = UserSummarySerializer(read_only=True)
    granted_by = UserSummarySerializer(read_only=True)
    reason = serializers.CharField(read_only=True)
    granted_at = serializers.SerializerMethodField()
    expires_at = serializers.SerializerMethodField()
    revoked_at = serializers.SerializerMethodField()
    revoked_by = serializers.SerializerMethodField()
    active = serializers.SerializerMethodField()

    def _now(self):
        return self.context.get("now") or timezone.now()

    def get_granted_at(self, override):
        return format_timestamp(override.granted_at)

    def get_expires_at(self, override):
        return format_timestamp(override.expires_at)

    def get_revoked_at(self, override):
        return format_timestamp(override.revoked_at)

    def get_revoked_by(self, override):
        if override.revoked_by_id is None:
            return None
        return UserSummarySerializer(override.revoked_by).data

    def get_active(self, override):
        now = self._now()
        if override.revoked_at is not None:
            return False
        if override.expires_at is not None and override.expires_at <= now:
            return False
        return True


# ---------------------------------------------------------------------------
# Request input serializers
# ---------------------------------------------------------------------------

class SubmissionLineSerializer(StrictSerializer):
    equipment_id = serializers.IntegerField(min_value=1)


class BorrowingRequestCreateSerializer(StrictSerializer):
    lines = SubmissionLineSerializer(many=True, allow_empty=False)

    def validate_lines(self, value):
        if len(value) > C.MAX_ACTIVE_LOANS:
            # Service enforces the exact quota with account context; reject absurd input early.
            raise serializers.ValidationError(
                {"lines": serializers.ErrorDetail(
                    "At most three lines may be requested at once.", code="MAX_LINES")})
        return value


class ReasonSerializer(StrictSerializer):
    reason = serializers.CharField(max_length=1000, allow_blank=False, trim_whitespace=True)


class ApproveSerializer(StrictSerializer):
    note = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, allow_null=True, default=None)


class DueAtField(serializers.DateTimeField):
    def to_internal_value(self, value):
        try:
            return super().to_internal_value(value)
        except serializers.ValidationError:
            raise ApiError(
                code="INVALID_DUE_DATE",
                message="Due date is invalid.",
                details=[{"field": self.field_name, "code": "INVALID_DUE_DATE",
                          "message": "Due date must be an ISO 8601 timestamp."}],
                status_code=400,
            )


class PickupLineSerializer(StrictSerializer):
    line_id = serializers.IntegerField(min_value=1)
    due_at = DueAtField(required=False, allow_null=True, default=None)


class PickupSerializer(StrictSerializer):
    lines = PickupLineSerializer(many=True, allow_empty=False)
    identity_confirmed = serializers.BooleanField(required=False, default=False)
    physical_items_confirmed = serializers.BooleanField(required=False, default=False)
    note = serializers.CharField(
        max_length=500, required=False, allow_blank=True, allow_null=True, default=None)


class OverdueOverrideCreateSerializer(StrictSerializer):
    reason = serializers.CharField(max_length=1000, allow_blank=False, trim_whitespace=True)
    expires_at = serializers.DateTimeField(required=False, allow_null=True, default=None)


class OverdueOverrideRevokeSerializer(StrictSerializer):
    reason = serializers.CharField(max_length=1000, allow_blank=False, trim_whitespace=True)
