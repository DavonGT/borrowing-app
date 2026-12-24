"""Inventory models: category, equipment, identifiers, state history (DATA_MODEL.md §3.3-3.6)."""

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from apps.inventory.constants import (
    CONDITION_CODES,
    CONDITION_GOOD,
    EQUIPMENT_STATES,
    IDENTIFIER_ACTIVE,
    IDENTIFIER_ASSET_CODE,
    IDENTIFIER_QR,
    IDENTIFIER_RETIRED,
    IDENTIFIER_STATUSES,
    IDENTIFIER_TYPES,
    ITEM_KIND_SERIALIZED,
    ITEM_KINDS,
    TRANSITION_SOURCES,
)


class Category(models.Model):
    name = models.CharField(max_length=100)
    description = models.TextField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("name"), name="category_name_ci_unique"),
        ]
        indexes = [
            models.Index(fields=["is_active"], name="category_active_idx"),
        ]

    def __str__(self):
        return self.name


class Equipment(models.Model):
    name = models.CharField(max_length=200)
    description = models.TextField(null=True, blank=True)
    category = models.ForeignKey(
        Category, on_delete=models.RESTRICT, related_name="equipment")
    item_kind = models.CharField(max_length=20, default=ITEM_KIND_SERIALIZED)
    state = models.CharField(max_length=30)
    initial_condition_code = models.CharField(max_length=30)
    notes = models.TextField(null=True, blank=True)
    registered_by = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, related_name="registered_equipment")
    registered_at = models.DateTimeField(default=timezone.now)
    archived_at = models.DateTimeField(null=True, blank=True)
    archived_by = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, null=True, blank=True,
        related_name="archived_equipment")
    archive_reason = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(item_kind__in=ITEM_KINDS), name="equipment_item_kind_valid"),
            models.CheckConstraint(
                condition=Q(state__in=EQUIPMENT_STATES), name="equipment_state_valid"),
            models.CheckConstraint(
                condition=Q(initial_condition_code__in=CONDITION_CODES),
                name="equipment_initial_condition_valid"),
            models.CheckConstraint(
                condition=Q(initial_condition_code=CONDITION_GOOD) | Q(notes__isnull=False),
                name="equipment_non_good_requires_notes"),
            models.CheckConstraint(
                condition=(
                    (Q(state="ARCHIVED") & Q(archived_at__isnull=False))
                    | (~Q(state="ARCHIVED") & Q(archived_at__isnull=True))
                ),
                name="equipment_archive_state_consistent",
            ),
            models.CheckConstraint(
                condition=(
                    Q(archived_at__isnull=True)
                    | (Q(archived_by__isnull=False) & Q(archive_reason__isnull=False))
                ),
                name="equipment_archive_metadata_required",
            ),
            models.CheckConstraint(
                condition=Q(archived_at__isnull=True) | Q(archived_at__gte=F("registered_at")),
                name="equipment_archived_after_registration",
            ),
        ]
        indexes = [
            models.Index(fields=["state"], name="equipment_state_idx"),
            models.Index(fields=["category", "state"], name="equipment_category_state_idx"),
            models.Index(fields=["registered_at"], name="equipment_registered_idx"),
            models.Index(
                fields=["state"], name="equipment_available_idx",
                condition=Q(state="AVAILABLE"),
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            previous = Equipment.objects.filter(pk=self.pk).values(
                "state", "archived_at", "archived_by_id", "archive_reason", "initial_condition_code",
                "registered_by_id", "registered_at",
            ).first()
            if previous is not None:
                if previous["state"] != self.state:
                    raise ValidationError(
                        "Equipment state changes must use the transition service.")
                if (
                    previous["archived_at"] != self.archived_at
                    or previous["archived_by_id"] != self.archived_by_id
                    or previous["archive_reason"] != self.archive_reason
                ):
                    raise ValidationError("Archival fields are changed only by the archival service.")
                if (
                    previous["initial_condition_code"] != self.initial_condition_code
                    or previous["registered_by_id"] != self.registered_by_id
                    or previous["registered_at"] != self.registered_at
                ):
                    raise ValidationError("Registration fields are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Equipment with history is never hard-deleted.")

    def __str__(self):
        return self.name


class EquipmentIdentifier(models.Model):
    equipment = models.ForeignKey(
        Equipment, on_delete=models.RESTRICT, related_name="identifiers")
    identifier_type = models.CharField(max_length=20)
    value = models.CharField(max_length=64)
    status = models.CharField(max_length=20, default=IDENTIFIER_ACTIVE)
    issued_at = models.DateTimeField(default=timezone.now)
    issued_by = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, related_name="issued_identifiers")
    retired_at = models.DateTimeField(null=True, blank=True)
    retired_by = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, null=True, blank=True,
        related_name="retired_identifiers")
    retirement_reason = models.TextField(null=True, blank=True)
    replaces_identifier = models.ForeignKey(
        "self", on_delete=models.RESTRICT, null=True, blank=True,
        related_name="replacement")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["value"], name="identifier_value_unique"),
            models.UniqueConstraint(
                fields=["equipment", "identifier_type"],
                condition=Q(status="ACTIVE"),
                name="identifier_active_per_equipment_type_unique",
            ),
            models.UniqueConstraint(
                fields=["replaces_identifier"],
                condition=Q(replaces_identifier__isnull=False),
                name="identifier_replaced_once_unique",
            ),
            models.CheckConstraint(
                condition=Q(identifier_type__in=IDENTIFIER_TYPES),
                name="identifier_type_valid"),
            models.CheckConstraint(
                condition=Q(status__in=IDENTIFIER_STATUSES),
                name="identifier_status_valid"),
            models.CheckConstraint(
                condition=(
                    ~Q(identifier_type=IDENTIFIER_QR)
                    | Q(value__regex=r"^[0-9A-F]{32}$")
                ),
                name="identifier_qr_value_format",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(identifier_type=IDENTIFIER_ASSET_CODE)
                    | Q(value__regex=r"^ITEM-[0-9]{4,}$")
                ),
                name="identifier_asset_code_format",
            ),
            models.CheckConstraint(
                condition=(
                    (Q(status=IDENTIFIER_RETIRED) & Q(retired_at__isnull=False))
                    | (Q(status=IDENTIFIER_ACTIVE) & Q(retired_at__isnull=True))
                ),
                name="identifier_retirement_status_consistent",
            ),
            models.CheckConstraint(
                condition=(
                    Q(retired_at__isnull=True)
                    | (Q(retired_by__isnull=False) & Q(retirement_reason__isnull=False))
                ),
                name="identifier_retirement_metadata_required",
            ),
            models.CheckConstraint(
                condition=Q(retired_at__isnull=True) | Q(retired_at__gte=F("issued_at")),
                name="identifier_retired_after_issue",
            ),
            models.CheckConstraint(
                condition=Q(replaces_identifier__isnull=True) | ~Q(replaces_identifier=F("id")),
                name="identifier_no_self_replace",
            ),
        ]
        indexes = [
            models.Index(fields=["equipment", "issued_at"], name="identifier_equipment_idx"),
            models.Index(fields=["equipment", "status"], name="identifier_equip_status_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            previous = EquipmentIdentifier.objects.filter(pk=self.pk).values(
                "equipment_id", "identifier_type", "value", "status",
            ).first()
            if previous is not None:
                if previous["status"] == IDENTIFIER_RETIRED:
                    raise ValidationError("Retired identifiers are immutable.")
                if (
                    previous["equipment_id"] != self.equipment_id
                    or previous["identifier_type"] != self.identifier_type
                    or previous["value"] != self.value
                ):
                    raise ValidationError(
                        "Identifier equipment, type, and value are immutable after issue.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Identifiers are retained as history and never deleted.")

    def __str__(self):
        return f"{self.identifier_type}:{self.value}"


class TransitionQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionError("Equipment state transitions are append-only.")

    def delete(self):
        raise PermissionError("Equipment state transitions are append-only.")


class EquipmentStateTransition(models.Model):
    equipment = models.ForeignKey(
        Equipment, on_delete=models.RESTRICT, related_name="state_transitions")
    from_state = models.CharField(max_length=30, null=True, blank=True)
    to_state = models.CharField(max_length=30)
    actor = models.ForeignKey(
        "accounts.Account", on_delete=models.RESTRICT, null=True, blank=True,
        related_name="equipment_state_transitions")
    occurred_at = models.DateTimeField(default=timezone.now)
    source_type = models.CharField(max_length=30)
    source_id = models.BigIntegerField(null=True, blank=True)
    reason = models.TextField(null=True, blank=True)

    objects = TransitionQuerySet.as_manager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(from_state__isnull=True) | Q(from_state__in=EQUIPMENT_STATES),
                name="transition_from_state_valid",
            ),
            models.CheckConstraint(
                condition=Q(to_state__in=EQUIPMENT_STATES),
                name="transition_to_state_valid",
            ),
            models.CheckConstraint(
                condition=Q(from_state__isnull=True) | ~Q(from_state=F("to_state")),
                name="transition_state_changes",
            ),
            models.CheckConstraint(
                condition=Q(source_type__in=TRANSITION_SOURCES),
                name="transition_source_valid",
            ),
            models.CheckConstraint(
                condition=Q(actor__isnull=False) | Q(source_type="RESERVATION_EXPIRY"),
                name="transition_actor_or_expiry_system",
            ),
            models.CheckConstraint(
                condition=Q(from_state__isnull=False) | Q(source_type="REGISTRATION"),
                name="transition_null_from_only_registration",
            ),
            models.CheckConstraint(
                condition=Q(from_state__isnull=True) | ~Q(source_type="REGISTRATION"),
                name="transition_registration_requires_null_from",
            ),
        ]
        indexes = [
            models.Index(fields=["equipment", "-occurred_at"], name="transition_equip_time_idx"),
            models.Index(fields=["to_state", "-occurred_at"], name="transition_to_time_idx"),
            models.Index(fields=["actor"], name="transition_actor_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Equipment state transitions are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Equipment state transitions are append-only.")


class AssetCodeSequence(models.Model):
    """Single-row allocator for asset codes; never reuses a persisted value."""

    key = models.PositiveSmallIntegerField(primary_key=True, default=1)
    last_value = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"asset-sequence:{self.last_value}"
