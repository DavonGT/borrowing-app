"""Wire representations for inventory resources (API_SPECIFICATION.md §6)."""

from datetime import timezone as dt_timezone

from rest_framework import serializers

from apps.inventory.constants import IDENTIFIER_QR, IDENTIFIER_STATUSES
from apps.inventory.models import EquipmentIdentifier
from config.serializers import StrictSerializer


def format_timestamp(value):
    if value is None:
        return None
    return value.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class CategorySerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    description = serializers.CharField(read_only=True, allow_null=True)
    is_active = serializers.BooleanField(read_only=True)


class CategorySummarySerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)


class UserSummarySerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    username = serializers.CharField(read_only=True)
    full_name = serializers.CharField(read_only=True)
    role = serializers.CharField(read_only=True)
    borrower_type = serializers.CharField(read_only=True)


class EquipmentSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    description = serializers.CharField(read_only=True, allow_null=True)
    category = CategorySummarySerializer(read_only=True)
    item_kind = serializers.CharField(read_only=True)
    state = serializers.CharField(read_only=True)
    initial_condition_code = serializers.CharField(read_only=True)
    notes = serializers.CharField(read_only=True, allow_null=True)
    asset_code = serializers.SerializerMethodField()
    active_qr_value = serializers.SerializerMethodField()
    registered_at = serializers.SerializerMethodField()
    archived_at = serializers.SerializerMethodField()
    updated_at = serializers.SerializerMethodField()
    current_activity = serializers.SerializerMethodField()

    def _active_identifiers(self, equipment):
        prefetched = getattr(equipment, "active_identifiers", None)
        if prefetched is not None:
            return prefetched
        return list(EquipmentIdentifier.objects.filter(
            equipment=equipment, status="ACTIVE"))

    def get_asset_code(self, equipment):
        for identifier in self._active_identifiers(equipment):
            if identifier.identifier_type == "ASSET_CODE":
                return identifier.value
        return None

    def get_active_qr_value(self, equipment):
        for identifier in self._active_identifiers(equipment):
            if identifier.identifier_type == IDENTIFIER_QR:
                return identifier.value
        return None

    def get_registered_at(self, equipment):
        return format_timestamp(equipment.registered_at)

    def get_archived_at(self, equipment):
        return format_timestamp(equipment.archived_at)

    def get_updated_at(self, equipment):
        return format_timestamp(equipment.updated_at)

    def get_current_activity(self, equipment):
        if not self.context.get("include_activity"):
            return None
        from django.utils import timezone
        from apps.borrowing.models import BorrowingLine

        line = (
            BorrowingLine.objects.filter(equipment=equipment, closed_at__isnull=True)
            .select_related("request__requester")
            .first()
        )
        if line is None:
            return None
        now = self.context.get("now") or timezone.now()
        overdue = bool(
            line.closed_at is None and line.due_at is not None and line.due_at < now)
        return {
            "request_id": line.request_id,
            "line_id": line.id,
            "status": line.status,
            "borrower": UserSummarySerializer(line.request.requester).data,
            "reserved_until": format_timestamp(line.reserved_until),
            "due_at": format_timestamp(line.due_at),
            "overdue": overdue,
        }

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not self.context.get("include_activity"):
            data.pop("current_activity", None)
        return data


class EquipmentDetailQuerySerializer(StrictSerializer):
    pass


class ResolveRequestSerializer(StrictSerializer):
    code = serializers.CharField(
        min_length=1, max_length=128, allow_blank=False, trim_whitespace=True)
    code_type = serializers.ChoiceField(
        choices=("AUTO", "QR", "ASSET_CODE"), default="AUTO")

    def to_internal_value(self, data):
        if isinstance(data, dict) and "code" in data and not isinstance(data["code"], str):
            raise serializers.ValidationError({
                "code": serializers.ErrorDetail("Must be a string.", code="INVALID")
            })
        return super().to_internal_value(data)


class EquipmentStateTransitionSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    equipment_id = serializers.IntegerField(read_only=True)
    from_state = serializers.CharField(read_only=True, allow_null=True)
    to_state = serializers.CharField(read_only=True)
    actor = serializers.SerializerMethodField()
    occurred_at = serializers.SerializerMethodField()
    source_type = serializers.CharField(read_only=True)
    reason = serializers.CharField(read_only=True, allow_null=True)

    def get_actor(self, transition):
        if transition.actor_id is None:
            return None
        return UserSummarySerializer(transition.actor).data

    def get_occurred_at(self, transition):
        return format_timestamp(transition.occurred_at)
