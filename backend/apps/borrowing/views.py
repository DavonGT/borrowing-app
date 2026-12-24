"""HTTP API views for borrowing requests, loans, and eligibility.

Views validate transport input, enforce object scoping, apply Idempotency-Key semantics, and
delegate all business rules and audit writes to ``apps.borrowing.services``.
"""
from __future__ import annotations

from django.db.models import Exists, F, Min, OuterRef, Prefetch, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authorization import has_capability, has_role
from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF
from apps.accounts.permissions import IsActiveAccount
from apps.borrowing import constants as C
from apps.borrowing import services
from apps.borrowing.models import BorrowingLine, BorrowingRequest, Loan
from apps.borrowing.serializers import (
    ApproveSerializer,
    BorrowingRequestCreateSerializer,
    BorrowingRequestSerializer,
    LoanSerializer,
    OverdueOverrideSerializer,
    PickupSerializer,
    ReasonSerializer,
    UserSummarySerializer,
    format_timestamp,
)
from apps.idempotency.services import execute_idempotent, validate_idempotency_key
from apps.inventory.constants import IDENTIFIER_ACTIVE
from apps.inventory.models import EquipmentIdentifier
from config.api_errors import ApiError, field_details, request_id_for
from config.pagination import StandardPagination

_OPERATIONAL_PERMISSIONS = (
    "APPROVE_REQUEST", "PROCESS_PICKUP", "PROCESS_RETURN", "RESOLVE_MAINTENANCE",
)


def _query_error(field, message):
    return ApiError(
        code="INVALID_QUERY_PARAMETER",
        message="Query parameter is invalid.",
        details=[{"field": field, "code": "INVALID_QUERY_PARAMETER", "message": message}],
        status_code=400,
    )


def _validation_query_error(field, message):
    return ApiError(
        code="VALIDATION_ERROR",
        message="Request validation failed.",
        details=[{"field": field, "code": "INVALID", "message": message}],
        status_code=400,
    )


def _check_allowed_params(request, allowed):
    for key in request.query_params.keys():
        if key not in allowed:
            raise _query_error(f"query.{key}", "Unknown query parameter.")


def _parse_bool_param(raw, field):
    if raw is None:
        return None
    lowered = raw.strip().lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise _validation_query_error(field, "Must be true or false.")


def _parse_int_param(raw, field):
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise _validation_query_error(field, "Must be an integer.")
    if value < 1:
        raise _validation_query_error(field, "Must be at least 1.")
    return value


def _parse_timestamp_param(raw, field):
    if raw is None:
        return None
    value = parse_datetime(raw.strip())
    if value is None:
        raise _validation_query_error(field, "Must be an ISO 8601 timestamp.")
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.utc)
    return value


def _can_view_all(user):
    if has_role(user, ROLE_ADMIN):
        return True
    if not has_role(user, ROLE_STAFF):
        return False
    return any(has_capability(user, code) for code in _OPERATIONAL_PERMISSIONS)


def _forbidden(message="You do not have access to this record.", code="OBJECT_ACCESS_DENIED"):
    return ApiError(code=code, message=message, status_code=403)


def _not_found():
    return ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)


def _prefetch_active_identifiers():
    return Prefetch(
        "identifiers",
        queryset=EquipmentIdentifier.objects.filter(status=IDENTIFIER_ACTIVE),
        to_attr="active_identifiers",
    )


def _request_queryset():
    line_queryset = (
        BorrowingLine.objects.select_related(
            "equipment__category", "released_by", "loan")
        .prefetch_related(Prefetch(
            "equipment__identifiers",
            queryset=EquipmentIdentifier.objects.filter(status=IDENTIFIER_ACTIVE),
            to_attr="active_identifiers",
        ))
    )
    return (
        BorrowingRequest.objects.select_related("requester", "decided_by", "cancelled_by")
        .prefetch_related(
            Prefetch("lines", queryset=line_queryset),
            "loan",
        )
    )


def _get_request(request_id):
    obj = _request_queryset().filter(pk=request_id).first()
    if obj is None:
        raise _not_found()
    return obj


def _loan_queryset():
    line_queryset = (
        BorrowingLine.objects.select_related(
            "equipment__category", "released_by", "loan")
        .prefetch_related(Prefetch(
            "equipment__identifiers",
            queryset=EquipmentIdentifier.objects.filter(status=IDENTIFIER_ACTIVE),
            to_attr="active_identifiers",
        ))
    )
    return (
        Loan.objects.select_related("request__requester")
        .prefetch_related(Prefetch("lines", queryset=line_queryset))
    )


def _get_loan(loan_id):
    obj = _loan_queryset().filter(pk=loan_id).first()
    if obj is None:
        raise _not_found()
    return obj


def _canonical_body(request):
    data = getattr(request, "data", None)
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        return data
    return {}


def _idempotent_command(request, operation, path_params, handler, serializer=None):
    key = request.headers.get("Idempotency-Key")
    validate_idempotency_key(key)
    body = _canonical_body(request)

    def run():
        validated = None
        if serializer is not None:
            ser = serializer(data=request.data)
            try:
                ser.is_valid(raise_exception=True)
            except DRFValidationError as exc:
                raise ApiError(
                    code="VALIDATION_ERROR",
                    message="Request validation failed.",
                    details=field_details(exc.detail),
                    status_code=400,
                )
            validated = ser.validated_data
        return handler(validated)

    outcome = execute_idempotent(
        request.user, key, operation, path_params, body, run,
        request_id=request_id_for(request),
    )
    response = Response(outcome.body, status=outcome.status_code)
    if outcome.replay:
        response["Idempotent-Replay"] = "true"
    return response


def _request_payload(request):
    fresh = _get_request(request.pk)
    return BorrowingRequestSerializer(fresh).data


def _loan_payload(loan):
    fresh = _get_loan(loan.pk)
    return LoanSerializer(fresh, context={"now": timezone.now()}).data


class EligibilityView(APIView):
    permission_classes = [IsActiveAccount]

    def get(self, request):
        if request.query_params:
            _check_allowed_params(request, set())
        data = services.get_eligibility(request.user)
        override = data["active_overdue_override"]
        return Response({
            "can_submit_request": data["can_submit_request"],
            "active_loan_count": data["active_loan_count"],
            "max_active_loans": data["max_active_loans"],
            "overdue_loan_count": data["overdue_loan_count"],
            "blocking_reasons": [
                {
                    "code": item["code"],
                    "message": item["message"],
                    "loan_id": item["loan_id"],
                    "due_at": format_timestamp(item["due_at"]),
                }
                for item in data["blocking_reasons"]
            ],
            "active_overdue_override": (
                OverdueOverrideSerializer(override, context={"now": data["checked_at"]}).data
                if override is not None else None
            ),
            "checked_at": format_timestamp(data["checked_at"]),
        })


class BorrowingRequestListView(APIView):
    permission_classes = [IsActiveAccount]

    def get(self, request):
        _check_allowed_params(
            request,
            {"status", "requester", "submitted_after", "submitted_before",
             "ordering", "page", "page_size"},
        )
        statuses = request.query_params.getlist("status")
        for status in statuses:
            if status not in C.REQUEST_STATUSES:
                raise _validation_query_error("status", "Unknown request status.")
        requester_raw = request.query_params.get("requester")
        requester_id = _parse_int_param(requester_raw, "requester")
        can_view_all = _can_view_all(request.user)
        if requester_id is not None and not can_view_all and requester_id != request.user.id:
            raise _forbidden(
                "You do not have permission to filter by another requester.",
                code="PERMISSION_DENIED")
        submitted_after = _parse_timestamp_param(
            request.query_params.get("submitted_after"), "submitted_after")
        submitted_before = _parse_timestamp_param(
            request.query_params.get("submitted_before"), "submitted_before")
        ordering = request.query_params.get("ordering") or "-submitted_at"
        if ordering not in ("-submitted_at", "submitted_at"):
            raise _validation_query_error(
                "ordering", "Must be one of: -submitted_at, submitted_at.")
        queryset = _request_queryset()
        if not can_view_all:
            queryset = queryset.filter(requester=request.user)
        elif requester_id is not None:
            queryset = queryset.filter(requester_id=requester_id)
        if statuses:
            queryset = queryset.filter(status__in=statuses)
        if submitted_after is not None:
            queryset = queryset.filter(submitted_at__gte=submitted_after)
        if submitted_before is not None:
            queryset = queryset.filter(submitted_at__lte=submitted_before)
        tie = "-id" if ordering.startswith("-") else "id"
        queryset = queryset.order_by(ordering, tie)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(queryset, request, self)
        data = BorrowingRequestSerializer(page, many=True).data
        return paginator.get_paginated_response(data)

    def post(self, request):
        serializer_cls = BorrowingRequestCreateSerializer

        def handler(validated):
            if validated is None:
                ser = serializer_cls(data=request.data)
                ser.is_valid(raise_exception=True)
                validated = ser.validated_data
            ids = [line["equipment_id"] for line in validated["lines"]]
            created = services.submit_request(
                request.user, ids, correlation_id=request_id_for(request))
            body = _request_payload(created)
            return 201, body, "BORROWING_REQUEST", created.id

        return _idempotent_command(
            request, "borrowing_request.submit", {}, handler, serializer=serializer_cls)


class BorrowingRequestDetailView(APIView):
    permission_classes = [IsActiveAccount]

    def get(self, request, request_id):
        obj = _get_request(request_id)
        if not _can_view_all(request.user) and obj.requester_id != request.user.id:
            raise _forbidden()
        return Response(BorrowingRequestSerializer(obj).data)


class BorrowingRequestCancelView(APIView):
    permission_classes = [IsActiveAccount]

    def post(self, request, request_id):
        def handler(validated):
            updated = services.cancel_request(
                request.user, request_id, reason=validated["reason"],
                correlation_id=request_id_for(request))
            return 200, _request_payload(updated), "BORROWING_REQUEST", updated.id

        return _idempotent_command(
            request, "borrowing_request.cancel", {"id": str(request_id)}, handler,
            serializer=ReasonSerializer)


class BorrowingRequestApproveView(APIView):
    permission_classes = [IsActiveAccount]

    def post(self, request, request_id):
        def handler(validated):
            updated = services.approve_request(
                request.user, request_id, note=validated.get("note"),
                correlation_id=request_id_for(request))
            return 200, _request_payload(updated), "BORROWING_REQUEST", updated.id

        return _idempotent_command(
            request, "borrowing_request.approve", {"id": str(request_id)}, handler,
            serializer=ApproveSerializer)


class BorrowingRequestRejectView(APIView):
    permission_classes = [IsActiveAccount]

    def post(self, request, request_id):
        def handler(validated):
            updated = services.reject_request(
                request.user, request_id, reason=validated["reason"],
                correlation_id=request_id_for(request))
            return 200, _request_payload(updated), "BORROWING_REQUEST", updated.id

        return _idempotent_command(
            request, "borrowing_request.reject", {"id": str(request_id)}, handler,
            serializer=ReasonSerializer)


class BorrowingRequestCancelReservationView(APIView):
    permission_classes = [IsActiveAccount]

    def post(self, request, request_id):
        def handler(validated):
            updated = services.cancel_reservation(
                request.user, request_id, reason=validated["reason"],
                correlation_id=request_id_for(request))
            return 200, _request_payload(updated), "BORROWING_REQUEST", updated.id

        return _idempotent_command(
            request, "borrowing_request.cancel_reservation", {"id": str(request_id)},
            handler, serializer=ReasonSerializer)


class BorrowingRequestPickupView(APIView):
    permission_classes = [IsActiveAccount]

    def post(self, request, request_id):
        def handler(validated):
            updated = services.pickup_request(
                request.user, request_id,
                lines=validated["lines"],
                identity_confirmed=validated.get("identity_confirmed"),
                physical_items_confirmed=validated.get("physical_items_confirmed"),
                note=validated.get("note"),
                correlation_id=request_id_for(request))
            return 200, _request_payload(updated), "BORROWING_REQUEST", updated.id

        return _idempotent_command(
            request, "borrowing_request.pickup", {"id": str(request_id)}, handler,
            serializer=PickupSerializer)


class LoanListView(APIView):
    permission_classes = [IsActiveAccount]

    def get(self, request):
        _check_allowed_params(
            request,
            {"active", "overdue", "borrower", "due_before", "ordering", "page", "page_size"},
        )
        now = timezone.now()
        can_view_all = _can_view_all(request.user)
        active = _parse_bool_param(request.query_params.get("active"), "active")
        overdue = _parse_bool_param(request.query_params.get("overdue"), "overdue")
        borrower_id = _parse_int_param(request.query_params.get("borrower"), "borrower")
        if borrower_id is not None and not can_view_all:
            raise _forbidden(
                "You do not have permission to filter by borrower.",
                code="PERMISSION_DENIED")
        due_before = _parse_timestamp_param(
            request.query_params.get("due_before"), "due_before")
        ordering = request.query_params.get("ordering") or "-opened_at"
        if ordering not in ("-opened_at", "opened_at", "due_at"):
            raise _validation_query_error(
                "ordering", "Must be one of: -opened_at, opened_at, due_at.")
        if active is None and not can_view_all:
            active = True
        queryset = _loan_queryset()
        if not can_view_all:
            queryset = queryset.filter(request__requester=request.user)
        elif borrower_id is not None:
            queryset = queryset.filter(request__requester_id=borrower_id)
        if active is True:
            queryset = queryset.filter(closed_at__isnull=True)
        elif active is False:
            queryset = queryset.filter(closed_at__isnull=False)
        open_overdue = BorrowingLine.objects.filter(
            loan=OuterRef("pk"), closed_at__isnull=True,
            due_at__isnull=False, due_at__lt=now,
        )
        if overdue is True:
            queryset = queryset.filter(Exists(open_overdue))
        elif overdue is False:
            queryset = queryset.exclude(Exists(open_overdue))
        if due_before is not None:
            queryset = queryset.filter(Exists(
                BorrowingLine.objects.filter(
                    loan=OuterRef("pk"), closed_at__isnull=True,
                    due_at__isnull=False, due_at__lt=due_before,
                )
            ))
        if ordering == "due_at":
            queryset = queryset.annotate(
                earliest_due=Min(
                    "lines__due_at",
                    filter=Q(lines__closed_at__isnull=True, lines__due_at__isnull=False),
                )
            ).order_by(F("earliest_due").asc(nulls_last=True), "id")
        else:
            tie = "-id" if ordering.startswith("-") else "id"
            queryset = queryset.order_by(ordering, tie)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(queryset, request, self)
        data = LoanSerializer(page, many=True, context={"now": now}).data
        return paginator.get_paginated_response(data)


class LoanDetailView(APIView):
    permission_classes = [IsActiveAccount]

    def get(self, request, loan_id):
        obj = _get_loan(loan_id)
        if not _can_view_all(request.user) and obj.request.requester_id != request.user.id:
            raise _forbidden()
        return Response(LoanSerializer(obj, context={"now": timezone.now()}).data)
