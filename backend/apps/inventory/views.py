"""HTTP API views for inventory read/identification endpoints.

Views stay thin, validate query parameters, and delegate rules to the service layer.
"""
from django.db.models import Prefetch, Q
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authorization import has_capability, has_role
from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF
from apps.accounts.permissions import IsActiveAccount
from apps.inventory import services
from apps.inventory.constants import (
    EQUIPMENT_STATES,
    IDENTIFIER_ACTIVE,
    OPERATIONAL_STAFF_PERMISSIONS,
)
from apps.inventory.models import Category, Equipment, EquipmentIdentifier, EquipmentStateTransition
from apps.inventory.permissions import IsInventoryStaffOrAdmin
from apps.inventory.serializers import (
    CategorySerializer,
    EquipmentSerializer,
    EquipmentStateTransitionSerializer,
    ResolveRequestSerializer,
    format_timestamp,
)
from config.api_errors import ApiError
from config.pagination import StandardPagination


def _query_validation_error(field, message):
    return ApiError(
        code="VALIDATION_ERROR",
        message="Request validation failed.",
        details=[{"field": field, "code": "INVALID", "message": message}],
        status_code=400,
    )


def _check_allowed_params(request, allowed):
    for key in request.query_params.keys():
        if key not in allowed:
            raise ApiError(
                code="INVALID_QUERY_PARAMETER",
                message="Query parameter is invalid.",
                details=[{
                    "field": f"query.{key}", "code": "INVALID_QUERY_PARAMETER",
                    "message": "Unknown query parameter.",
                }],
                status_code=400,
            )


def _parse_bool(raw, field):
    if raw is None:
        return False
    lowered = raw.strip().lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise _query_validation_error(field, "Must be true or false.")


def _ordering(request, allowed, default):
    raw = request.query_params.get("ordering")
    if raw is None:
        return default
    if raw not in allowed:
        raise _query_validation_error(
            "ordering", f"Must be one of: {', '.join(allowed)}.")
    return raw


def _can_include_inactive(user):
    return has_role(user, ROLE_STAFF, ROLE_ADMIN)


def _can_include_archived(user):
    return has_role(user, ROLE_ADMIN)


def _can_see_activity(user):
    if has_role(user, ROLE_ADMIN):
        return True
    if not has_role(user, ROLE_STAFF):
        return False
    return any(has_capability(user, code) for code in OPERATIONAL_STAFF_PERMISSIONS)


def _prefetch_active_identifiers():
    return Prefetch(
        "identifiers",
        queryset=EquipmentIdentifier.objects.filter(status=IDENTIFIER_ACTIVE),
        to_attr="active_identifiers",
    )


def _equipment_queryset():
    return Equipment.objects.select_related("category").prefetch_related(
        _prefetch_active_identifiers())


def _get_equipment_or_404(equipment_id):
    equipment = _equipment_queryset().filter(pk=equipment_id).first()
    if equipment is None:
        raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
    return equipment


class CategoryListView(APIView):
    permission_classes = [IsActiveAccount]

    def get(self, request):
        _check_allowed_params(
            request, {"search", "include_inactive", "ordering", "page", "page_size"})
        include_inactive = _parse_bool(
            request.query_params.get("include_inactive"), "include_inactive")
        if include_inactive and not _can_include_inactive(request.user):
            raise ApiError(
                code="PERMISSION_DENIED",
                message="You do not have permission to include inactive categories.",
                status_code=403,
            )
        search = request.query_params.get("search")
        if search is not None and len(search) > 100:
            raise _query_validation_error("search", "Must be at most 100 characters.")
        ordering = _ordering(request, ("name", "-name"), "name")
        queryset = Category.objects.all()
        if not include_inactive:
            queryset = queryset.filter(is_active=True)
        if search:
            queryset = queryset.filter(name__icontains=search.strip())
        queryset = queryset.order_by(ordering, "id")
        paginator = StandardPagination()
        page = paginator.paginate_queryset(queryset, request, self)
        data = CategorySerializer(page, many=True).data
        return paginator.get_paginated_response(data)


class EquipmentListView(APIView):
    permission_classes = [IsActiveAccount]

    def get(self, request):
        _check_allowed_params(
            request,
            {"state", "category", "search", "include_archived", "ordering", "page", "page_size"},
        )
        include_archived = _parse_bool(
            request.query_params.get("include_archived"), "include_archived")
        if include_archived and not _can_include_archived(request.user):
            raise ApiError(
                code="PERMISSION_DENIED",
                message="You do not have permission to include archived equipment.",
                status_code=403,
            )
        states = request.query_params.getlist("state")
        for state in states:
            if state not in EQUIPMENT_STATES:
                raise _query_validation_error("state", "Unknown equipment state.")
        category_raw = request.query_params.get("category")
        category_id = None
        if category_raw is not None:
            try:
                category_id = int(category_raw)
            except (TypeError, ValueError):
                raise _query_validation_error("category", "Must be an integer category ID.")
        search = request.query_params.get("search")
        if search is not None and len(search) > 100:
            raise _query_validation_error("search", "Must be at most 100 characters.")
        ordering = _ordering(
            request, ("name", "-name", "registered_at", "-registered_at"), "name")
        queryset = _equipment_queryset()
        if not include_archived:
            queryset = queryset.exclude(state="ARCHIVED")
        if states:
            queryset = queryset.filter(state__in=states)
        if category_id is not None:
            queryset = queryset.filter(category_id=category_id)
        if search:
            term = search.strip()
            queryset = queryset.filter(
                Q(name__icontains=term)
                | Q(
                    identifiers__identifier_type="ASSET_CODE",
                    identifiers__status=IDENTIFIER_ACTIVE,
                    identifiers__value=term,
                )
            ).distinct()
        queryset = queryset.order_by(ordering, "id")
        paginator = StandardPagination()
        page = paginator.paginate_queryset(queryset, request, self)
        data = EquipmentSerializer(
            page, many=True, context={"include_activity": _can_see_activity(request.user)}
        ).data
        return paginator.get_paginated_response(data)


class EquipmentDetailView(APIView):
    permission_classes = [IsActiveAccount]

    def get(self, request, equipment_id):
        equipment = _get_equipment_or_404(equipment_id)
        data = EquipmentSerializer(
            equipment, context={"include_activity": _can_see_activity(request.user)}
        ).data
        return Response(data)


class EquipmentResolveView(APIView):
    permission_classes = [IsActiveAccount]

    def post(self, request):
        serializer = ResolveRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        resolved = services.resolve_code(data["code"], data.get("code_type", "AUTO"))
        equipment = resolved["equipment"]
        payload = {
            "classification": resolved["classification"],
            "code_type": resolved["code_type"],
            "equipment": (
                EquipmentSerializer(
                    equipment,
                    context={"include_activity": _can_see_activity(request.user)},
                ).data
                if equipment is not None else None
            ),
            "state": resolved["state"],
            "message": resolved["message"],
            "checked_at": format_timestamp(resolved["checked_at"]),
        }
        return Response(payload)


class EquipmentStateTransitionListView(APIView):
    permission_classes = [IsActiveAccount, IsInventoryStaffOrAdmin]

    def get(self, request, equipment_id):
        _check_allowed_params(request, {"ordering", "page", "page_size"})
        _get_equipment_or_404(equipment_id)
        ordering = _ordering(request, ("occurred_at", "-occurred_at"), "-occurred_at")
        queryset = (
            EquipmentStateTransition.objects.select_related("actor")
            .filter(equipment_id=equipment_id)
            .order_by(ordering, "-id")
        )
        paginator = StandardPagination()
        page = paginator.paginate_queryset(queryset, request, self)
        data = EquipmentStateTransitionSerializer(page, many=True).data
        return paginator.get_paginated_response(data)
