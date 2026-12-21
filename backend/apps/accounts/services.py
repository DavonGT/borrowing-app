"""Account lifecycle, mobile token, and authentication services."""

import hashlib
import math
import secrets
import time
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from apps.accounts.authorization import has_role
from apps.accounts.constants import ROLE_ADMIN
from apps.accounts.models import (
    Account,
    AuthAccessToken,
    AuthenticationThrottle,
    AuthRefreshToken,
    AuthSession,
)
from apps.audit.services import create_event
from config.api_errors import ApiError

ACCESS_LIFETIME = timedelta(minutes=15)
REFRESH_LIFETIME = timedelta(days=7)
LOCK_WINDOW = timedelta(minutes=15)
LOCK_DURATION = timedelta(minutes=15)
MAX_FAILURES = 5
_DUMMY_HASH = make_password("not-a-real-account-password")


def hash_token(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _new_token():
    return secrets.token_urlsafe(32)


def _key_hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _throttle_keys(username, account, source):
    account_key = f"account:{account.id}" if account else f"username:{username.strip().lower()}"
    return [("ACCOUNT", _key_hash(account_key)), ("SOURCE", _key_hash(source or "unknown"))]


def _locked_seconds_for(entries, now):
    longest = 0
    for scope, key_hash in entries:
        row = AuthenticationThrottle.objects.filter(scope=scope, key_hash=key_hash).first()
        if row and row.locked_until and row.locked_until > now:
            longest = max(longest, math.ceil((row.locked_until - now).total_seconds()))
    return longest


def _locked_seconds(username, account, source, now):
    return _locked_seconds_for(_throttle_keys(username, account, source), now)


def _record_failure_for(entries, now):
    lock_seconds = 0
    max_failures = 0
    for scope, key_hash in entries:
        row, _ = AuthenticationThrottle.objects.select_for_update().get_or_create(
            scope=scope, key_hash=key_hash, defaults={"window_started_at": now})
        if row.window_started_at <= now - LOCK_WINDOW:
            row.window_started_at = now
            row.failure_count = 0
            row.locked_until = None
        row.failure_count += 1
        max_failures = max(max_failures, row.failure_count)
        if row.failure_count >= MAX_FAILURES:
            row.locked_until = now + LOCK_DURATION
            lock_seconds = max(lock_seconds, int(LOCK_DURATION.total_seconds()))
        row.save()
    return lock_seconds, max_failures


def _record_failure(username, account, source, now):
    return _record_failure_for(_throttle_keys(username, account, source), now)


def _clear_failures_for(entries):
    for scope, key_hash in entries:
        AuthenticationThrottle.objects.filter(scope=scope, key_hash=key_hash).delete()


def _clear_failures(username, account, source):
    _clear_failures_for(_throttle_keys(username, account, source))


def _refresh_throttle_keys(source, token=None):
    entries = [("REFRESH_SOURCE", _key_hash(f"source:{source or 'unknown'}"))]
    if token is not None and token.session_id:
        entries.append(("REFRESH_SESSION", _key_hash(f"session:{token.session_id}")))
        entries.append(("REFRESH_ACCOUNT", _key_hash(f"account:{token.session.account_id}")))
    return entries


def _rate_limited(seconds):
    return ApiError(
        code="RATE_LIMITED",
        message="Too many failed attempts. Try again later.",
        status_code=429,
        headers={"Retry-After": str(max(1, seconds))},
    )


def _invalidate_access_tokens(session, now):
    AuthAccessToken.objects.filter(session=session, revoked_at__isnull=True).update(revoked_at=now)


def revoke_session(session, reason, now=None):
    now = now or timezone.now()
    AuthSession.objects.filter(pk=session.pk, revoked_at__isnull=True).update(
        revoked_at=now, revoke_reason=reason)
    session.revoked_at = session.revoked_at or now
    session.revoke_reason = session.revoke_reason or reason
    _invalidate_access_tokens(session, now)
    AuthRefreshToken.objects.filter(session=session, revoked_at__isnull=True).update(revoked_at=now)


def revoke_account_sessions(account, reason, now=None):
    now = now or timezone.now()
    session_ids = list(
        AuthSession.objects.filter(account=account, revoked_at__isnull=True)
        .values_list("id", flat=True)
    )
    if not session_ids:
        return
    AuthSession.objects.filter(id__in=session_ids, revoked_at__isnull=True).update(
        revoked_at=now, revoke_reason=reason)
    AuthAccessToken.objects.filter(
        session_id__in=session_ids, revoked_at__isnull=True).update(revoked_at=now)
    AuthRefreshToken.objects.filter(
        session_id__in=session_ids, revoked_at__isnull=True).update(revoked_at=now)


def _create_session_tokens(account, now):
    session = AuthSession.objects.create(
        account=account,
        refresh_expires_at=now + REFRESH_LIFETIME,
        created_at=now,
        last_used_at=now,
    )
    access_raw = _new_token()
    access = AuthAccessToken.objects.create(
        session=session,
        token_hash=hash_token(access_raw),
        issued_at=now,
        expires_at=now + ACCESS_LIFETIME,
    )
    refresh_raw = _new_token()
    refresh = AuthRefreshToken.objects.create(
        session=session,
        token_hash=hash_token(refresh_raw),
        issued_at=now,
        expires_at=session.refresh_expires_at,
    )
    return session, access, access_raw, refresh, refresh_raw


def authenticate_mobile(username, password, source="", request_id=None):
    now = timezone.now()
    account = Account.objects.filter(username__iexact=username.strip()).first()
    locked = _locked_seconds(username, account, source, now)
    if locked:
        raise _rate_limited(locked)

    if account is not None:
        valid = account.check_password(password)
    else:
        check_password(password, _DUMMY_HASH)
        valid = False

    if not valid:
        with transaction.atomic():
            lock_seconds, failures = _record_failure(username, account, source, now)
            create_event(
                action="AUTHENTICATION_FAILED",
                target_type="ACCOUNT",
                target_id=account.id if account else None,
                result="FAILURE",
                actor=account,
                actor_role_snapshot=account.role if account else "UNKNOWN",
                reason="INVALID_CREDENTIALS",
                request_correlation_id=request_id,
            )
        delay = getattr(settings, "AUTH_PROGRESSIVE_DELAY_BASE_SECONDS", 0.25) * min(failures, 5)
        if delay:
            time.sleep(delay)
        if lock_seconds:
            raise _rate_limited(lock_seconds)
        raise ApiError(
            code="INVALID_CREDENTIALS",
            message="Invalid username or password.",
            status_code=401,
        )

    _clear_failures(username, account, source)

    if not account.is_active:
        from apps.accounts.web_session import revoke_web_sessions
        with transaction.atomic():
            revoke_account_sessions(account, "DEACTIVATED", now)
            revoke_web_sessions(account.id)
            create_event(
                action="AUTHENTICATION_FAILED",
                target_type="ACCOUNT",
                target_id=account.id,
                result="FAILURE",
                actor=account,
                reason="ACCOUNT_INACTIVE",
                request_correlation_id=request_id,
            )
        raise ApiError(
            code="ACCOUNT_INACTIVE",
            message="Account is not active — contact department staff.",
            status_code=403,
        )

    if account.role == ROLE_ADMIN:
        create_event(
            action="AUTHENTICATION_FAILED",
            target_type="ACCOUNT",
            target_id=account.id,
            result="DENIED",
            actor=account,
            reason="ADMIN_MOBILE_NOT_PERMITTED",
            request_correlation_id=request_id,
        )
        raise ApiError(
            code="ADMIN_MOBILE_NOT_PERMITTED",
            message="Administrators sign in through the web interface.",
            status_code=403,
        )

    with transaction.atomic():
        session, access, access_raw, refresh, refresh_raw = _create_session_tokens(account, now)
        account.last_login_at = now
        account.updated_at = now
        account.save(update_fields=["last_login", "updated_at"])
        create_event(
            action="AUTHENTICATION_SUCCEEDED",
            target_type="ACCOUNT",
            target_id=account.id,
            result="SUCCESS",
            actor=account,
            reason="PASSWORD_MOBILE",
            request_correlation_id=request_id,
        )
    return {
        "session": session,
        "account": account,
        "access_token": access_raw,
        "refresh_token": refresh_raw,
        "access": access,
        "refresh": refresh,
    }


def refresh_mobile_tokens(raw_refresh_token, request_id=None, source=""):
    now = timezone.now()
    source_entries = _refresh_throttle_keys(source)
    locked = _locked_seconds_for(source_entries, now)
    if locked:
        raise _rate_limited(locked)
    error = None
    result = None
    with transaction.atomic():
        token = (
            AuthRefreshToken.objects.select_for_update()
            .select_related("session__account")
            .filter(token_hash=hash_token(raw_refresh_token))
            .first()
        )
        entries = _refresh_throttle_keys(source, token)
        if token is not None:
            locked = _locked_seconds_for(entries, now)
            if locked:
                error = _rate_limited(locked)
        if error is None and token is None:
            create_event(
                action="AUTHENTICATION_FAILED",
                target_type="AUTH_SESSION",
                result="FAILURE",
                actor=None,
                actor_role_snapshot="UNKNOWN",
                reason="INVALID_REFRESH_TOKEN",
                request_correlation_id=request_id,
            )
            error = ApiError(
                code="INVALID_REFRESH_TOKEN", message="Refresh token is invalid.", status_code=401)
        elif error is None:
            session = token.session
            account = session.account
            if token.rotated_at is not None:
                if token.reuse_detected_at is None:
                    token.reuse_detected_at = now
                    token.save(update_fields=["reuse_detected_at"])
                revoke_session(session, "REUSE_DETECTED", now)
                create_event(
                    action="AUTHENTICATION_FAILED",
                    target_type="AUTH_SESSION",
                    target_id=session.id,
                    result="FAILURE",
                    actor=account,
                    reason="REFRESH_TOKEN_REUSE",
                    request_correlation_id=request_id,
                )
                error = ApiError(
                    code="INVALID_REFRESH_TOKEN", message="Refresh token is invalid.", status_code=401)
            elif token.revoked_at is not None or session.revoked_at is not None:
                create_event(
                    action="AUTHENTICATION_FAILED",
                    target_type="AUTH_SESSION",
                    target_id=session.id,
                    result="FAILURE",
                    actor=account,
                    reason="REVOKED_REFRESH_TOKEN",
                    request_correlation_id=request_id,
                )
                error = ApiError(
                    code="INVALID_REFRESH_TOKEN", message="Refresh token is invalid.", status_code=401)
            elif now >= token.expires_at or now >= session.refresh_expires_at:
                revoke_session(session, "EXPIRED", now)
                create_event(
                    action="AUTHENTICATION_FAILED",
                    target_type="AUTH_SESSION",
                    target_id=session.id,
                    result="FAILURE",
                    actor=account,
                    reason="REFRESH_TOKEN_EXPIRED",
                    request_correlation_id=request_id,
                )
                error = ApiError(
                    code="REFRESH_TOKEN_EXPIRED",
                    message="Refresh token has expired; sign in again.",
                    status_code=401,
                )
            elif not account.is_active:
                revoke_session(session, "DEACTIVATED", now)
                create_event(
                    action="AUTHENTICATION_FAILED",
                    target_type="AUTH_SESSION",
                    target_id=session.id,
                    result="FAILURE",
                    actor=account,
                    reason="ACCOUNT_INACTIVE",
                    request_correlation_id=request_id,
                )
                error = ApiError(
                    code="ACCOUNT_INACTIVE",
                    message="Account is not active — contact department staff.",
                    status_code=403,
                )
            elif account.role == ROLE_ADMIN:
                revoke_session(session, "ADMIN_ACTION", now)
                create_event(
                    action="AUTHENTICATION_FAILED",
                    target_type="AUTH_SESSION",
                    target_id=session.id,
                    result="DENIED",
                    actor=account,
                    reason="ADMIN_MOBILE_NOT_PERMITTED",
                    request_correlation_id=request_id,
                )
                error = ApiError(
                    code="ADMIN_MOBILE_NOT_PERMITTED",
                    message="Administrators sign in through the web interface.",
                    status_code=403,
                )
            else:
                _invalidate_access_tokens(session, now)
                access_raw = _new_token()
                access = AuthAccessToken.objects.create(
                    session=session,
                    token_hash=hash_token(access_raw),
                    issued_at=now,
                    expires_at=now + ACCESS_LIFETIME,
                )
                token.rotated_at = now
                token.save(update_fields=["rotated_at"])
                refresh_raw = _new_token()
                new_refresh = AuthRefreshToken.objects.create(
                    session=session,
                    token_hash=hash_token(refresh_raw),
                    issued_at=now,
                    expires_at=min(now + REFRESH_LIFETIME, session.refresh_expires_at),
                )
                token.replaced_by = new_refresh
                token.save(update_fields=["replaced_by"])
                session.last_used_at = now
                session.save(update_fields=["last_used_at"])
                _clear_failures_for(entries)
                result = {
                    "session": session,
                    "account": account,
                    "access_token": access_raw,
                    "refresh_token": refresh_raw,
                    "access": access,
                    "refresh": new_refresh,
                }
        if error is not None and error.api_code != "RATE_LIMITED":
            lock_seconds, _ = _record_failure_for(entries, now)
            if lock_seconds:
                error = _rate_limited(lock_seconds)
    if error is not None:
        raise error
    return result

def logout_session(session, now=None, request_id=None):
    now = now or timezone.now()
    account = session.account
    with transaction.atomic():
        revoke_session(session, "LOGOUT", now)
        create_event(
            action="LOGOUT",
            target_type="ACCOUNT",
            target_id=account.id,
            result="SUCCESS",
            actor=account,
            reason="MOBILE_LOGOUT",
            request_correlation_id=request_id,
        )


def deactivate_account(account, actor, reason=None):
    if not has_role(actor, ROLE_ADMIN):
        raise ApiError(
            code="ADMIN_REQUIRED", message="Administrator access is required.", status_code=403)
    if not account.is_active:
        return account
    now = timezone.now()
    from apps.accounts.web_session import revoke_web_sessions
    with transaction.atomic():
        before = {"is_active": True, "deactivated_at": None}
        account.is_active = False
        account.deactivated_at = now
        account.updated_at = now
        account.save(update_fields=["is_active", "deactivated_at", "updated_at"])
        revoke_account_sessions(account, "DEACTIVATED", now)
        revoke_web_sessions(account.id)
        create_event(
            action="ACCOUNT_DEACTIVATED",
            target_type="ACCOUNT",
            target_id=account.id,
            result="SUCCESS",
            actor=actor,
            before_values=before,
            after_values={"is_active": False, "deactivated_at": now.isoformat()},
            reason=reason,
        )
    return account
