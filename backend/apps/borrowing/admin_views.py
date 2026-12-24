"""Staff/administrator borrowing pages (Django templates + Bootstrap)."""
from __future__ import annotations

from datetime import timedelta

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF
from apps.accounts.models import Account
from apps.administration.views import _request_id, web_login_required, web_roles_required
from apps.borrowing import constants as C
from apps.borrowing import services
from apps.borrowing.models import BorrowingRequest, OverdueOverride
from config.api_errors import ApiError


def _error_text(exc: ApiError):
    if exc.api_details:
        messages_list = [
            detail.get("message") for detail in exc.api_details if detail.get("message")]
        if messages_list:
            return "; ".join(messages_list)
    return exc.api_message


def _confirmation_error(message):
    return ApiError(code="CONFIRMATION_REQUIRED", message=message, status_code=400)


def _parse_datetime(raw, field, code="VALIDATION_ERROR"):
    raw = (raw or "").strip()
    if not raw:
        return None
    value = parse_datetime(raw)
    if value is None:
        raise ApiError(
            code=code,
            message="Invalid date/time value.",
            details=[{"field": field, "code": code,
                      "message": "Enter an ISO 8601 timestamp."}],
            status_code=400,
        )
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.utc)
    return value


@web_login_required
@web_roles_required(ROLE_STAFF, ROLE_ADMIN)
def request_list_view(request):
    status_filter = (request.GET.get("status") or "").strip()
    requests = BorrowingRequest.objects.select_related("requester", "decided_by")
    if status_filter in C.REQUEST_STATUSES:
        requests = requests.filter(status=status_filter)
    else:
        status_filter = ""
    requests = requests.order_by("-submitted_at", "-id")[:200]
    return render(request, "administration/borrowing/request_list.html", {
        "requests": requests,
        "statuses": C.REQUEST_STATUSES,
        "status_filter": status_filter,
    })


@web_login_required
@web_roles_required(ROLE_STAFF, ROLE_ADMIN)
def request_detail_view(request, request_id):
    borrowing_request = get_object_or_404(
        BorrowingRequest.objects.select_related("requester", "decided_by", "cancelled_by"),
        pk=request_id,
    )
    error = None
    status_code = 200
    if request.method == "POST":
        actor = request.web_account
        action = request.POST.get("action") or ""
        try:
            if action == "approve":
                if request.POST.get("confirm_approve") != "1":
                    raise _confirmation_error(
                        "Confirm that all items are available before approving.")
                services.approve_request(
                    actor, borrowing_request.id,
                    note=request.POST.get("note") or None,
                    correlation_id=_request_id(request),
                )
                messages.success(request, "Request approved and items reserved for 48 hours.")
                return redirect("administration:borrowing_request_detail",
                                request_id=borrowing_request.id)
            if action == "reject":
                if request.POST.get("confirm_reject") != "1":
                    raise _confirmation_error("Confirm rejection of this request.")
                services.reject_request(
                    actor, borrowing_request.id,
                    reason=request.POST.get("reason") or "",
                    correlation_id=_request_id(request),
                )
                messages.success(request, "Request rejected.")
                return redirect("administration:borrowing_request_detail",
                                request_id=borrowing_request.id)
            if action == "cancel_reservation":
                if request.POST.get("confirm_cancel_reservation") != "1":
                    raise _confirmation_error(
                        "Confirm cancellation of the uncollected reservation.")
                services.cancel_reservation(
                    actor, borrowing_request.id,
                    reason=request.POST.get("reason") or "",
                    correlation_id=_request_id(request),
                )
                messages.success(request, "Reservation cancelled and items released.")
                return redirect("administration:borrowing_request_detail",
                                request_id=borrowing_request.id)
            if action == "pickup":
                if request.POST.get("confirm_pickup") != "1":
                    raise _confirmation_error(
                        "Confirm that the handover has been checked before recording pickup.")
                lines = []
                for line in borrowing_request.lines.all():
                    raw_due = request.POST.get(f"due_at_{line.id}")
                    lines.append({
                        "line_id": line.id,
                        "due_at": _parse_datetime(
                            raw_due, f"due_at_{line.id}", code="INVALID_DUE_DATE"),
                    })
                services.pickup_request(
                    actor, borrowing_request.id,
                    lines=lines,
                    identity_confirmed=request.POST.get("identity_confirmed") == "1",
                    physical_items_confirmed=(
                        request.POST.get("physical_items_confirmed") == "1"),
                    note=request.POST.get("note") or None,
                    correlation_id=_request_id(request),
                )
                messages.success(request, "Pickup recorded; items are now on loan.")
                return redirect("administration:borrowing_request_detail",
                                request_id=borrowing_request.id)
            raise ApiError(code="VALIDATION_ERROR", message="Unknown action.", status_code=400)
        except ApiError as exc:
            error = _error_text(exc)
            status_code = exc.status_code
            borrowing_request.refresh_from_db()
    lines = borrowing_request.lines.select_related(
        "equipment__category", "released_by", "loan").order_by("id")
    return render(request, "administration/borrowing/request_detail.html", {
        "borrowing_request": borrowing_request,
        "lines": lines,
        "default_due": (timezone.now() + timedelta(days=7)).strftime(
            "%Y-%m-%dT%H:%M"),
        "error": error,
        "now": timezone.now(),
    }, status=status_code)


@web_login_required
@web_roles_required(ROLE_ADMIN)
def overdue_override_list_view(request):
    error = None
    status_code = 200
    if request.method == "POST":
        actor = request.web_account
        action = request.POST.get("action") or ""
        try:
            if action == "grant":
                expires_at = _parse_datetime(
                    request.POST.get("expires_at"), "expires_at")
                services.grant_overdue_override(
                    actor, request.POST.get("borrower_id") or "",
                    reason=request.POST.get("reason") or "",
                    expires_at=expires_at,
                    correlation_id=_request_id(request),
                )
                messages.success(request, "Overdue override granted.")
                return redirect("administration:overdue_override_list")
            if action == "revoke":
                services.revoke_overdue_override(
                    actor, request.POST.get("override_id") or "",
                    reason=request.POST.get("reason") or "",
                    correlation_id=_request_id(request),
                )
                messages.success(request, "Overdue override revoked.")
                return redirect("administration:overdue_override_list")
            raise ApiError(code="VALIDATION_ERROR", message="Unknown action.", status_code=400)
        except ApiError as exc:
            error = _error_text(exc)
            status_code = exc.status_code
    overrides = (
        OverdueOverride.objects.select_related("borrower", "granted_by", "revoked_by")
        .order_by("-granted_at", "-id")[:200]
    )
    return render(request, "administration/borrowing/overdue_override_list.html", {
        "overrides": overrides,
        "accounts": Account.objects.filter(is_active=True).order_by("username"),
        "error": error,
        "now": timezone.now(),
    }, status=status_code)
