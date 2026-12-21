"""Account, authentication, and session API serializers."""

from rest_framework import serializers

from config.serializers import StrictSerializer


class UserSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    username = serializers.CharField(read_only=True)
    full_name = serializers.CharField(read_only=True)
    email = serializers.SerializerMethodField()
    role = serializers.CharField(read_only=True)
    borrower_type = serializers.CharField(read_only=True)
    is_active = serializers.BooleanField(read_only=True)
    permissions = serializers.SerializerMethodField()

    def get_email(self, account):
        return account.email or None

    def get_permissions(self, account):
        return account.effective_permissions()


class LoginSerializer(StrictSerializer):
    username = serializers.CharField(max_length=150, allow_blank=False)
    password = serializers.CharField(
        max_length=1024, allow_blank=False, trim_whitespace=False, write_only=True)


class RefreshSerializer(StrictSerializer):
    refresh_token = serializers.CharField(
        max_length=512, allow_blank=False, trim_whitespace=False, write_only=True)
