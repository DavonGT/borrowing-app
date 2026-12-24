"""Service layer for borrowing requests, approval, reservation, pickup, and loans.

All custody changes run in a transaction, lock rows in the approved order
(requester account -> request -> equipment ascending id -> line -> loan), and write audit
events in the same transaction (DATA_MODEL.md §5.3, API_SPECIFICATION.md §11).
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone as dt_timezone

from django.db import OperationalError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.authorization import has_capability, is_active_account
from apps.accounts.constants import (
    ROLE_ADMIN,
    ROLE_STAFF,
    STAFF_PERMISSION_CODES,
)
from apps.accounts.models import Account
from apps.audit.services import create_event
from apps.borrowing import constants as C
from apps.borrowing.models import (
    BorrowingLine,
    BorrowingRequest,
    Loan,
    OverdueOverride,
)
from apps.inventory import services as inventory_services
from apps.inventory.constants import (
    IDENTIFIER_ACTIVE,
    IDENTIFIER_ASSET_CODE,
    SOURCE_PICKUP,
    SOURCE_REQUEST_APPROVAL,
    SOURCE_RESERVATION_EXPIRY,
    SOURCE_STAFF_CANCELLATION,
    STATE_ARCHIVED,
    STATE_AVAILABLE,
    STATE_BORROWED,
    STATE_RESERVED,
)
from apps.inventory.models import Equipment, EquipmentIdentifier
from config.api_errors import ApiError

_OPERATIONAL_PERMISSIONS = (
    "APPROVE_REQUEST", "PROCESS_PICKUP", "PROCESS_RETURN", "RESOLVE_MAINTENANCE",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _validation_error(field, code, message):
    return ApiError(
        code="VALIDATION_ERROR",
        message="Request validation failed.",
        details=[{"field": field, "code": code, "message": message}],
        status_code=400,
    )


def _require_active(actor):
    if not is_active_account(actor):
        raise ApiError(
            code="AUTHENTICATION_REQUIRED", message="Authentication is required.", status_code=401)
    return actor


def _require_capability(actor, capability):
    _require_active(actor)
    if not has_capability(actor, capability):
        raise ApiError(
            code="PERMISSION_DENIED",
            message="You do not have permission to perform this action.",
            details=[{
                "field": None,
                "code": "MISSING_PERMISSION",
                "message": f"{capability} is required.",
                "meta": {"required_permission": capability},
            }],
            status_code=403,
        )


def _require_admin(actor):
    _require_active(actor)
    if actor.role != ROLE_ADMIN:
        raise ApiError(
            code="ADMIN_REQUIRED",
            message="Administrator access is required.",
            status_code=403,
        )


def _clean_required_text(value, field, max_length=None):
    if not isinstance(value, str) or not value.strip():
        raise _validation_error(field, "REQUIRED", "This field is required.")
    cleaned = value.strip()
    if max_length is not None and len(cleaned) > max_length:
        raise _validation_error(
            "reason" if field == "reason" else field, "MAX_LENGTH",
            f"Ensure this field has no more than {max_length} characters.")
    return cleaned


def _clean_optional_text(value, field, max_length=None):
    if value is None:
        return None
    if not isinstance(value, str):
        raise _validation_error(field, "INVALID", "Expected a string.")
    cleaned = value.strip()
    if max_length is not None and len(cleaned) > max_length:
        raise _validation_error(
            field, "MAX_LENGTH", f"Ensure this field has no more than {max_length} characters.")
    return cleaned or None


def _is_retryable_db_error(exc):
    text = str(exc).lower()
    return any(marker in text for marker in (
        "deadlock", "could not serialize", "serialization failure", "database is locked",
        "could not obtain lock",
    ))


def _service_unavailable():
    return ApiError(
        code="SERVICE_UNAVAILABLE",
        message="Service is temporarily unavailable.",
        status_code=503,
        headers={"Retry-After": "1"},
    )


def _run_with_retry(fn, attempts=4):
    for attempt in range(attempts):
        try:
            with transaction.atomic():
                return fn()
        except OperationalError as exc:
            if not _is_retryable_db_error(exc):
                raise
            if attempt == attempts - 1:
                raise _service_unavailable() from exc
            time.sleep(0.01 * (attempt + 1))


def _asset_code_for(equipment):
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


def _equipment_meta(equipment):
    return {
        "equipment_id": equipment.id,
        "asset_code": _asset_code_for(equipment),
        "current_state": equipment.state,
    }


def _iso(value):
    if value is None:
        return None
    return value.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _conflict(code, message, details):
    return ApiError(code=code, message=message, details=details, status_code=409)


def _detail(field, code, message, meta=None):
    detail = {"field": field, "code": code, "message": message}
    if meta is not None:
        detail["meta"] = meta
    return detail


def _forbidden(code, message):
    return ApiError(code=code, message=message, status_code=403)


def _open_lines_for(borrower_id):
    return BorrowingLine.objects.filter(
        request__requester_id=borrower_id, closed_at__isnull=True,
        status__in=C.OPEN_LINE_STATUSES,
    )


def _active_override(borrower_id, now):
    return (
        OverdueOverride.objects.filter(borrower_id=borrower_id, revoked_at__isnull=True)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .select_related("borrower", "granted_by", "revoked_by")
        .order_by("-granted_at", "-id")
        .first()
    )


def _overdue_lines(borrower_id, now):
    return list(
        BorrowingLine.objects.filter(
            request__requester_id=borrower_id,
            closed_at__isnull=True,
            status__in=C.OPEN_LINE_STATUSES,
            due_at__isnull=False,
            due_at__lt=now,
        ).select_related("request", "equipment").order_by("due_at", "id")
    )


def _check_overdue_block(borrower_id, now):
    overdue = _overdue_lines(borrower_id, now)
    if overdue and _active_override(borrower_id, now) is None:
        line = overdue[0]
        raise _conflict(
            "OVERDUE_BLOCK",
            "Borrower has an overdue item and no active overdue override.",
            [_detail(
                None, "OVERDUE_BLOCK",
                "Borrower has an overdue item that must be resolved before borrowing.",
                {"loan_id": line.loan_id, "line_id": line.id,
                 "due_at": _iso(line.due_at)},
            )],
        )


def _check_quota(borrower_id, *, adding=0, now=None):
    count = _open_lines_for(borrower_id).count()
    if count + adding > C.MAX_ACTIVE_LOANS:
        raise _conflict(
            "QUOTA_EXCEEDED",
            "The request would exceed the three-active-loan quota.",
            [_detail(
                None, "QUOTA_EXCEEDED",
                f"Borrower already has {count} open borrowing line(s); "
                f"at most {C.MAX_ACTIVE_LOANS} are allowed.",
                {"active_open_lines": count, "requested_lines": adding,
                 "max_active_loans": C.MAX_ACTIVE_LOANS},
            )],
        )


def _get_request_locked(request_id):
    try:
        return BorrowingRequest.objects.select_for_update().select_related(
            "requester", "decided_by", "cancelled_by").get(pk=request_id)
    except BorrowingRequest.DoesNotExist:
        raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)


def _lock_equipment(equipment_ids):
    return {
        equipment.id: equipment
        for equipment in Equipment.objects.select_for_update()
        .select_related("category").filter(pk__in=sorted(set(equipment_ids))).order_by("id")
    }


def _lock_lines_for_request(request_id):
    lines = list(
        BorrowingLine.objects.select_for_update()
        .filter(request_id=request_id)
        .select_related("equipment__category", "released_by", "loan")
        .order_by("id")
    )
    for line in lines:
        # Attach active identifiers for serializer calls after transaction.
        line.equipment.active_identifiers = list(
            EquipmentIdentifier.objects.filter(
                equipment=line.equipment, status=IDENTIFIER_ACTIVE)
        )
    return lines


def _request_audit_values(request):
    return {
        "request_id": request.id,
        "requester_id": request.requester_id,
        "status": request.status,
        "submitted_at": _iso(request.submitted_at),
        "decided_by_id": request.decided_by_id,
        "decided_at": _iso(request.decided_at),
        "decision_note": request.decision_note,
        "cancelled_by_id": request.cancelled_by_id,
        "cancelled_at": _iso(request.cancelled_at),
        "cancellation_reason": request.cancellation_reason,
        "closed_at": _iso(request.closed_at),
    }


def _line_audit_values(line):
    return {
        "line_id": line.id,
        "equipment_id": line.equipment_id,
        "status": line.status,
        "reserved_at": _iso(line.reserved_at),
        "reserved_until": _iso(line.reserved_until),
        "picked_up_at": _iso(line.picked_up_at),
        "due_at": _iso(line.due_at),
        "released_by_id": line.released_by_id,
        "loan_id": line.loan_id,
        "closed_at": _iso(line.closed_at),
        "close_reason": line.close_reason,
    }


def _request_conflict_not_pending(request, code="REQUEST_NOT_PENDING"):
    return _conflict(
        code,
        f"Request is not in a state that allows this action (current: {request.status}).",
        [_detail(
            None, code, f"Request status is {request.status}.",
            {"request_id": request.id, "current_request_status": request.status},
        )],
    )


def _open_line_conflict(existing_lines, equipment_by_id, field_prefix=None, index_by_equipment=None):
    details = []
    for line in existing_lines:
        equipment = equipment_by_id.get(line.equipment_id) or line.equipment
        index = (index_by_equipment or {}).get(line.equipment_id)
        field = f"lines[{index}].equipment_id" if index is not None else field_prefix
        details.append(_detail(
            field,
            "EQUIPMENT_ALREADY_IN_ACTIVE_REQUEST",
            f"Item {_asset_code_for(equipment)} already has an open borrowing line.",
            {
                "equipment_id": equipment.id,
                "asset_code": _asset_code_for(equipment),
                "current_state": equipment.state,
                "request_id": line.request_id,
                "line_id": line.id,
                "line_status": line.status,
            },
        ))
    return details


# ---------------------------------------------------------------------------
# Eligibility
# ---------------------------------------------------------------------------

def get_eligibility(borrower, now=None):
    _require_active(borrower)
    now = now or timezone.now()
    active_count = _open_lines_for(borrower.id).count()
    overdue = _overdue_lines(borrower.id, now)
    override = _active_override(borrower.id, now)
    reasons = []
    if overdue and override is None:
        first = overdue[0]
        reasons.append({
            "code": "OVERDUE_LOAN",
            "message": "Resolve the overdue item or obtain an administrator override.",
            "loan_id": first.loan_id,
            "due_at": first.due_at,
        })
    if active_count >= C.MAX_ACTIVE_LOANS:
        reasons.append({
            "code": "QUOTA_REACHED",
            "message": f"You already have {active_count} open borrowing lines.",
            "loan_id": None,
            "due_at": None,
        })
    return {
        "can_submit_request": not reasons,
        "active_loan_count": active_count,
        "max_active_loans": C.MAX_ACTIVE_LOANS,
        "overdue_loan_count": len(overdue),
        "blocking_reasons": reasons,
        "active_overdue_override": override,
        "checked_at": now,
    }


# ---------------------------------------------------------------------------
# Submission and requester cancellation
# ---------------------------------------------------------------------------

def submit_request(actor, equipment_ids, *, correlation_id=None, now=None):
    _require_active(actor)
    if not isinstance(equipment_ids, list) or not equipment_ids:
        raise _validation_error("lines", "REQUIRED", "At least one equipment line is required.")
    cleaned_ids = []
    seen = set()
    for index, raw_id in enumerate(equipment_ids):
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id < 1:
            raise _validation_error(
                f"lines[{index}].equipment_id", "INVALID", "Equipment ID must be a positive integer.")
        if raw_id in seen:
            raise _validation_error(
                f"lines[{index}].equipment_id", "DUPLICATE_ITEM",
                f"Item {raw_id} appears more than once.")
        seen.add(raw_id)
        cleaned_ids.append(raw_id)
    now = now or timezone.now()

    def txn():
        # Serialize quota/overdue decisions per borrower.
        Account.objects.select_for_update().get(pk=actor.pk)
        _check_overdue_block(actor.id, now)
        _check_quota(actor.id, adding=len(cleaned_ids))
        equipment_by_id = _lock_equipment(cleaned_ids)
        for index, equipment_id in enumerate(cleaned_ids):
            if equipment_id not in equipment_by_id:
                raise _validation_error(
                    f"lines[{index}].equipment_id", "INVALID_EQUIPMENT",
                    "Equipment does not exist.")
        existing = list(
            BorrowingLine.objects.filter(
                equipment_id__in=cleaned_ids, closed_at__isnull=True)
            .select_related("equipment", "request").order_by("id")
        )
        if existing:
            index_by_equipment = {eid: index for index, eid in enumerate(cleaned_ids)}
            raise _conflict(
                "EQUIPMENT_ALREADY_IN_ACTIVE_REQUEST",
                "One or more items already have an open borrowing line.",
                _open_line_conflict(existing, equipment_by_id,
                                    index_by_equipment=index_by_equipment),
            )
        unavailable = []
        for index, equipment_id in enumerate(cleaned_ids):
            equipment = equipment_by_id[equipment_id]
            if equipment.state == STATE_ARCHIVED:
                unavailable.append((index, equipment, "ITEM_ARCHIVED"))
            elif equipment.state != STATE_AVAILABLE:
                unavailable.append((index, equipment, "EQUIPMENT_NOT_AVAILABLE"))
        if unavailable:
            first_code = unavailable[0][2]
            details = [
                _detail(
                    f"lines[{index}].equipment_id", code,
                    f"Item {_asset_code_for(equipment)} is currently {equipment.state}.",
                    _equipment_meta(equipment),
                )
                for index, equipment, code in unavailable
            ]
            raise _conflict(
                first_code,
                "One or more items are not available for borrowing.",
                details,
            )
        request = BorrowingRequest.objects.create(
            requester=actor,
            status=C.REQUEST_PENDING,
            submitted_at=now,
            created_at=now,
        )
        lines = []
        for equipment_id in cleaned_ids:
            lines.append(BorrowingLine.objects.create(
                request=request,
                equipment_id=equipment_id,
                status=C.LINE_PENDING,
                requested_at=now,
                created_at=now,
            ))
        create_event(
            action="REQUEST_SUBMITTED",
            target_type="BORROWING_REQUEST",
            target_id=request.id,
            actor=actor,
            after_values={
                **_request_audit_values(request),
                "lines": [_line_audit_values(line) for line in lines],
            },
            request_correlation_id=correlation_id,
            occurred_at=now,
        )
        return request

    request = _run_with_retry(txn)
    return BorrowingRequest.objects.select_related(
        "requester", "decided_by", "cancelled_by").prefetch_related("lines").get(pk=request.pk)


def cancel_request(actor, borrowing_request_id, *, reason, correlation_id=None, now=None):
    _require_active(actor)
    clean_reason = _clean_required_text(reason, "reason", max_length=1000)
    now = now or timezone.now()

    def txn():
        request = _get_request_locked(borrowing_request_id)
        if request.requester_id != actor.id:
            if actor.role in (ROLE_STAFF, ROLE_ADMIN):
                raise _forbidden("PERMISSION_DENIED",
                                 "Only the requester may cancel this request.")
            raise _forbidden("OBJECT_ACCESS_DENIED",
                             "You do not have access to this record.")
        if request.status != C.REQUEST_PENDING:
            raise _request_conflict_not_pending(request)
        before = _request_audit_values(request)
        lines = _lock_lines_for_request(request.id)
        for line in lines:
            if line.status == C.LINE_PENDING:
                line.status = C.LINE_CANCELLED
                line.close_reason = C.CLOSE_CANCELLED
                line.closed_at = now
                line.save(update_fields=["status", "close_reason", "closed_at", "updated_at"])
        request.status = C.REQUEST_CANCELLED
        request.cancelled_by = actor
        request.cancelled_at = now
        request.cancellation_reason = clean_reason
        request.closed_at = now
        request.save(update_fields=[
            "status", "cancelled_by", "cancelled_at", "cancellation_reason",
            "closed_at", "updated_at"])
        create_event(
            action="REQUEST_CANCELLED",
            target_type="BORROWING_REQUEST",
            target_id=request.id,
            actor=actor,
            before_values=before,
            after_values=_request_audit_values(request),
            reason=clean_reason,
            request_correlation_id=correlation_id,
            occurred_at=now,
        )
        return request

    request = _run_with_retry(txn)
    return BorrowingRequest.objects.select_related(
        "requester", "decided_by", "cancelled_by").prefetch_related("lines").get(pk=request.pk)


# ---------------------------------------------------------------------------
# Staff decisions and reservation cancellation
# ---------------------------------------------------------------------------

def approve_request(actor, borrowing_request_id, *, note=None, correlation_id=None, now=None):
    _require_capability(actor, "APPROVE_REQUEST")
    clean_note = _clean_optional_text(note, "note", max_length=1000)
    now = now or timezone.now()

    def txn():
        basic = BorrowingRequest.objects.filter(pk=borrowing_request_id).values(
            "requester_id").first()
        if basic is None:
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        Account.objects.select_for_update().get(pk=basic["requester_id"])
        request = _get_request_locked(borrowing_request_id)
        if request.requester_id == actor.id:
            raise _forbidden("SELF_APPROVAL_FORBIDDEN",
                             "You cannot approve your own request.")
        if request.status != C.REQUEST_PENDING:
            raise _request_conflict_not_pending(request)
        # Lines are stable under the request lock; lock equipment in ascending ID order first.
        equipment_ids = list(
            BorrowingLine.objects.filter(request_id=request.id)
            .values_list("equipment_id", flat=True))
        equipment_by_id = _lock_equipment(equipment_ids)
        lines = _lock_lines_for_request(request.id)
        if not lines:
            raise _conflict(
                "EQUIPMENT_NOT_AVAILABLE", "Request has no lines.",
                [_detail(None, "NO_LINES", "Request has no borrowing lines.")])
        _check_overdue_block(request.requester_id, now)
        _check_quota(request.requester_id)
        index_by_equipment = {
            line.equipment_id: index for index, line in enumerate(lines)}
        other_open = list(
            BorrowingLine.objects.filter(
                equipment_id__in=equipment_ids, closed_at__isnull=True)
            .exclude(request_id=request.id)
            .select_related("equipment", "request").order_by("id")
        )
        if other_open:
            raise _conflict(
                "EQUIPMENT_ALREADY_IN_ACTIVE_REQUEST",
                "One or more items already have another open borrowing line.",
                _open_line_conflict(other_open, equipment_by_id,
                                    index_by_equipment=index_by_equipment),
            )
        unavailable = []
        for index, line in enumerate(lines):
            equipment = equipment_by_id.get(line.equipment_id)
            if equipment is None or equipment.state != STATE_AVAILABLE:
                equipment = equipment or Equipment.objects.get(pk=line.equipment_id)
                code = "ITEM_ARCHIVED" if equipment.state == STATE_ARCHIVED else "EQUIPMENT_NOT_AVAILABLE"
                unavailable.append((index, equipment, code))
        if unavailable:
            code = unavailable[0][2]
            raise _conflict(
                code,
                "One or more items are no longer available. Nothing was reserved.",
                [
                    _detail(
                        f"lines[{index}].equipment_id", item_code,
                        f"Item {_asset_code_for(equipment)} is currently {equipment.state}.",
                        _equipment_meta(equipment),
                    )
                    for index, equipment, item_code in unavailable
                ],
            )
        before = _request_audit_values(request)
        request.status = C.REQUEST_APPROVED
        request.decided_by = actor
        request.decided_at = now
        request.decision_note = clean_note
        request.save(update_fields=[
            "status", "decided_by", "decided_at", "decision_note", "updated_at"])
        reserved_until = now + timedelta(hours=C.RESERVATION_HOURS)
        for line in lines:
            if line.status != C.LINE_PENDING:
                raise ApiError(
                    code="CONCURRENT_MODIFICATION",
                    message="The request lines changed while processing. Refresh and try again.",
                    details=[_detail(
                        None, "STALE_LINE_STATE",
                        f"Line {line.id} is {line.status}.",
                        {"line_id": line.id, "current_line_status": line.status},
                    )],
                    status_code=409,
                )
            line.status = C.LINE_RESERVED
            line.reserved_at = now
            line.reserved_until = reserved_until
            line.save(update_fields=[
                "status", "reserved_at", "reserved_until", "updated_at"])
            equipment = equipment_by_id[line.equipment_id]
            inventory_services._apply_transition_locked(
                equipment,
                to_state=STATE_RESERVED,
                actor=actor,
                source_type=SOURCE_REQUEST_APPROVAL,
                source_id=request.id,
                occurred_at=now,
            )
        create_event(
            action="REQUEST_APPROVED",
            target_type="BORROWING_REQUEST",
            target_id=request.id,
            actor=actor,
            before_values=before,
            after_values={
                **_request_audit_values(request),
                "lines": [_line_audit_values(line) for line in lines],
            },
            reason=clean_note,
            request_correlation_id=correlation_id,
            occurred_at=now,
        )
        return request

    request = _run_with_retry(txn)
    return BorrowingRequest.objects.select_related(
        "requester", "decided_by", "cancelled_by").prefetch_related("lines").get(pk=request.pk)


def reject_request(actor, borrowing_request_id, *, reason, correlation_id=None, now=None):
    _require_capability(actor, "APPROVE_REQUEST")
    clean_reason = _clean_required_text(reason, "reason", max_length=1000)
    now = now or timezone.now()

    def txn():
        request = _get_request_locked(borrowing_request_id)
        if request.requester_id == actor.id:
            raise _forbidden("SELF_REJECTION_FORBIDDEN",
                             "You cannot reject your own request.")
        if request.status != C.REQUEST_PENDING:
            raise _request_conflict_not_pending(request)
        before = _request_audit_values(request)
        lines = _lock_lines_for_request(request.id)
        for line in lines:
            if line.status == C.LINE_PENDING:
                line.status = C.LINE_CANCELLED
                line.close_reason = C.CLOSE_REJECTED
                line.closed_at = now
                line.save(update_fields=["status", "close_reason", "closed_at", "updated_at"])
        request.status = C.REQUEST_REJECTED
        request.decided_by = actor
        request.decided_at = now
        request.decision_note = clean_reason
        request.closed_at = now
        request.save(update_fields=[
            "status", "decided_by", "decided_at", "decision_note", "closed_at", "updated_at"])
        create_event(
            action="REQUEST_REJECTED",
            target_type="BORROWING_REQUEST",
            target_id=request.id,
            actor=actor,
            before_values=before,
            after_values={
                **_request_audit_values(request),
                "lines": [_line_audit_values(line) for line in lines],
            },
            reason=clean_reason,
            request_correlation_id=correlation_id,
            occurred_at=now,
        )
        return request

    request = _run_with_retry(txn)
    return BorrowingRequest.objects.select_related(
        "requester", "decided_by", "cancelled_by").prefetch_related("lines").get(pk=request.pk)


def cancel_reservation(actor, borrowing_request_id, *, reason, correlation_id=None, now=None):
    _require_capability(actor, "APPROVE_REQUEST")
    clean_reason = _clean_required_text(reason, "reason", max_length=1000)
    now = now or timezone.now()

    def txn():
        request = _get_request_locked(borrowing_request_id)
        if request.status != C.REQUEST_APPROVED:
            raise _request_conflict_not_pending(request, code="REQUEST_NOT_CANCELLABLE")
        equipment_ids = list(
            BorrowingLine.objects.filter(request_id=request.id)
            .values_list("equipment_id", flat=True))
        equipment_by_id = _lock_equipment(equipment_ids)
        lines = _lock_lines_for_request(request.id)
        if any(line.status == C.LINE_ON_LOAN for line in lines):
            raise _conflict(
                "REQUEST_NOT_CANCELLABLE",
                "A picked-up line cannot be cancelled; process a return or loss instead.",
                [_detail(
                    None, "LINE_ALREADY_PICKED_UP",
                    "A line has already been picked up.",
                    {"request_id": request.id, "current_request_status": request.status},
                )],
            )
        reserved = [line for line in lines if line.status == C.LINE_RESERVED]
        if not reserved:
            raise _conflict(
                "LINE_NOT_RESERVED", "No cancellable reserved line remains.",
                [_detail(
                    None, "LINE_NOT_RESERVED", "No line is in RESERVED status.",
                    {"request_id": request.id, "request_line_statuses":
                     [line.status for line in lines]},
                )],
            )
        before = _request_audit_values(request)
        for line in reserved:
            equipment = equipment_by_id[line.equipment_id]
            inventory_services._apply_transition_locked(
                equipment,
                to_state=STATE_AVAILABLE,
                actor=actor,
                source_type=SOURCE_STAFF_CANCELLATION,
                source_id=request.id,
                reason=clean_reason,
                occurred_at=now,
            )
            line.status = C.LINE_CANCELLED
            line.close_reason = C.CLOSE_CANCELLED
            line.closed_at = now
            line.save(update_fields=["status", "close_reason", "closed_at", "updated_at"])
        request.status = C.REQUEST_CANCELLED
        request.cancelled_by = actor
        request.cancelled_at = now
        request.cancellation_reason = clean_reason
        request.closed_at = now
        request.save(update_fields=[
            "status", "cancelled_by", "cancelled_at", "cancellation_reason",
            "closed_at", "updated_at"])
        create_event(
            action="REQUEST_CANCELLED",
            target_type="BORROWING_REQUEST",
            target_id=request.id,
            actor=actor,
            before_values=before,
            after_values={
                **_request_audit_values(request),
                "lines": [_line_audit_values(line) for line in lines],
            },
            reason=clean_reason,
            request_correlation_id=correlation_id,
            occurred_at=now,
        )
        return request

    request = _run_with_retry(txn)
    return BorrowingRequest.objects.select_related(
        "requester", "decided_by", "cancelled_by").prefetch_related("lines").get(pk=request.pk)


# ---------------------------------------------------------------------------
# Pickup
# ---------------------------------------------------------------------------

def pickup_request(actor, borrowing_request_id, *, lines, identity_confirmed,
                   physical_items_confirmed, note=None, correlation_id=None, now=None):
    _require_capability(actor, "PROCESS_PICKUP")
    confirmations_ok = identity_confirmed is True and physical_items_confirmed is True
    if not confirmations_ok:
        details = []
        if identity_confirmed is not True:
            details.append(_detail(
                "identity_confirmed", "CONFIRMATION_REQUIRED",
                "Identity confirmation is required."))
        if physical_items_confirmed is not True:
            details.append(_detail(
                "physical_items_confirmed", "CONFIRMATION_REQUIRED",
                "Physical item confirmation is required."))
        raise ApiError(
            code="CONFIRMATION_REQUIRED",
            message="Identity and physical-item confirmations are required.",
            details=details,
            status_code=400,
        )
    clean_note = _clean_optional_text(note, "note", max_length=500)
    if not isinstance(lines, list) or not lines:
        raise ApiError(
            code="INVALID_DUE_DATE",
            message="A due date is required for every reserved line.",
            details=[_detail("lines", "REQUIRED", "At least one line entry is required.")],
            status_code=400,
        )
    submitted = {}
    for index, item in enumerate(lines):
        if not isinstance(item, dict):
            raise _validation_error(f"lines[{index}]", "INVALID", "Expected an object.")
        line_id = item.get("line_id")
        if isinstance(line_id, bool) or not isinstance(line_id, int) or line_id < 1:
            raise _validation_error(
                f"lines[{index}].line_id", "INVALID", "Line ID must be a positive integer.")
        if line_id in submitted:
            raise _validation_error(
                f"lines[{index}].line_id", "DUPLICATE_LINE",
                f"Line {line_id} appears more than once.")
        submitted[line_id] = item.get("due_at")
    now = now or timezone.now()

    def txn():
        basic = BorrowingRequest.objects.filter(pk=borrowing_request_id).values(
            "requester_id").first()
        if basic is None:
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        Account.objects.select_for_update().get(pk=basic["requester_id"])
        request = _get_request_locked(borrowing_request_id)
        if request.requester_id == actor.id:
            raise _forbidden("SELF_PICKUP_FORBIDDEN",
                             "You cannot release items to your own request.")
        if request.status != C.REQUEST_APPROVED:
            raise _request_conflict_not_pending(request, code="REQUEST_NOT_APPROVED")
        equipment_ids = list(
            BorrowingLine.objects.filter(request_id=request.id)
            .values_list("equipment_id", flat=True))
        equipment_by_id = _lock_equipment(equipment_ids)
        request_lines = _lock_lines_for_request(request.id)
        by_id = {line.id: line for line in request_lines}
        for line_id in submitted:
            if line_id not in by_id:
                raise _validation_error(
                    "lines", "LINE_NOT_IN_REQUEST",
                    f"Line {line_id} does not belong to this request.")
        for line in request_lines:
            if line.id not in submitted:
                raise _conflict(
                    "PARTIAL_PICKUP_NOT_SUPPORTED",
                    "Every reserved line of the request must be picked up together.",
                    [_detail(
                        None, "PARTIAL_PICKUP_NOT_SUPPORTED",
                        "Partial pickup is not supported; include every reserved line.",
                        {"request_id": request.id,
                         "missing_line_ids": [l.id for l in request_lines if l.id not in submitted]},
                    )],
                )
        for index, (line_id, _due) in enumerate(submitted.items()):
            line = by_id[line_id]
            if line.status != C.LINE_RESERVED:
                equipment = equipment_by_id.get(line.equipment_id) or line.equipment
                raise _conflict(
                    "LINE_NOT_RESERVED",
                    "One or more lines are not reserved.",
                    [_detail(
                        f"lines[{index}].line_id", "LINE_NOT_RESERVED",
                        f"Line {line.id} is {line.status}.",
                        {"line_id": line.id, "current_line_status": line.status,
                         "equipment_state": equipment.state},
                    )],
                )
        expired_details = []
        for index, line in enumerate(request_lines):
            if line.reserved_until is not None and line.reserved_until <= now:
                equipment = equipment_by_id.get(line.equipment_id) or line.equipment
                expired_details.append(_detail(
                    None, "RESERVATION_EXPIRED",
                    f"Reservation for line {line.id} expired at {_iso(line.reserved_until)}.",
                    {"line_id": line.id, "reserved_until": _iso(line.reserved_until),
                     "current_equipment_state": equipment.state},
                ))
        if expired_details:
            raise _conflict(
                "RESERVATION_EXPIRED",
                "The reservation has expired and cannot be picked up.",
                expired_details,
            )
        _check_overdue_block(request.requester_id, now)
        _check_quota(request.requester_id)
        due_map = {}
        invalid_details = []
        max_due = now + timedelta(days=C.MAX_LOAN_DAYS)
        for index, line in enumerate(request_lines):
            raw_due = submitted.get(line.id)
            due_at = _parse_datetime_value(raw_due)
            if due_at is None or due_at <= now or due_at > max_due:
                invalid_details.append(_detail(
                    f"lines[{index}].due_at", "INVALID_DUE_DATE",
                    "Due date must be after pickup time and no more than 14 days later.",
                    {"line_id": line.id},
                ))
            else:
                due_map[line.id] = due_at
        if invalid_details:
            raise ApiError(
                code="INVALID_DUE_DATE",
                message="Due date is missing, not in the future, or over 14 days.",
                details=invalid_details,
                status_code=400,
            )
        bad_equipment = []
        for index, line in enumerate(request_lines):
            equipment = equipment_by_id.get(line.equipment_id)
            if equipment is None:
                equipment = Equipment.objects.get(pk=line.equipment_id)
            if equipment.state == STATE_ARCHIVED:
                bad_equipment.append((index, equipment, "ITEM_ARCHIVED"))
            elif equipment.state != STATE_RESERVED:
                bad_equipment.append((index, equipment, "EQUIPMENT_NOT_AVAILABLE"))
        if bad_equipment:
            first_code = bad_equipment[0][2]
            raise _conflict(
                first_code,
                "One or more items are not reserved.",
                [
                    _detail(
                        f"lines[{index}].equipment_id", code,
                        f"Item {_asset_code_for(equipment)} is currently {equipment.state}.",
                        _equipment_meta(equipment),
                    )
                    for index, equipment, code in bad_equipment
                ],
            )
        before = _request_audit_values(request)
        loan = Loan.objects.create(request=request, opened_at=now, created_at=now)
        picked_values = []
        for line in request_lines:
            line.status = C.LINE_ON_LOAN
            line.picked_up_at = now
            line.due_at = due_map[line.id]
            line.released_by = actor
            line.loan = loan
            line.save(update_fields=[
                "status", "picked_up_at", "due_at", "released_by", "loan", "updated_at"])
            equipment = equipment_by_id[line.equipment_id]
            inventory_services._apply_transition_locked(
                equipment,
                to_state=STATE_BORROWED,
                actor=actor,
                source_type=SOURCE_PICKUP,
                source_id=request.id,
                occurred_at=now,
            )
            picked_values.append(_line_audit_values(line))
        request.status = C.REQUEST_FULFILLED
        request.closed_at = now
        request.save(update_fields=["status", "closed_at", "updated_at"])
        create_event(
            action="PICKUP_CONFIRMED",
            target_type="BORROWING_REQUEST",
            target_id=request.id,
            actor=actor,
            after_values={
                "request_id": request.id,
                "loan_id": loan.id,
                "line_ids": [line.id for line in request_lines],
                "due_dates": {str(line.id): _iso(line.due_at) for line in request_lines},
                "identity_confirmed": True,
                "physical_items_confirmed": True,
                "note": clean_note,
            },
            request_correlation_id=correlation_id,
            occurred_at=now,
        )
        create_event(
            action="REQUEST_FULFILLED",
            target_type="BORROWING_REQUEST",
            target_id=request.id,
            actor=actor,
            before_values=before,
            after_values={
                **_request_audit_values(request),
                "loan_id": loan.id,
                "lines": picked_values,
            },
            request_correlation_id=correlation_id,
            occurred_at=now,
        )
        return request

    request = _run_with_retry(txn)
    return BorrowingRequest.objects.select_related(
        "requester", "decided_by", "cancelled_by").prefetch_related("lines").get(pk=request.pk)


def _parse_datetime_value(value):
    if isinstance(value, datetime):
        due = value
    elif isinstance(value, str) and value.strip():
        from django.utils.dateparse import parse_datetime
        try:
            due = parse_datetime(value.strip())
        except ValueError:
            return None
        if due is None:
            return None
    else:
        return None
    if timezone.is_naive(due):
        due = timezone.make_aware(due, timezone.utc)
    return due


# ---------------------------------------------------------------------------
# Overdue overrides
# ---------------------------------------------------------------------------

def grant_overdue_override(actor, borrower_id, *, reason, expires_at=None, correlation_id=None,
                           now=None):
    _require_admin(actor)
    clean_reason = _clean_required_text(reason, "reason", max_length=1000)
    now = now or timezone.now()
    if expires_at is not None:
        expires_at = _parse_datetime_value(expires_at)
        if expires_at is None or expires_at <= now:
            raise _validation_error(
                "expires_at", "INVALID", "Expiry must be later than the grant time.")

    def txn():
        try:
            borrower = Account.objects.get(pk=borrower_id)
        except (Account.DoesNotExist, TypeError, ValueError):
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        if borrower.id == actor.id:
            raise _forbidden("SELF_OVERRIDE_FORBIDDEN",
                             "You cannot grant an overdue override to yourself.")
        override = OverdueOverride.objects.create(
            borrower=borrower,
            granted_by=actor,
            reason=clean_reason,
            granted_at=now,
            expires_at=expires_at,
        )
        create_event(
            action="OVERDUE_OVERRIDE_GRANTED",
            target_type="OVERDUE_OVERRIDE",
            target_id=override.id,
            actor=actor,
            after_values=_override_audit_values(override),
            reason=clean_reason,
            request_correlation_id=correlation_id,
            occurred_at=now,
        )
        return override

    override = _run_with_retry(txn)
    return OverdueOverride.objects.select_related(
        "borrower", "granted_by", "revoked_by").get(pk=override.pk)


def revoke_overdue_override(actor, override_id, *, reason, correlation_id=None, now=None):
    _require_admin(actor)
    clean_reason = _clean_required_text(reason, "reason", max_length=1000)
    now = now or timezone.now()

    def txn():
        try:
            override = OverdueOverride.objects.select_for_update().select_related(
                "borrower", "granted_by", "revoked_by").get(pk=override_id)
        except OverdueOverride.DoesNotExist:
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        if override.revoked_at is not None:
            raise _conflict(
                "ALREADY_REVOKED", "The overdue override was already revoked.",
                [_detail(
                    None, "ALREADY_REVOKED", "This override is already revoked.",
                    {"override_id": override.id, "revoked_at": _iso(override.revoked_at)},
                )],
            )
        before = _override_audit_values(override)
        override.revoked_at = now
        override.revoked_by = actor
        override.revoke_reason = clean_reason
        override.save(update_fields=["revoked_at", "revoked_by", "revoke_reason"])
        create_event(
            action="OVERDUE_OVERRIDE_REVOKED",
            target_type="OVERDUE_OVERRIDE",
            target_id=override.id,
            actor=actor,
            before_values=before,
            after_values=_override_audit_values(override),
            reason=clean_reason,
            request_correlation_id=correlation_id,
            occurred_at=now,
        )
        return override

    override = _run_with_retry(txn)
    return OverdueOverride.objects.select_related(
        "borrower", "granted_by", "revoked_by").get(pk=override.pk)


def _override_audit_values(override):
    return {
        "override_id": override.id,
        "borrower_id": override.borrower_id,
        "granted_by_id": override.granted_by_id,
        "reason": override.reason,
        "granted_at": _iso(override.granted_at),
        "expires_at": _iso(override.expires_at),
        "revoked_at": _iso(override.revoked_at),
        "revoked_by_id": override.revoked_by_id,
        "revoke_reason": override.revoke_reason,
    }


# ---------------------------------------------------------------------------
# Scheduled expiry jobs
# ---------------------------------------------------------------------------

def expire_uncollected_reservations(*, now=None, correlation_id=None):
    """Lapse uncollected RESERVED lines past their 48-hour deadline. Idempotent."""
    now = now or timezone.now()
    candidate_ids = list(
        BorrowingLine.objects.filter(
            status=C.LINE_RESERVED, reserved_until__lte=now,
            request__status=C.REQUEST_APPROVED,
        ).values_list("request_id", flat=True).distinct().order_by("request_id")
    )
    expired_lines = 0
    expired_requests = 0
    for request_id in candidate_ids:
        def txn(request_id=request_id):
            nonlocal expired_lines, expired_requests
            request = BorrowingRequest.objects.select_for_update().filter(pk=request_id).first()
            if request is None or request.status != C.REQUEST_APPROVED:
                return
            equipment_ids = list(
                BorrowingLine.objects.filter(request_id=request.id)
                .values_list("equipment_id", flat=True))
            equipment_by_id = _lock_equipment(equipment_ids)
            lines = _lock_lines_for_request(request.id)
            due_lines = [
                line for line in lines
                if line.status == C.LINE_RESERVED
                and line.reserved_until is not None
                and line.reserved_until <= now
            ]
            if not due_lines:
                return
            for line in due_lines:
                equipment = equipment_by_id.get(line.equipment_id)
                if equipment is None:
                    equipment = Equipment.objects.get(pk=line.equipment_id)
                if equipment.state == STATE_RESERVED:
                    inventory_services._apply_transition_locked(
                        equipment,
                        to_state=STATE_AVAILABLE,
                        actor=None,
                        source_type=SOURCE_RESERVATION_EXPIRY,
                        source_id=request.id,
                        occurred_at=now,
                    )
                line.status = C.LINE_EXPIRED
                line.close_reason = C.CLOSE_EXPIRED
                line.closed_at = now
                line.save(update_fields=["status", "close_reason", "closed_at", "updated_at"])
                expired_lines += 1
                create_event(
                    action="RESERVATION_EXPIRED",
                    target_type="BORROWING_REQUEST",
                    target_id=request.id,
                    actor=None,
                    actor_role_snapshot="SYSTEM",
                    after_values={
                        "request_id": request.id,
                        **_line_audit_values(line),
                        "equipment_state": equipment.state,
                    },
                    request_correlation_id=correlation_id,
                    occurred_at=now,
                )
            remaining = BorrowingLine.objects.filter(request_id=request.id).exclude(
                status__in=C.CLOSED_LINE_STATUSES).exists()
            if not remaining:
                before = _request_audit_values(request)
                request.status = C.REQUEST_EXPIRED
                request.closed_at = now
                request.save(update_fields=["status", "closed_at", "updated_at"])
                expired_requests += 1
                # Record the resulting request closure on the expiry audit trail.
                create_event(
                    action="RESERVATION_EXPIRED",
                    target_type="BORROWING_REQUEST",
                    target_id=request.id,
                    actor=None,
                    actor_role_snapshot="SYSTEM",
                    before_values=before,
                    after_values=_request_audit_values(request),
                    request_correlation_id=correlation_id,
                    occurred_at=now,
                )

        _run_with_retry(txn)
    return {"expired_lines": expired_lines, "expired_requests": expired_requests}


def expire_pending_requests(*, now=None, correlation_id=None):
    """Expire PENDING requests older than seven days without changing equipment. Idempotent."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=C.PENDING_EXPIRY_DAYS)
    candidate_ids = list(
        BorrowingRequest.objects.filter(
            status=C.REQUEST_PENDING, submitted_at__lte=cutoff,
        ).values_list("id", flat=True).order_by("id")
    )
    expired_requests = 0
    for request_id in candidate_ids:
        def txn(request_id=request_id):
            nonlocal expired_requests
            request = BorrowingRequest.objects.select_for_update().filter(pk=request_id).first()
            if request is None or request.status != C.REQUEST_PENDING:
                return
            if request.submitted_at > cutoff:
                return
            before = _request_audit_values(request)
            lines = _lock_lines_for_request(request.id)
            for line in lines:
                if line.status == C.LINE_PENDING:
                    line.status = C.LINE_EXPIRED
                    line.close_reason = C.CLOSE_EXPIRED
                    line.closed_at = now
                    line.save(update_fields=[
                        "status", "close_reason", "closed_at", "updated_at"])
            request.status = C.REQUEST_EXPIRED
            request.closed_at = now
            request.save(update_fields=["status", "closed_at", "updated_at"])
            expired_requests += 1
            create_event(
                action="REQUEST_PENDING_EXPIRED",
                target_type="BORROWING_REQUEST",
                target_id=request.id,
                actor=None,
                actor_role_snapshot="SYSTEM",
                before_values=before,
                after_values={
                    **_request_audit_values(request),
                    "lines": [_line_audit_values(line) for line in lines],
                },
                request_correlation_id=correlation_id,
                occurred_at=now,
            )

        _run_with_retry(txn)
    return {"expired_requests": expired_requests}


# Re-export for views/tests that derive staff visibility.
OPERATIONAL_STAFF_PERMISSIONS = _OPERATIONAL_PERMISSIONS
_ = STAFF_PERMISSION_CODES
