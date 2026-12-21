"""HTTP API views for authentication, sessions, and the current account."""

from datetime import timezone as dt_timezone

from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers import LoginSerializer, RefreshSerializer, UserSerializer
from apps.accounts import services


def format_timestamp(value):
    return value.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def token_payload(result):
    return {
        "access_token": result["access_token"],
        "token_type": "Bearer",
        "expires_at": format_timestamp(result["access"].expires_at),
        "refresh_token": result["refresh_token"],
        "refresh_expires_at": format_timestamp(result["refresh"].expires_at),
    }


def _with_token_expiry(response, expires_at):
    response["X-Token-Expires-At"] = format_timestamp(expires_at)
    return response


def _client_source(request):
    return request.META.get("REMOTE_ADDR", "") or "unknown"


class LoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        result = services.authenticate_mobile(
            username=data["username"],
            password=data["password"],
            source=_client_source(request),
            request_id=getattr(request, "request_id", None),
        )
        payload = token_payload(result)
        payload["user"] = UserSerializer(result["account"]).data
        return _with_token_expiry(Response(payload), result["access"].expires_at)


class RefreshView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = services.refresh_mobile_tokens(
            serializer.validated_data["refresh_token"],
            request_id=getattr(request, "request_id", None),
            source=_client_source(request),
        )
        return _with_token_expiry(
            Response(token_payload(result)), result["access"].expires_at)


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(UserSerializer(request.user).data)


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        services.logout_session(
            request.auth.session, request_id=getattr(request, "request_id", None))
        return Response(status=status.HTTP_204_NO_CONTENT)
