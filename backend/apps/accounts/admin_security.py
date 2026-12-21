"""Administrator MFA, password-reset, and user-management services.

All state changes happen here; views and templates only call these functions.
"""
from __future__ import annotations

import hashlib
import math
import secrets
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts import totp
from apps.accounts.authorization import has_role
from apps.accounts.constants import (
    ROLE_ADMIN,
    ROLE_CHOICES,
    ROLE_EXTERNAL_BORROWER,
    ROLE_STAFF,
    ROLE_TO_BORROWER_TYPE,
    STAFF_PERMISSION_CODES,
)
from apps.accounts.crypto import decrypt_secret, encrypt_secret
from apps.accounts.models import (
    Account,
    AuthenticationThrottle,
    MfaCredential,
    MfaRecoveryCode,
    PasswordResetToken,
    StaffPermission,
)
from apps.accounts.password_policy import validate_password_for_account
from apps.accounts.services import (
    _clear_failures,
    _key_hash,
    _locked_seconds,
    _rate_limited,
    _record_failure,
    hash_token,
    revoke_account_sessions,
)
from apps.accounts.web_session import revoke_web_sessions
from apps.audit.services import create_event
from config.api_errors import ApiError

RESET_TOKEN_LIFETIME = timedelta(minutes=30)
RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _validation_error(field, message):
    return ApiError(
        code="VALIDATION_ERROR",
        message="Request validation failed.",
        details=[{"field": field, "message": message}],
        status_code=400,
    )


def _require_active_admin(actor):
    if actor is None or not actor.is_active or not has_role(actor, ROLE_ADMIN):
        raise ApiError(
            code="ADMIN_REQUIRED", message="Administrator access is required.", status_code=403)


def _normalize_recovery_code(raw):
    return (raw or "").strip().upper().replace("-", "").replace(" ", "")


def _new_recovery_codes():
    raw_codes = []
    hashes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(8))
        raw_codes.append(f"{raw[:4]}-{raw[4:]}")
        hashes.append(hash_token(raw))
    return raw_codes, hashes


def _issue_recovery_codes(account):
    MfaRecoveryCode.objects.filter(account=account).delete()
    raw_codes, hashes = _new_recovery_codes()
    MfaRecoveryCode.objects.bulk_create(
        [MfaRecoveryCode(account=account, code_hash=h) for h in hashes])
    return raw_codes


def authenticate_web_password(username, password, source="", request_id=None):
    """Step 1 of administration-interface login (password only).

    Returns {"stage": "enroll" | "challenge" | "session", "account": account}.
    """
    now = timezone.now()
    account = Account.objects.filter(username__iexact=(username or "").strip()).first()
    locked = _locked_seconds(username or "", account, source, now)
    if locked:
        raise _rate_limited(locked)

    if account is not None:
        valid = account.check_password(password)
    else:
        from apps.accounts.services import _DUMMY_HASH
        from django.contrib.auth.hashers import check_password
        check_password(password or "", _DUMMY_HASH)
        valid = False

    if not valid:
        error = None
        with transaction.atomic():
            lock_seconds, _ = _record_failure(username or "", account, source, now)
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
        if lock_seconds:
            raise _rate_limited(lock_seconds)
        raise ApiError(
            code="INVALID_CREDENTIALS",
            message="Invalid username or password.",
            status_code=401,
        )

    _clear_failures(username or "", account, source)

    if not account.is_active:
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

    if account.role not in (ROLE_ADMIN, ROLE_STAFF):
        with transaction.atomic():
            create_event(
                action="AUTHENTICATION_FAILED",
                target_type="ACCOUNT",
                target_id=account.id,
                result="DENIED",
                actor=account,
                reason="ROLE_NOT_PERMITTED",
                request_correlation_id=request_id,
            )
        raise ApiError(
            code="PERMISSION_DENIED",
            message="This account cannot sign in to the administration interface.",
            status_code=403,
        )

    if account.role == ROLE_ADMIN:
        credential = MfaCredential.objects.filter(account=account).first()
        if credential is None or credential.confirmed_at is None:
            return {"stage": "enroll", "account": account}
        return {"stage": "challenge", "account": account}

    with transaction.atomic():
        account.last_login_at = now
        account.save(update_fields=["last_login", "updated_at"])
        create_event(
            action="AUTHENTICATION_SUCCEEDED",
            target_type="ACCOUNT",
            target_id=account.id,
            result="SUCCESS",
            actor=account,
            reason="PASSWORD_WEB",
            request_correlation_id=request_id,
        )
    return {"stage": "session", "account": account}


def start_mfa_enrollment(account, request_id=None):
    """Create or restart a pending TOTP credential; returns secret shown once."""
    if not account.is_active or account.role != ROLE_ADMIN:
        raise ApiError(code="ADMIN_REQUIRED", message="Administrator access is required.",
                       status_code=403)
    existing = MfaCredential.objects.filter(account=account).first()
    if existing and existing.confirmed_at is not None:
        raise ApiError(code="MFA_ALREADY_ENROLLED", message="MFA is already enrolled.",
                       status_code=409)
    secret_bytes = totp.generate_secret_bytes()
    encoded = totp.encode_secret(secret_bytes)
    MfaCredential.objects.update_or_create(
        account=account,
        defaults={
            "secret_encrypted": encrypt_secret(encoded.encode("ascii")),
            "confirmed_at": None,
            "last_used_step": None,
        },
    )
    MfaRecoveryCode.objects.filter(account=account).delete()
    return {
        "secret": encoded,
        "provisioning_uri": totp.provisioning_uri(encoded, account.username),
    }


def confirm_mfa_enrollment(account, code, source="", request_id=None):
    """Verify the first valid TOTP code, confirm enrollment, and return recovery codes once."""
    if not account.is_active or account.role != ROLE_ADMIN:
        raise ApiError(code="ADMIN_REQUIRED", message="Administrator access is required.",
                       status_code=403)
    credential = MfaCredential.objects.filter(account=account, confirmed_at__isnull=True).first()
    if credential is None:
        raise _validation_error("code", "No pending MFA enrollment.")
    encoded = decrypt_secret(credential.secret_encrypted).decode("ascii")
    step = totp.verify_code(encoded, code)
    if step is None:
        now = timezone.now()
        with transaction.atomic():
            lock_seconds, _ = _record_failure(account.username, account, source, now)
            create_event(
                action="AUTHENTICATION_FAILED",
                target_type="ACCOUNT",
                target_id=account.id,
                result="FAILURE",
                actor=account,
                reason="INVALID_MFA_ENROLLMENT_CODE",
                request_correlation_id=request_id,
            )
        if lock_seconds:
            raise _rate_limited(lock_seconds)
        raise _validation_error("code", "Invalid authentication code.")

    raw_codes = []
    with transaction.atomic():
        locked = MfaCredential.objects.select_for_update().get(pk=credential.pk)
        if locked.confirmed_at is not None:
            raise ApiError(code="MFA_ALREADY_ENROLLED", message="MFA is already enrolled.",
                           status_code=409)
        locked.confirmed_at = timezone.now()
        locked.last_used_step = step
        locked.save(update_fields=["confirmed_at", "last_used_step", "updated_at"])
        raw_codes = _issue_recovery_codes(account)
        create_event(
            action="MFA_ENROLLED",
            target_type="ACCOUNT",
            target_id=account.id,
            result="SUCCESS",
            actor=account,
            reason="TOTP_ENROLLED",
            request_correlation_id=request_id,
        )
    _clear_failures(account.username, account, source)
    return raw_codes


def verify_mfa_login(account, raw_code, source="", request_id=None):
    """Verify TOTP or single-use recovery code for an ADMIN web login."""
    if not account.is_active or account.role != ROLE_ADMIN:
        raise ApiError(code="ADMIN_REQUIRED", message="Administrator access is required.",
                       status_code=403)
    now = timezone.now()
    locked = _locked_seconds(account.username, account, source, now)
    if locked:
        raise _rate_limited(locked)
    credential = MfaCredential.objects.filter(account=account, confirmed_at__isnull=False).first()
    if credential is None:
        raise ApiError(code="MFA_ENROLLMENT_REQUIRED", message="MFA enrollment is required.",
                       status_code=403)

    code = (raw_code or "").strip()
    method = None
    error = None
    with transaction.atomic():
        locked_cred = MfaCredential.objects.select_for_update().get(pk=credential.pk)
        if len(code) == totp.DIGITS and code.isdigit():
            encoded = decrypt_secret(locked_cred.secret_encrypted).decode("ascii")
            step = totp.verify_code(encoded, code, now=now.timestamp())
            if step is not None and (
                    locked_cred.last_used_step is None or step > locked_cred.last_used_step):
                locked_cred.last_used_step = step
                locked_cred.save(update_fields=["last_used_step", "updated_at"])
                method = "TOTP"
            else:
                error = "INVALID_MFA_CODE"
        else:
            normalized = _normalize_recovery_code(code)
            if len(normalized) == 8:
                recovery = (
                    MfaRecoveryCode.objects.select_for_update()
                    .filter(account=account, code_hash=hash_token(normalized), used_at__isnull=True)
                    .first()
                )
                if recovery is not None:
                    recovery.used_at = now
                    recovery.save(update_fields=["used_at"])
                    method = "RECOVERY_CODE"
                else:
                    error = "INVALID_RECOVERY_CODE"
            else:
                error = "INVALID_MFA_CODE"

        if method is not None:
            _clear_failures(account.username, account, source)
            account.last_login_at = now
            account.save(update_fields=["last_login", "updated_at"])
            create_event(
                action="AUTHENTICATION_SUCCEEDED",
                target_type="ACCOUNT",
                target_id=account.id,
                result="SUCCESS",
                actor=account,
                reason=method,
                request_correlation_id=request_id,
            )
        else:
            lock_seconds, _ = _record_failure(account.username, account, source, now)
            create_event(
                action="AUTHENTICATION_FAILED",
                target_type="ACCOUNT",
                target_id=account.id,
                result="FAILURE",
                actor=account,
                reason=error,
                request_correlation_id=request_id,
            )
            error = _rate_limited(lock_seconds) if lock_seconds else ApiError(
                code="INVALID_MFA_CODE",
                message="Invalid authentication code.",
                status_code=401,
            )
    if error is not None:
        raise error
    return {"method": method}


def reset_mfa_enrollment(actor, target, reason, request_id=None):
    """Another administrator resets a lost authenticator; forces re-enrollment."""
    _require_active_admin(actor)
    if not (reason or "").strip():
        raise _validation_error("reason", "A reason is required.")
    if target.role != ROLE_ADMIN:
        raise _validation_error("target", "MFA reset applies only to administrator accounts.")
    if target.id == actor.id:
        raise ApiError(
            code="SELF_MFA_RESET_NOT_PERMITTED",
            message="Another administrator must reset your authenticator.",
            status_code=403,
        )
    with transaction.atomic():
        MfaCredential.objects.filter(account=target).delete()
        MfaRecoveryCode.objects.filter(account=target).delete()
        revoke_web_sessions(target.id)
        create_event(
            action="MFA_ENROLLMENT_RESET",
            target_type="ACCOUNT",
            target_id=target.id,
            result="SUCCESS",
            actor=actor,
            before_values={"mfa_enrolled": True},
            after_values={"mfa_enrolled": False},
            reason=reason.strip(),
            request_correlation_id=request_id,
        )
    return target


def regenerate_recovery_codes(actor, target, reason="ADMIN_REGENERATED", request_id=None):
    _require_active_admin(actor)
    if not MfaCredential.objects.filter(account=target, confirmed_at__isnull=False).exists():
        raise _validation_error("target", "Account has no confirmed MFA enrollment.")
    with transaction.atomic():
        raw_codes = _issue_recovery_codes(target)
        create_event(
            action="MFA_RECOVERY_CODES_REGENERATED",
            target_type="ACCOUNT",
            target_id=target.id,
            result="SUCCESS",
            actor=actor,
            reason=(reason or "ADMIN_REGENERATED").strip(),
            request_correlation_id=request_id,
        )
    return raw_codes


# ---------------------------------------------------------------------------
# User administration and credential recovery
# ---------------------------------------------------------------------------

def create_account(actor, username, full_name, email=None, role=ROLE_EXTERNAL_BORROWER,
                   reason=None, request_id=None):
    """Create an account with an unusable password; the user sets a password via reset.

    ADMIN may create any role (reason required for ADMIN accounts). STAFF may create only
    EXTERNAL_BORROWER accounts (FR-AC-4). No operational authority is granted on enrollment.
    """
    if actor is None or not actor.is_active:
        raise ApiError(code="AUTHENTICATION_REQUIRED", message="Authentication required.",
                       status_code=401)
    is_admin = has_role(actor, ROLE_ADMIN)
    is_staff = has_role(actor, ROLE_STAFF)
    if not (is_admin or is_staff):
        raise ApiError(code="PERMISSION_DENIED", message="Account creation is not permitted.",
                       status_code=403)
    if not is_admin and role != ROLE_EXTERNAL_BORROWER:
        raise ApiError(
            code="PERMISSION_DENIED",
            message="Staff may create only external borrower accounts.",
            status_code=403,
        )
    if is_staff and not is_admin and role == ROLE_ADMIN:
        raise ApiError(code="PERMISSION_DENIED", message="Not permitted.", status_code=403)
    if role not in dict(ROLE_CHOICES):
        raise _validation_error("role", "Unknown role.")
    username = (username or "").strip()
    full_name = (full_name or "").strip()
    if not username:
        raise _validation_error("username", "Username is required.")
    if len(username) > 150:
        raise _validation_error("username", "Username is too long.")
    if not full_name:
        raise _validation_error("full_name", "Full name is required.")
    if len(full_name) > 200:
        raise _validation_error("full_name", "Full name is too long.")
    if role == ROLE_ADMIN and not (reason or "").strip():
        raise _validation_error("reason", "A reason is required to create an administrator.")
    if Account.objects.filter(username__iexact=username).exists():
        raise _validation_error("username", "An account with this username already exists.")

    with transaction.atomic():
        try:
            account = Account(
                username=username,
                full_name=full_name,
                email=(email or "").strip() or None,
                role=role,
                borrower_type=ROLE_TO_BORROWER_TYPE[role],
            )
            account.set_unusable_password()
            account.save()
        except IntegrityError:
            raise _validation_error("username", "An account with this username already exists.")
        create_event(
            action="ACCOUNT_CREATED",
            target_type="ACCOUNT",
            target_id=account.id,
            result="SUCCESS",
            actor=actor,
            after_values={
                "username": account.username,
                "full_name": account.full_name,
                "role": account.role,
                "borrower_type": account.borrower_type,
                "is_active": True,
            },
            reason=(reason or "").strip() or None,
            request_correlation_id=request_id,
        )
    return account


def _other_active_admin_exists(account):
    return Account.objects.filter(role=ROLE_ADMIN, is_active=True).exclude(pk=account.pk).exists()


def change_account_role(actor, target, new_role, reason=None, request_id=None):
    _require_active_admin(actor)
    if new_role not in dict(ROLE_CHOICES):
        raise _validation_error("role", "Unknown role.")
    if target.id == actor.id:
        raise ApiError(
            code="SELF_ROLE_CHANGE_NOT_PERMITTED",
            message="You cannot change your own role.",
            status_code=403,
        )
    if target.role == new_role:
        raise _validation_error("role", "Account already has this role.")
    if (new_role == ROLE_ADMIN or target.role == ROLE_ADMIN) and not (reason or "").strip():
        raise _validation_error("reason", "A reason is required for administrator role changes.")
    if target.role == ROLE_ADMIN and target.is_active and not _other_active_admin_exists(target):
        raise ApiError(
            code="LAST_ADMIN_REQUIRED",
            message="At least one active administrator must remain.",
            status_code=409,
        )
    now = timezone.now()
    old_role, old_type = target.role, target.borrower_type
    with transaction.atomic():
        target.role = new_role
        target.borrower_type = ROLE_TO_BORROWER_TYPE[new_role]
        target.updated_at = now
        target.save(update_fields=["role", "borrower_type", "updated_at"])
        revoked_codes = []
        if old_role == ROLE_STAFF and new_role != ROLE_STAFF:
            active = StaffPermission.objects.select_for_update().filter(
                account=target, revoked_at__isnull=True)
            for perm in active:
                perm.revoked_by = actor
                perm.revoked_at = now
                perm.revoke_reason = "ROLE_CHANGED"
                perm.save(update_fields=["revoked_by", "revoked_at", "revoke_reason"])
                revoked_codes.append(perm.permission_code)
                create_event(
                    action="PERMISSION_REVOKED",
                    target_type="ACCOUNT",
                    target_id=target.id,
                    result="SUCCESS",
                    actor=actor,
                    before_values={"permission_code": perm.permission_code, "active": True},
                    after_values={"permission_code": perm.permission_code, "active": False},
                    reason="ROLE_CHANGED",
                    request_correlation_id=request_id,
                )
        if old_role == ROLE_ADMIN and new_role != ROLE_ADMIN:
            MfaCredential.objects.filter(account=target).delete()
            MfaRecoveryCode.objects.filter(account=target).delete()
        revoke_account_sessions(target, "ADMIN_ACTION", now)
        revoke_web_sessions(target.id)
        create_event(
            action="ROLE_CHANGED",
            target_type="ACCOUNT",
            target_id=target.id,
            result="SUCCESS",
            actor=actor,
            before_values={"role": old_role, "borrower_type": old_type},
            after_values={
                "role": target.role,
                "borrower_type": target.borrower_type,
                "revoked_permissions": revoked_codes,
            },
            reason=(reason or "").strip() or None,
            request_correlation_id=request_id,
        )
    return target


def grant_staff_permission(actor, target, code, request_id=None):
    _require_active_admin(actor)
    if code not in STAFF_PERMISSION_CODES:
        raise _validation_error("permission_code", "Unknown permission code.")
    if target.role != ROLE_STAFF:
        raise _validation_error("target", "Permissions may only be granted to STAFF accounts.")
    if target.id == actor.id:
        raise ApiError(code="SELF_GRANT_NOT_PERMITTED", message="Self-grant is not permitted.",
                       status_code=403)
    if StaffPermission.objects.filter(account=target, permission_code=code,
                                      revoked_at__isnull=True).exists():
        raise ApiError(code="CONFLICT", message="Permission is already active.", status_code=409)
    with transaction.atomic():
        perm = StaffPermission.objects.create(
            account=target, permission_code=code, granted_by=actor)
        create_event(
            action="PERMISSION_GRANTED",
            target_type="ACCOUNT",
            target_id=target.id,
            result="SUCCESS",
            actor=actor,
            before_values={"permission_code": code, "active": False},
            after_values={"permission_code": code, "active": True, "grant_id": perm.id},
            request_correlation_id=request_id,
        )
    return perm


def revoke_staff_permission(actor, target, code, reason, request_id=None):
    _require_active_admin(actor)
    if not (reason or "").strip():
        raise _validation_error("reason", "A revocation reason is required.")
    perm = StaffPermission.objects.filter(
        account=target, permission_code=code, revoked_at__isnull=True).first()
    if perm is None:
        raise ApiError(code="NOT_FOUND", message="Active permission not found.", status_code=404)
    now = timezone.now()
    with transaction.atomic():
        perm.revoked_by = actor
        perm.revoked_at = now
        perm.revoke_reason = reason.strip()
        perm.save(update_fields=["revoked_by", "revoked_at", "revoke_reason"])
        create_event(
            action="PERMISSION_REVOKED",
            target_type="ACCOUNT",
            target_id=target.id,
            result="SUCCESS",
            actor=actor,
            before_values={"permission_code": code, "active": True},
            after_values={"permission_code": code, "active": False},
            reason=reason.strip(),
            request_correlation_id=request_id,
        )
    return perm


def unlock_account(actor, target, request_id=None):
    _require_active_admin(actor)
    with transaction.atomic():
        hashes = [
            _key_hash(f"account:{target.id}"),
            _key_hash(f"username:{target.username.lower()}"),
        ]
        removed = AuthenticationThrottle.objects.filter(
            scope__in=["ACCOUNT", "REFRESH_ACCOUNT"],
            key_hash__in=hashes,
        ).delete()[0]
        create_event(
            action="ACCOUNT_UNLOCKED",
            target_type="ACCOUNT",
            target_id=target.id,
            result="SUCCESS",
            actor=actor,
            after_values={"locks_cleared": bool(removed)},
            request_correlation_id=request_id,
        )
    return bool(removed)


def initiate_password_reset(actor, target, request_id=None):
    _require_active_admin(actor)
    now = timezone.now()
    raw_token = secrets.token_urlsafe(32)
    expires_at = now + RESET_TOKEN_LIFETIME
    with transaction.atomic():
        PasswordResetToken.objects.filter(account=target, used_at__isnull=True).update(used_at=now)
        PasswordResetToken.objects.create(
            account=target,
            token_hash=hash_token(raw_token),
            created_by=actor,
            created_at=now,
            expires_at=expires_at,
        )
        create_event(
            action="PASSWORD_RESET_INITIATED",
            target_type="ACCOUNT",
            target_id=target.id,
            result="SUCCESS",
            actor=actor,
            reason="ADMIN_INITIATED",
            request_correlation_id=request_id,
        )
    return {"token": raw_token, "expires_at": expires_at}


def _audit_reset_failure(account, reason, request_id, result="FAILURE"):
    with transaction.atomic():
        create_event(
            action="AUTHENTICATION_FAILED",
            target_type="ACCOUNT",
            target_id=account.id if account else None,
            result=result,
            actor=account,
            actor_role_snapshot=account.role if account else "UNKNOWN",
            reason=reason,
            request_correlation_id=request_id,
        )


def complete_password_reset(raw_token, new_password, request_id=None):
    token_hash = hash_token((raw_token or "").strip())
    now = timezone.now()
    error = None
    account = None
    token = None
    validation_messages = []

    with transaction.atomic():
        token = (
            PasswordResetToken.objects.select_for_update()
            .select_related("account")
            .filter(token_hash=token_hash)
            .first()
        )
        if token is None:
            error = ApiError(
                code="INVALID_RESET_TOKEN",
                message="This reset link or token is invalid or has expired.",
                status_code=400,
            )
        else:
            account = Account.objects.select_for_update().get(pk=token.account_id)
            if token.used_at is not None:
                _audit_reset_failure(account, "RESET_TOKEN_REUSED", request_id)
                error = ApiError(
                    code="INVALID_RESET_TOKEN",
                    message="This reset link or token is invalid or has expired.",
                    status_code=400,
                )
            elif token.expires_at <= now:
                _audit_reset_failure(account, "RESET_TOKEN_EXPIRED", request_id)
                error = ApiError(
                    code="INVALID_RESET_TOKEN",
                    message="This reset link or token is invalid or has expired.",
                    status_code=400,
                )
            else:
                from django.core.exceptions import ValidationError
                try:
                    validate_password_for_account(new_password, account)
                except ValidationError as exc:
                    validation_messages = list(exc.messages)
                    _audit_reset_failure(account, "PASSWORD_POLICY_REJECTED", request_id)
                    error = ApiError(
                        code="VALIDATION_ERROR",
                        message="Request validation failed.",
                        details=[{"field": "new_password", "message": m}
                                 for m in validation_messages],
                        status_code=400,
                    )
                if error is None:
                    account.set_password(new_password)
                    account.updated_at = now
                    account.save(update_fields=["password", "updated_at"])
                    token.used_at = now
                    token.save(update_fields=["used_at"])
                    revoke_account_sessions(account, "PASSWORD_CHANGE", now)
                    revoke_web_sessions(account.id)
                    create_event(
                        action="PASSWORD_RESET_COMPLETED",
                        target_type="ACCOUNT",
                        target_id=account.id,
                        result="SUCCESS",
                        actor=account,
                        reason="ADMIN_INITIATED_RESET",
                        request_correlation_id=request_id,
                    )
    if error is not None:
        if token is None:
            _audit_reset_failure(None, "INVALID_RESET_TOKEN", request_id)
        raise error
    return account
