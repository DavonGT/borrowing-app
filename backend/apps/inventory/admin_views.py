"""Administrator inventory pages (Django templates + Bootstrap).

All mutations delegate to ``apps.inventory.services`` and ``apps.inventory.labels`` so the
business rules, transactions, and audit writes stay in one server-side place.
"""
from __future__ import annotations

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render

from apps.accounts.constants import ROLE_ADMIN
from apps.administration.views import _request_id, web_login_required, web_roles_required
from apps.inventory import labels, services
from apps.inventory.constants import (
    CONDITION_CODES,
    EQUIPMENT_STATES,
    IDENTIFIER_ACTIVE,
    IDENTIFIER_ASSET_CODE,
    IDENTIFIER_QR,
    STATE_ARCHIVED,
)
from apps.inventory.models import Category, Equipment, EquipmentIdentifier, EquipmentStateTransition
from config.api_errors import ApiError

_PAGE_SIZE = 25


def _error_text(exc: ApiError):
    if exc.api_details:
        detail_messages = [detail.get("message") for detail in exc.api_details
                           if detail.get("message")]
        if detail_messages:
            return "; ".join(detail_messages)
    return exc.api_message


def _forbidden_confirmation(message):
    return ApiError(
        code="CONFIRMATION_REQUIRED",
        message=message,
        status_code=400,
    )


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------

@web_login_required
@web_roles_required(ROLE_ADMIN)
def category_list_view(request):
    categories = Category.objects.all().order_by("name")
    return render(request, "administration/inventory/category_list.html", {
        "categories": categories,
    })


@web_login_required
@web_roles_required(ROLE_ADMIN)
def category_new_view(request):
    error = None
    status_code = 200
    values = {"name": "", "description": ""}
    if request.method == "POST":
        values = {
            "name": request.POST.get("name") or "",
            "description": request.POST.get("description") or "",
        }
        try:
            category = services.create_category(
                request.web_account,
                name=values["name"],
                description=values["description"],
                request_id=_request_id(request),
            )
        except ApiError as exc:
            error = _error_text(exc)
            status_code = exc.status_code
        else:
            messages.success(request, f"Category {category.name} created.")
            return redirect("administration:category_detail", category_id=category.id)
    return render(request, "administration/inventory/category_new.html", {
        "error": error, "values": values,
    }, status=status_code)


@web_login_required
@web_roles_required(ROLE_ADMIN)
def category_detail_view(request, category_id):
    category = get_object_or_404(Category, pk=category_id)
    error = None
    status_code = 200
    if request.method == "POST":
        action = request.POST.get("action") or ""
        try:
            if action == "update":
                category = services.update_category(
                    request.web_account,
                    category.id,
                    name=request.POST.get("name") or "",
                    description=request.POST.get("description") or "",
                    request_id=_request_id(request),
                )
                messages.success(request, "Category updated.")
                return redirect("administration:category_detail", category_id=category.id)
            if action == "deactivate":
                services.deactivate_category(
                    request.web_account,
                    category.id,
                    reason=request.POST.get("reason") or None,
                    request_id=_request_id(request),
                )
                messages.success(request, "Category deactivated. Existing items keep it.")
                return redirect("administration:category_detail", category_id=category.id)
            raise ApiError(code="VALIDATION_ERROR", message="Unknown action.", status_code=400)
        except ApiError as exc:
            error = _error_text(exc)
            status_code = exc.status_code
            category.refresh_from_db()
    return render(request, "administration/inventory/category_detail.html", {
        "category": category,
        "equipment_count": category.equipment.count(),
        "error": error,
    }, status=status_code)


# ---------------------------------------------------------------------------
# Equipment
# ---------------------------------------------------------------------------

def _filter_equipment(request):
    queryset = Equipment.objects.select_related("category")
    values = {
        "search": (request.GET.get("search") or "").strip()[:100],
        "state": (request.GET.get("state") or "").strip(),
        "category": (request.GET.get("category") or "").strip(),
        "include_archived": request.GET.get("include_archived") == "1",
    }
    if values["search"]:
        queryset = queryset.filter(
            Q(name__icontains=values["search"])
            | Q(
                identifiers__status=IDENTIFIER_ACTIVE,
                identifiers__identifier_type=IDENTIFIER_ASSET_CODE,
                identifiers__value=values["search"],
            )
        ).distinct()
    if values["state"] in EQUIPMENT_STATES:
        queryset = queryset.filter(state=values["state"])
    if values["category"].isdigit():
        queryset = queryset.filter(category_id=int(values["category"]))
    if not values["include_archived"]:
        queryset = queryset.exclude(state=STATE_ARCHIVED)
    return queryset.order_by("name", "id"), values


def _attach_active_identifiers(equipment_rows):
    ids = [item.id for item in equipment_rows]
    identifiers = EquipmentIdentifier.objects.filter(
        equipment_id__in=ids, status=IDENTIFIER_ACTIVE)
    by_equipment = {}
    for identifier in identifiers:
        by_equipment.setdefault(identifier.equipment_id, {})[
            identifier.identifier_type] = identifier.value
    for item in equipment_rows:
        values = by_equipment.get(item.id, {})
        item.active_asset_code = values.get(IDENTIFIER_ASSET_CODE)
        item.active_qr_value = values.get(IDENTIFIER_QR)


def _equipment_list_context(request, error=None):
    queryset, values = _filter_equipment(request)
    paginator = Paginator(queryset, _PAGE_SIZE)
    page_obj = paginator.get_page(request.GET.get("page"))
    rows = list(page_obj.object_list)
    _attach_active_identifiers(rows)
    return {
        "page_obj": page_obj,
        "equipment_rows": rows,
        "filters": values,
        "states": EQUIPMENT_STATES,
        "categories": Category.objects.order_by("name"),
        "error": error,
    }


@web_login_required
@web_roles_required(ROLE_ADMIN)
def equipment_list_view(request):
    return render(request, "administration/inventory/equipment_list.html",
                  _equipment_list_context(request))


@web_login_required
@web_roles_required(ROLE_ADMIN)
def equipment_new_view(request):
    error = None
    status_code = 200
    values = {
        "name": "",
        "description": "",
        "category": "",
        "initial_condition_code": "GOOD",
        "notes": "",
    }
    if request.method == "POST":
        values = {
            "name": request.POST.get("name") or "",
            "description": request.POST.get("description") or "",
            "category": request.POST.get("category") or "",
            "initial_condition_code": request.POST.get("initial_condition_code") or "",
            "notes": request.POST.get("notes") or "",
        }
        try:
            equipment = services.register_equipment(
                request.web_account,
                name=values["name"],
                description=values["description"],
                category_id=values["category"],
                initial_condition_code=values["initial_condition_code"],
                notes=values["notes"],
                request_id=_request_id(request),
            )
        except ApiError as exc:
            error = _error_text(exc)
            status_code = exc.status_code
        else:
            _attach_active_identifiers([equipment])
            messages.success(
                request,
                f"Registered {equipment.name} as {equipment.active_asset_code}.",
            )
            return redirect("administration:equipment_detail", equipment_id=equipment.id)
    return render(request, "administration/inventory/equipment_new.html", {
        "error": error,
        "values": values,
        "categories": Category.objects.filter(is_active=True).order_by("name"),
        "condition_codes": CONDITION_CODES,
    }, status=status_code)


def _equipment_detail_context(equipment, error=None):
    identifiers = list(EquipmentIdentifier.objects.filter(equipment=equipment)
                       .select_related("issued_by", "retired_by", "replaces_identifier")
                       .order_by("-issued_at", "-id"))
    active = {identifier.identifier_type: identifier for identifier in identifiers
              if identifier.status == IDENTIFIER_ACTIVE}
    transitions = list(
        EquipmentStateTransition.objects.filter(equipment=equipment)
        .select_related("actor")
        .order_by("-occurred_at", "-id")[:50]
    )
    return {
        "equipment": equipment,
        "identifiers": identifiers,
        "active_qr": active.get(IDENTIFIER_QR),
        "active_asset": active.get(IDENTIFIER_ASSET_CODE),
        "transitions": transitions,
        "categories": Category.objects.order_by("name"),
        "error": error,
    }


@web_login_required
@web_roles_required(ROLE_ADMIN)
def equipment_detail_view(request, equipment_id):
    equipment = get_object_or_404(Equipment, pk=equipment_id)
    error = None
    status_code = 200
    if request.method == "POST":
        actor = request.web_account
        action = request.POST.get("action") or ""
        try:
            if action == "update":
                services.update_equipment(
                    actor,
                    equipment.id,
                    name=request.POST.get("name") or "",
                    description=request.POST.get("description") or "",
                    category_id=request.POST.get("category") or "",
                    notes=request.POST.get("notes") or "",
                    request_id=_request_id(request),
                )
                messages.success(request, "Equipment details updated.")
                return redirect("administration:equipment_detail", equipment_id=equipment.id)
            if action == "archive":
                if request.POST.get("confirm_archive") != "1":
                    raise _forbidden_confirmation(
                        "Confirm that this item should be archived.")
                services.archive_equipment(
                    actor,
                    equipment.id,
                    reason=request.POST.get("reason") or "",
                    request_id=_request_id(request),
                )
                messages.success(request, "Equipment archived.")
                return redirect("administration:equipment_detail", equipment_id=equipment.id)
            if action == "replace_identifiers":
                if request.POST.get("confirm_replace") != "1":
                    raise _forbidden_confirmation(
                        "Confirm that both the QR label and asset code will be replaced.")
                services.replace_identifiers(
                    actor,
                    equipment.id,
                    reason=request.POST.get("reason") or "",
                    expected_qr_value=request.POST.get("expected_qr_value") or None,
                    expected_asset_code=request.POST.get("expected_asset_code") or None,
                    request_id=_request_id(request),
                )
                messages.success(
                    request,
                    "Identifiers replaced. Print and attach the new label; the old label no "
                    "longer resolves.",
                )
                return redirect("administration:equipment_detail", equipment_id=equipment.id)
            raise ApiError(code="VALIDATION_ERROR", message="Unknown action.", status_code=400)
        except ApiError as exc:
            error = _error_text(exc)
            status_code = exc.status_code
            equipment.refresh_from_db()
    return render(request, "administration/inventory/equipment_detail.html",
                  _equipment_detail_context(equipment, error=error), status=status_code)


@web_login_required
@web_roles_required(ROLE_ADMIN)
def equipment_label_view(request, equipment_id):
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    equipment = get_object_or_404(Equipment, pk=equipment_id)
    try:
        label = labels.generate_label_pdf(request.web_account, equipment.id)
    except ApiError as exc:
        equipment.refresh_from_db()
        return render(
            request,
            "administration/inventory/equipment_detail.html",
            _equipment_detail_context(equipment, error=_error_text(exc)),
            status=exc.status_code,
        )
    response = HttpResponse(label["pdf"], content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{label["filename"]}"'
    return response


@web_login_required
@web_roles_required(ROLE_ADMIN)
def equipment_labels_batch_view(request):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    equipment_ids = request.POST.getlist("equipment_id")
    try:
        batch = labels.generate_labels_batch_pdf(request.web_account, equipment_ids)
    except ApiError as exc:
        messages.error(request, _error_text(exc))
        return redirect("administration:equipment_list")
    except ValueError:
        messages.error(request, "Enter a valid equipment ID.")
        return redirect("administration:equipment_list")
    response = HttpResponse(batch["pdf"], content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{batch["filename"]}"'
    return response
