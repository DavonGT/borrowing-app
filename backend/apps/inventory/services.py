"""Service layer for inventory operations.

All state changes run in one transaction, validate server-side, and write their audit event in
that same transaction (ARCHITECTURE.md ADR-011).
"""
from __future__ import annotations

import uuid

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.authorization import has_capability, has_role, is_active_account
from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF
from apps.audit.services import create_event
from apps.inventory import codec
from apps.inventory.constants import (
    ARCHIVABLE_STATES,
    CONDITION_CODES,
    CONDITION_GOOD,
    EQUIPMENT_STATES,
    IDENTIFIER_ACTIVE,
    IDENTIFIER_ASSET_CODE,
    IDENTIFIER_QR,
    IDENTIFIER_RETIRED,
    ITEM_KIND_SERIALIZED,
    REASON_REQUIRED_SOURCES,
    RESOLUTION_MESSAGES,
    SOURCE_ADMIN_CORRECTION,
    SOURCE_ARCHIVAL,
    SOURCE_REGISTRATION,
    STATE_ARCHIVED,
    STATE_AVAILABLE,
    STATE_BORROWED,
    STATE_DAMAGED,
    STATE_LOST,
    STATE_RESERVED,
    STATE_UNDER_MAINTENANCE,
    ALLOWED_TRANSITIONS,
    CLASSIFICATION_ALREADY_BORROWED,
    CLASSIFICATION_ARCHIVED,
    CLASSIFICATION_MALFORMED,
    CLASSIFICATION_UNAVAILABLE,
    CLASSIFICATION_UNKNOWN,
    CLASSIFICATION_VALID,
    ACTIVE_CUSTODY_STATES,
    TRANSITION_SOURCES,
)
from apps.inventory.models import (
    AssetCodeSequence,
    Category,
    Equipment,
    EquipmentIdentifier,
    EquipmentStateTransition,
)
from config.api_errors import ApiError

_UNSET = object()


def _validation_error(field, code, message):
    return ApiError(
        code="VALIDATION_ERROR",
        message="Request validation failed.",
        details=[{"field": field, "code": code, "message": message}],
        status_code=400,
    )


def _require_capability(actor, capability):
    if not is_active_account(actor):
        raise ApiError(
            code="AUTHENTICATION_REQUIRED", message="Authentication is required.", status_code=401)
    if not has_capability(actor, capability):
        if actor.role == ROLE_ADMIN:
            raise ApiError(
                code="PERMISSION_DENIED", message="You do not have permission.", status_code=403)
        raise ApiError(
            code="ADMIN_REQUIRED", message="Administrator access is required.", status_code=403)


def _clean_required_text(value, field, max_length=None):
    if not isinstance(value, str) or not value.strip():
        raise _validation_error(field, "REQUIRED", "This field is required.")
    cleaned = value.strip()
    if max_length is not None and len(cleaned) > max_length:
        raise _validation_error(
            field, "MAX_LENGTH", f"Ensure this field has no more than {max_length} characters.")
    return cleaned


def _clean_optional_text(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise _validation_error("value", "INVALID", "Expected a string.")
    cleaned = value.strip()
    return cleaned or None


def _clean_description(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise _validation_error("description", "INVALID", "Expected a string.")
    cleaned = value.strip()
    return cleaned or None


def _equipment_audit_values(equipment, identifiers=None):
    active = {}
    if identifiers is None:
        identifiers = equipment.identifiers.filter(status=IDENTIFIER_ACTIVE)
    for identifier in identifiers:
        if identifier.status == IDENTIFIER_ACTIVE:
            active[identifier.identifier_type] = identifier.value
    return {
        "id": equipment.id,
        "name": equipment.name,
        "description": equipment.description,
        "category_id": equipment.category_id,
        "item_kind": equipment.item_kind,
        "state": equipment.state,
        "initial_condition_code": equipment.initial_condition_code,
        "notes": equipment.notes,
        "asset_code": active.get(IDENTIFIER_ASSET_CODE),
        "active_qr_value": active.get(IDENTIFIER_QR),
        "registered_at": equipment.registered_at.isoformat() if equipment.registered_at else None,
        "archived_at": equipment.archived_at.isoformat() if equipment.archived_at else None,
        "archived_by_id": equipment.archived_by_id,
        "archive_reason": equipment.archive_reason,
    }


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------

def create_category(actor, *, name, description=None, request_id=None):
    _require_capability(actor, "CATEGORY_MANAGE")
    clean_name = _clean_required_text(name, "name", max_length=100)
    clean_description = _clean_description(description)
    if Category.objects.filter(name__iexact=clean_name).exists():
        raise ApiError(
            code="VALIDATION_ERROR", message="Request validation failed.",
            details=[{
                "field": "name", "code": "DUPLICATE_CATEGORY",
                "message": "A category with this name already exists.",
            }],
            status_code=400,
        )
    try:
        with transaction.atomic():
            category = Category.objects.create(name=clean_name, description=clean_description)
            create_event(
                action="CATEGORY_CREATED",
                target_type="CATEGORY",
                target_id=category.id,
                actor=actor,
                after_values={
                    "id": category.id, "name": category.name,
                    "description": category.description, "is_active": category.is_active,
                },
                request_correlation_id=request_id,
            )
    except IntegrityError:
        raise ApiError(
            code="VALIDATION_ERROR", message="Request validation failed.",
            details=[{
                "field": "name", "code": "DUPLICATE_CATEGORY",
                "message": "A category with this name already exists.",
            }],
            status_code=400,
        )
    return category


def update_category(actor, category_id, *, name=_UNSET, description=_UNSET, request_id=None):
    _require_capability(actor, "CATEGORY_MANAGE")
    with transaction.atomic():
        try:
            category = Category.objects.select_for_update().get(pk=category_id)
        except Category.DoesNotExist:
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        before = {
            "name": category.name, "description": category.description,
            "is_active": category.is_active,
        }
        if name is not _UNSET:
            clean_name = _clean_required_text(name, "name", max_length=100)
        else:
            clean_name = category.name
        if description is not _UNSET:
            clean_description = _clean_description(description)
        else:
            clean_description = category.description
        duplicate = Category.objects.filter(name__iexact=clean_name).exclude(pk=category.pk)
        if duplicate.exists():
            raise ApiError(
                code="VALIDATION_ERROR", message="Request validation failed.",
                details=[{
                    "field": "name", "code": "DUPLICATE_CATEGORY",
                    "message": "A category with this name already exists.",
                }],
                status_code=400,
            )
        changed = clean_name != category.name or clean_description != category.description
        if changed:
            category.name = clean_name
            category.description = clean_description
            try:
                category.save(update_fields=["name", "description", "updated_at"])
            except IntegrityError:
                raise ApiError(
                    code="VALIDATION_ERROR", message="Request validation failed.",
                    details=[{
                        "field": "name", "code": "DUPLICATE_CATEGORY",
                        "message": "A category with this name already exists.",
                    }],
                    status_code=400,
                )
            create_event(
                action="CATEGORY_RENAMED",
                target_type="CATEGORY",
                target_id=category.id,
                actor=actor,
                before_values=before,
                after_values={
                    "name": category.name, "description": category.description,
                    "is_active": category.is_active,
                },
                request_correlation_id=request_id,
            )
    return category


def deactivate_category(actor, category_id, *, reason=None, request_id=None):
    _require_capability(actor, "CATEGORY_MANAGE")
    with transaction.atomic():
        try:
            category = Category.objects.select_for_update().get(pk=category_id)
        except Category.DoesNotExist:
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        if not category.is_active:
            return category
        category.is_active = False
        category.save(update_fields=["is_active", "updated_at"])
        create_event(
            action="CATEGORY_DEACTIVATED",
            target_type="CATEGORY",
            target_id=category.id,
            actor=actor,
            before_values={"is_active": True},
            after_values={"is_active": False},
            reason=(reason or "").strip() or None,
            request_correlation_id=request_id,
        )
    return category


# ---------------------------------------------------------------------------
# Identifiers and transitions (internal helpers)
# ---------------------------------------------------------------------------

def _next_asset_code():
    sequence = AssetCodeSequence.objects.select_for_update().filter(pk=1).first()
    if sequence is None:
        sequence, _ = AssetCodeSequence.objects.get_or_create(pk=1, defaults={"last_value": 0})
        sequence = AssetCodeSequence.objects.select_for_update().get(pk=sequence.pk)
    sequence.last_value += 1
    sequence.save(update_fields=["last_value"])
    return codec.format_asset_code(sequence.last_value)


def _allocate_qr_value():
    """Generate a collision-free UUIDv4 QR value, bounded to three attempts."""
    for _ in range(3):
        candidate = uuid.uuid4().hex.upper()
        if not EquipmentIdentifier.objects.filter(value=candidate).exists():
            return candidate
    raise ApiError(
        code="INTERNAL_ERROR",
        message="The server could not allocate a unique identifier. No changes were committed.",
        status_code=500,
    )


def _issue_identifier_with_retry(*, equipment, identifier_type, issued_by, issued_at, replaces=None):
    for attempt in range(3):
        if identifier_type == IDENTIFIER_QR:
            value = _allocate_qr_value()
        else:
            value = _next_asset_code()
        try:
            with transaction.atomic():
                return EquipmentIdentifier.objects.create(
                    equipment=equipment,
                    identifier_type=identifier_type,
                    value=value,
                    status=IDENTIFIER_ACTIVE,
                    issued_at=issued_at,
                    issued_by=issued_by,
                    replaces_identifier=replaces,
                )
        except IntegrityError:
            if identifier_type != IDENTIFIER_QR or attempt == 2:
                raise
    raise ApiError(
        code="INTERNAL_ERROR",
        message="The server could not allocate a unique identifier. No changes were committed.",
        status_code=500,
    )


def _initial_state_for_condition(condition):
    return STATE_AVAILABLE if condition == CONDITION_GOOD else STATE_UNDER_MAINTENANCE


def _validate_transition(equipment, to_state, actor, source_type, reason):
    if source_type not in TRANSITION_SOURCES:
        raise _validation_error("source_type", "INVALID_CHOICE", "Unknown transition source.")
    if source_type != "RESERVATION_EXPIRY" and actor is None:
        raise _validation_error("actor", "REQUIRED", "An actor is required for this transition.")
    if actor is not None and not is_active_account(actor):
        raise ApiError(
            code="ACCOUNT_INACTIVE", message="Account is not active.", status_code=403)
    from_state = equipment.state
    allowed_sources = ALLOWED_TRANSITIONS.get((from_state, to_state))
    if to_state not in EQUIPMENT_STATES or not allowed_sources or source_type not in allowed_sources:
        raise ApiError(
            code="INVALID_STATE_TRANSITION",
            message=f"Transition from {from_state} to {to_state} via {source_type} is not allowed.",
            details=[{
                "field": "to_state", "code": "INVALID_STATE_TRANSITION",
                "message": f"Cannot transition from {from_state} to {to_state}.",
                "meta": {
                    "equipment_id": equipment.id,
                    "current_state": from_state,
                    "target_state": to_state,
                    "source_type": source_type,
                },
            }],
            status_code=409,
        )
    if source_type in REASON_REQUIRED_SOURCES and (not isinstance(reason, str) or not reason.strip()):
        raise _validation_error("reason", "REQUIRED", "A reason is required for this operation.")
    if source_type == SOURCE_ADMIN_CORRECTION:
        allowed_correction_states = {STATE_AVAILABLE, STATE_UNDER_MAINTENANCE, STATE_DAMAGED}
        if from_state not in allowed_correction_states or to_state not in allowed_correction_states:
            raise ApiError(
                code="INVALID_STATE_TRANSITION",
                message="Administrative state correction is limited to AVAILABLE, "
                        "UNDER_MAINTENANCE, and DAMAGED.",
                status_code=409,
            )


def _apply_transition_locked(equipment, *, to_state, actor, source_type, source_id=None,
                             reason=None, occurred_at=None, archive_metadata=None):
    """Apply a validated transition to an already row-locked equipment instance."""
    _validate_transition(equipment, to_state, actor, source_type, reason)
    now = occurred_at or timezone.now()
    from_state = equipment.state
    EquipmentStateTransition.objects.create(
        equipment=equipment,
        from_state=from_state,
        to_state=to_state,
        actor=actor,
        occurred_at=now,
        source_type=source_type,
        source_id=source_id,
        reason=(reason.strip() if isinstance(reason, str) and reason.strip() else None),
    )
    updates = {"state": to_state, "updated_at": now}
    if archive_metadata:
        updates.update(archive_metadata)
    Equipment.objects.filter(pk=equipment.pk).update(**updates)
    equipment.refresh_from_db()
    return equipment


def transition_equipment(actor, equipment_id, to_state, source_type, *, source_id=None,
                         reason=None, occurred_at=None):
    """Single server-side entry point for equipment state changes."""
    with transaction.atomic():
        try:
            equipment = Equipment.objects.select_for_update().get(pk=equipment_id)
        except Equipment.DoesNotExist:
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        return _apply_transition_locked(
            equipment, to_state=to_state, actor=actor, source_type=source_type,
            source_id=source_id, reason=reason, occurred_at=occurred_at,
        )


# ---------------------------------------------------------------------------
# Equipment registration, editing, archival, identifier replacement
# ---------------------------------------------------------------------------

def register_equipment(actor, *, name, category_id, initial_condition_code,
                       description=None, notes=None, state=None, request_id=None):
    _require_capability(actor, "INVENTORY_MANAGE")
    clean_name = _clean_required_text(name, "name", max_length=200)
    clean_description = _clean_description(description)

    if initial_condition_code not in CONDITION_CODES:
        raise _validation_error(
            "initial_condition_code", "INVALID_CHOICE", "Unknown initial condition.")
    if notes is not None and not isinstance(notes, str):
        raise _validation_error("notes", "INVALID", "Expected a string.")
    clean_notes = (notes or "").strip() or None
    if initial_condition_code != CONDITION_GOOD and not clean_notes:
        raise _validation_error(
            "notes", "CONDITION_NOTES_REQUIRED",
            "Notes explaining the condition are required for a non-good intake condition.")

    try:
        category = Category.objects.get(pk=category_id)
    except (Category.DoesNotExist, TypeError, ValueError):
        raise _validation_error("category", "INVALID_CATEGORY", "Category does not exist.")
    if not category.is_active:
        raise _validation_error(
            "category", "INACTIVE_CATEGORY", "Inactive categories cannot be assigned.")

    expected_state = _initial_state_for_condition(initial_condition_code)
    if state is not None and state != expected_state:
        raise _validation_error(
            "state", "INVALID_INITIAL_STATE",
            f"Equipment must start in {expected_state} for this intake condition.")

    now = timezone.now()
    try:
        with transaction.atomic():
            equipment = Equipment.objects.create(
                name=clean_name,
                description=clean_description,
                category=category,
                item_kind=ITEM_KIND_SERIALIZED,
                state=expected_state,
                initial_condition_code=initial_condition_code,
                notes=clean_notes,
                registered_by=actor,
                registered_at=now,
                created_at=now,
            )
            qr_identifier = _issue_identifier_with_retry(
                equipment=equipment, identifier_type=IDENTIFIER_QR,
                issued_by=actor, issued_at=now)
            asset_identifier = _issue_identifier_with_retry(
                equipment=equipment, identifier_type=IDENTIFIER_ASSET_CODE,
                issued_by=actor, issued_at=now)
            EquipmentStateTransition.objects.create(
                equipment=equipment,
                from_state=None,
                to_state=expected_state,
                actor=actor,
                occurred_at=now,
                source_type=SOURCE_REGISTRATION,
            )
            after = _equipment_audit_values(equipment, [qr_identifier, asset_identifier])
            create_event(
                action="EQUIPMENT_REGISTERED",
                target_type="EQUIPMENT",
                target_id=equipment.id,
                actor=actor,
                after_values=after,
                request_correlation_id=request_id,
                occurred_at=now,
            )
    except IntegrityError:
        raise
    equipment.refresh_from_db()
    return equipment


def update_equipment(actor, equipment_id, *, name=_UNSET, description=_UNSET,
                     category_id=_UNSET, notes=_UNSET, request_id=None):
    _require_capability(actor, "INVENTORY_MANAGE")
    with transaction.atomic():
        try:
            equipment = Equipment.objects.select_for_update().select_related("category").get(
                pk=equipment_id)
        except Equipment.DoesNotExist:
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        before = _equipment_audit_values(equipment)
        updates = {}
        if name is not _UNSET:
            clean_name = _clean_required_text(name, "name", max_length=200)
            if clean_name != equipment.name:
                updates["name"] = clean_name
        if description is not _UNSET:
            clean_description = _clean_description(description)
            if clean_description != equipment.description:
                updates["description"] = clean_description
        if notes is not _UNSET:
            if notes is not None and not isinstance(notes, str):
                raise _validation_error("notes", "INVALID", "Expected a string.")
            clean_notes = (notes or "").strip() or None
            if clean_notes != equipment.notes:
                updates["notes"] = clean_notes
        new_category = equipment.category
        if category_id is not _UNSET:
            try:
                new_category = Category.objects.get(pk=category_id)
            except (Category.DoesNotExist, TypeError, ValueError):
                raise _validation_error("category", "INVALID_CATEGORY", "Category does not exist.")
            if new_category.pk != equipment.category_id:
                if not new_category.is_active:
                    raise _validation_error(
                        "category", "INACTIVE_CATEGORY",
                        "Inactive categories cannot be assigned.")
                updates["category"] = new_category
        if updates:
            for field, value in updates.items():
                setattr(equipment, field, value)
            equipment.save(update_fields=[*updates.keys(), "updated_at"])
            after = _equipment_audit_values(equipment)
            create_event(
                action="EQUIPMENT_MODIFIED",
                target_type="EQUIPMENT",
                target_id=equipment.id,
                actor=actor,
                before_values=before,
                after_values=after,
                request_correlation_id=request_id,
            )
    return equipment


def archive_equipment(actor, equipment_id, *, reason, request_id=None):
    _require_capability(actor, "ARCHIVE_EQUIPMENT")
    if not isinstance(reason, str) or not reason.strip():
        raise _validation_error("reason", "REQUIRED", "An archive reason is required.")
    with transaction.atomic():
        try:
            equipment = Equipment.objects.select_for_update().get(pk=equipment_id)
        except Equipment.DoesNotExist:
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        if equipment.state == STATE_ARCHIVED:
            raise ApiError(code="ITEM_ARCHIVED", message="Item is archived.", status_code=409)
        if equipment.state not in ARCHIVABLE_STATES:
            raise ApiError(
                code="EQUIPMENT_NOT_AVAILABLE",
                message="Item has an active loan or reservation and cannot be archived.",
                details=[{
                    "field": None, "code": "ACTIVE_CUSTODY",
                    "message": f"Item is currently {equipment.state}.",
                    "meta": {
                        "equipment_id": equipment.id,
                        "current_state": equipment.state,
                    },
                }],
                status_code=409,
            )
        before = _equipment_audit_values(equipment)
        now = timezone.now()
        _apply_transition_locked(
            equipment,
            to_state=STATE_ARCHIVED,
            actor=actor,
            source_type=SOURCE_ARCHIVAL,
            reason=reason.strip(),
            occurred_at=now,
            archive_metadata={
                "archived_at": now,
                "archived_by": actor,
                "archive_reason": reason.strip(),
            },
        )
        after = _equipment_audit_values(equipment)
        create_event(
            action="EQUIPMENT_ARCHIVED",
            target_type="EQUIPMENT",
            target_id=equipment.id,
            actor=actor,
            before_values=before,
            after_values=after,
            reason=reason.strip(),
            request_correlation_id=request_id,
        )
    return equipment


def replace_identifiers(actor, equipment_id, *, reason, request_id=None,
                        expected_qr_value=None, expected_asset_code=None):
    _require_capability(actor, "IDENTIFIER_REPLACE")
    if not isinstance(reason, str) or not reason.strip():
        raise _validation_error("reason", "REQUIRED", "A reason is required for replacement.")
    clean_reason = reason.strip()
    with transaction.atomic():
        try:
            equipment = Equipment.objects.select_for_update().get(pk=equipment_id)
        except Equipment.DoesNotExist:
            raise ApiError(code="NOT_FOUND", message="Resource was not found.", status_code=404)
        if equipment.state == STATE_ARCHIVED:
            raise ApiError(code="ITEM_ARCHIVED", message="Item is archived.", status_code=409)
        active = list(
            EquipmentIdentifier.objects.select_for_update().filter(
                equipment=equipment, status=IDENTIFIER_ACTIVE)
        )
        by_type = {identifier.identifier_type: identifier for identifier in active}
        old_qr = by_type.get(IDENTIFIER_QR)
        old_asset = by_type.get(IDENTIFIER_ASSET_CODE)
        if old_qr is None or old_asset is None or len(active) != 2:
            raise ApiError(
                code="IDENTIFIER_STATE_INVALID",
                message="The item does not have exactly one active QR and asset code.",
                status_code=409,
            )
        if (
            (expected_qr_value is not None and expected_qr_value != old_qr.value)
            or (expected_asset_code is not None and expected_asset_code != old_asset.value)
        ):
            raise ApiError(
                code="CONCURRENT_MODIFICATION",
                message="The identifiers changed while this request was being processed. "
                        "Refresh and try again.",
                details=[{
                    "field": None, "code": "STALE_IDENTIFIER",
                    "message": "Active identifiers differ from the values you reviewed.",
                    "meta": {
                        "equipment_id": equipment.id,
                        "active_qr_value": old_qr.value,
                        "asset_code": old_asset.value,
                    },
                }],
                status_code=409,
            )
        before = _equipment_audit_values(equipment, active)
        now = timezone.now()
        for identifier in (old_qr, old_asset):
            identifier.status = IDENTIFIER_RETIRED
            identifier.retired_at = now
            identifier.retired_by = actor
            identifier.retirement_reason = clean_reason
            identifier.save(update_fields=[
                "status", "retired_at", "retired_by", "retirement_reason"])
        new_qr = _issue_identifier_with_retry(
            equipment=equipment, identifier_type=IDENTIFIER_QR,
            issued_by=actor, issued_at=now, replaces=old_qr)
        new_asset = _issue_identifier_with_retry(
            equipment=equipment, identifier_type=IDENTIFIER_ASSET_CODE,
            issued_by=actor, issued_at=now, replaces=old_asset)
        after = _equipment_audit_values(equipment, [new_qr, new_asset])
        create_event(
            action="IDENTIFIER_REPLACED",
            target_type="EQUIPMENT",
            target_id=equipment.id,
            actor=actor,
            before_values=before,
            after_values=after,
            reason=clean_reason,
            request_correlation_id=request_id,
            occurred_at=now,
        )
    equipment.refresh_from_db()
    return equipment


# ---------------------------------------------------------------------------
# Scan / manual lookup resolution
# ---------------------------------------------------------------------------

def resolve_code(raw_code, code_type="AUTO"):
    """Classify a QR payload or manual asset code without any state change."""
    if not isinstance(raw_code, str):
        raise _validation_error("code", "INVALID", "Code must be a string.")
    if not raw_code.strip() or len(raw_code) > 128:
        raise _validation_error("code", "INVALID", "Code must be between 1 and 128 characters.")
    if code_type not in ("AUTO", IDENTIFIER_QR, IDENTIFIER_ASSET_CODE):
        raise _validation_error("code_type", "INVALID_CHOICE", "Unknown code type.")
    # Explicit QR payloads are matched exactly; no trimming or repair (QR_SPECIFICATION §4.3).
    code = raw_code if code_type == IDENTIFIER_QR else raw_code.strip()
    now = timezone.now()

    def result(classification, resolved_type, equipment=None):
        message = RESOLUTION_MESSAGES[classification]
        if classification == CLASSIFICATION_UNAVAILABLE and equipment is not None:
            message = f"This item is currently {equipment.state} and is not available."
        return {
            "classification": classification,
            "code_type": resolved_type,
            "equipment": equipment,
            "state": equipment.state if equipment is not None else None,
            "message": message,
            "checked_at": now,
        }

    if code_type == "AUTO":
        if code.startswith(codec.QR_PREFIX):
            resolved_type = IDENTIFIER_QR
        else:
            resolved_type, _ = codec.detect_code_type(code)
            if resolved_type == "UNKNOWN":
                return result(CLASSIFICATION_MALFORMED, "UNKNOWN")
    else:
        resolved_type = code_type

    if resolved_type == IDENTIFIER_QR:
        try:
            lookup_value = codec.parse_qr_payload(code)
        except codec.CodeFormatError:
            return result(CLASSIFICATION_MALFORMED, IDENTIFIER_QR)
        identifier = (
            EquipmentIdentifier.objects.select_related("equipment", "equipment__category")
            .filter(identifier_type=IDENTIFIER_QR, value=lookup_value,
                    status=IDENTIFIER_ACTIVE)
            .first()
        )
    else:
        resolved_type = IDENTIFIER_ASSET_CODE
        try:
            lookup_value = codec.normalize_asset_code(code)
        except codec.CodeFormatError:
            return result(CLASSIFICATION_MALFORMED, IDENTIFIER_ASSET_CODE)
        identifier = (
            EquipmentIdentifier.objects.select_related("equipment", "equipment__category")
            .filter(identifier_type=IDENTIFIER_ASSET_CODE, value=lookup_value,
                    status=IDENTIFIER_ACTIVE)
            .first()
        )
    if identifier is None:
        return result(CLASSIFICATION_UNKNOWN, resolved_type)
    equipment = identifier.equipment
    if equipment.state == STATE_AVAILABLE:
        classification = CLASSIFICATION_VALID
    elif equipment.state == STATE_ARCHIVED:
        classification = CLASSIFICATION_ARCHIVED
    elif equipment.state == STATE_BORROWED:
        classification = CLASSIFICATION_ALREADY_BORROWED
    else:
        classification = CLASSIFICATION_UNAVAILABLE
    return result(classification, resolved_type, equipment)
