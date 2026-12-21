"""Django-session helpers for the server-rendered administration surface.

Sessions are created only after password (+ MFA for ADMIN) verification, rotated with
cycle_key(), expire after 30 minutes idle or 8 hours absolute, and store no secrets.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.contrib.sessions.models import Session
from django.utils import timezone

IDLE_TIMEOUT = timedelta(minutes=30)
ABSOLUTE_TIMEOUT = timedelta(hours=8)

PREAUTH_ACCOUNT_KEY = "web_preauth_account_id"
PREAUTH_STAGE_KEY = "web_preauth_stage"
ENROLL_SECRET_KEY = "web_enroll_secret"
ENROLL_SECRET_SHOWN_KEY = "web_enroll_secret_shown"
RECOVERY_CODES_KEY = "web_recovery_codes_once"
RESET_TOKEN_KEY = "web_reset_token_once"

ACCOUNT_KEY = "web_account_id"
LOGIN_AT_KEY = "web_login_at"
LAST_SEEN_KEY = "web_last_seen"
MFA_VERIFIED_KEY = "web_mfa_verified"


def start_web_session(request, account, mfa_verified=False):
    request.session.cycle_key()
    now = timezone.now()
    request.session[ACCOUNT_KEY] = account.id
    request.session[LOGIN_AT_KEY] = now.isoformat()
    request.session[LAST_SEEN_KEY] = now.isoformat()
    request.session[MFA_VERIFIED_KEY] = bool(mfa_verified)
    for key in (PREAUTH_ACCOUNT_KEY, PREAUTH_STAGE_KEY, ENROLL_SECRET_KEY,
                ENROLL_SECRET_SHOWN_KEY, RECOVERY_CODES_KEY, "web_enroll_uri"):
        request.session.pop(key, None)


def clear_preauth(request):
    for key in (PREAUTH_ACCOUNT_KEY, PREAUTH_STAGE_KEY, ENROLL_SECRET_KEY,
                ENROLL_SECRET_SHOWN_KEY, RECOVERY_CODES_KEY, "web_enroll_uri"):
        request.session.pop(key, None)


def end_web_session(request):
    request.session.flush()


def revoke_web_sessions(account_id):
    """Delete server-side Django sessions belonging to the given account id."""
    for session in Session.objects.all().iterator():
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if data.get(ACCOUNT_KEY) == account_id:
            session.delete()


def resolve_web_account(request):
    """Return the active account bound to this session, enforcing idle/absolute/MFA rules."""
    from apps.accounts.models import Account, MfaCredential

    account_id = request.session.get(ACCOUNT_KEY)
    if not account_id:
        return None
    try:
        login_at = datetime.fromisoformat(request.session.get(LOGIN_AT_KEY, ""))
        last_seen = datetime.fromisoformat(request.session.get(LAST_SEEN_KEY, ""))
    except (TypeError, ValueError):
        request.session.flush()
        return None
    if timezone.is_naive(login_at):
        login_at = login_at.replace(tzinfo=dt_timezone.utc) if login_at.tzinfo is None else login_at
    if timezone.is_naive(last_seen):
        last_seen = last_seen.replace(tzinfo=dt_timezone.utc) if last_seen.tzinfo is None else last_seen
    now = timezone.now()
    if now - last_seen > IDLE_TIMEOUT or now - login_at > ABSOLUTE_TIMEOUT:
        request.session.flush()
        return None
    account = Account.objects.filter(pk=account_id).first()
    if account is None or not account.is_active or account.role not in ("ADMIN", "STAFF"):
        request.session.flush()
        return None
    if account.role == "ADMIN":
        if not request.session.get(MFA_VERIFIED_KEY):
            request.session.flush()
            return None
        if not MfaCredential.objects.filter(account=account, confirmed_at__isnull=False).exists():
            request.session.flush()
            return None
    request.session[LAST_SEEN_KEY] = now.isoformat()
    return account
