"""Bearer access-token authentication for the mobile API."""

from django.db import transaction
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication

from apps.accounts.models import AuthAccessToken
from apps.accounts.services import hash_token, revoke_session
from apps.accounts.constants import ROLE_ADMIN
from apps.audit.services import create_event
from config.api_errors import ApiError


class BearerTokenAuthentication(BaseAuthentication):
    """Authenticate opaque bearer access tokens backed by a server-side session."""

    keyword = "Bearer"

    def authenticate(self, request):
        header = request.headers.get("Authorization")
        if not header:
            return None
        parts = header.split()
        if len(parts) != 2 or parts[0] != self.keyword or not parts[1]:
            raise ApiError(
                code="AUTHENTICATION_REQUIRED",
                message="Authentication is required.",
                status_code=401,
            )
        raw_token = parts[1]
        now = timezone.now()
        token = (
            AuthAccessToken.objects.select_related("session__account")
            .filter(token_hash=hash_token(raw_token))
            .first()
        )
        if token is None or token.revoked_at is not None or token.session.revoked_at is not None:
            raise ApiError(
                code="INVALID_TOKEN", message="Access token is invalid.", status_code=401)
        if now >= token.expires_at:
            raise ApiError(
                code="TOKEN_EXPIRED", message="Access token has expired.", status_code=401)
        session = token.session
        account = session.account
        if not account.is_active:
            with transaction.atomic():
                revoke_session(session, "DEACTIVATED", now)
                create_event(
                    action="AUTHENTICATION_FAILED",
                    target_type="AUTH_SESSION",
                    target_id=session.id,
                    result="FAILURE",
                    actor=account,
                    reason="ACCOUNT_INACTIVE",
                    request_correlation_id=getattr(request, "request_id", None),
                )
            raise ApiError(
                code="ACCOUNT_INACTIVE",
                message="Account is not active — contact department staff.",
                status_code=403,
            )
        if account.role == ROLE_ADMIN:
            with transaction.atomic():
                revoke_session(session, "ADMIN_ACTION", now)
                create_event(
                    action="AUTHENTICATION_FAILED",
                    target_type="AUTH_SESSION",
                    target_id=session.id,
                    result="DENIED",
                    actor=account,
                    reason="ADMIN_MOBILE_NOT_PERMITTED",
                    request_correlation_id=getattr(request, "request_id", None),
                )
            raise ApiError(
                code="ADMIN_MOBILE_NOT_PERMITTED",
                message="Administrators sign in through the web interface.",
                status_code=403,
            )
        session.last_used_at = now
        session.save(update_fields=["last_used_at"])
        request.auth_expires_at = token.expires_at
        original = getattr(request, "_request", None)
        if original is not None:
            original.auth_expires_at = token.expires_at
        return (account, token)

    def authenticate_header(self, request):
        return "Bearer"
