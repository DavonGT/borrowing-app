"""Shared serializer base enforcing strict request fields."""

from rest_framework import serializers


class StrictSerializer(serializers.Serializer):
    """Reject request fields outside the declared contract."""

    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown = {
                key: serializers.ErrorDetail("Unknown field.", code="UNKNOWN_FIELD")
                for key in data
                if key not in self.fields
            }
            if unknown:
                raise serializers.ValidationError(unknown)
        return super().to_internal_value(data)
