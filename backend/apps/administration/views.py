"""Server-rendered administration surface (Django templates + bundled Bootstrap)."""
from __future__ import annotations

from functools import wraps

from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from apps.accounts import admin_security
from apps.accounts import services
from apps.accounts.constants import (
    ROLE_ADMIN,
    ROLE_CHOICES,
    ROLE_EXTERNAL_BORROWER,
    ROLE_STAFF,
    STAFF_PERMISSION_CODES,
)
from apps.accounts.models import Account, StaffPermission
from apps.accounts.web_session import (
    PREAUTH_ACCOUNT_KEY,
    PREAUTH_STAGE_KEY,
    RECOVERY_CODES_KEY,
    clear_preauth,
    end_web_session,
    start_web_session,
)
from apps.audit.services import create_event
from config.api_errors import ApiError

ENROLL_SECRET_KEY = "web_enroll_secret"


def _source(request):
    return request.META.get("REMOTE_ADDR", "") or "unknown"


def _request_id(request):
    return getattr(request, "request_id", None)


def web_login_required(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.web_account is None:
            return redirect("administration:login")
        return view(request, *args, **kwargs)
    return wrapped


def web_roles_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.web_account is None:
                return redirect("administration:login")
            if request.web_account.role not in roles:
                return render(request, "administration/forbidden.html", {"required_roles": roles},
                              status=403)
            return view(request, *args, **kwargs)
        return wrapped
    return decorator


class AdministrationIndexView:
    @staticmethod
    def as_view():
        @web_login_required
        def view(request):
            return render(request, "administration/index.html")
        return view


# Keep the scaffold-compatible callable used by URL configuration / tests.
def index(request):
    return AdministrationIndexView.as_view()(request)


def _preauth_account(request, expected_stage):
    account_id = request.session.get(PREAUTH_ACCOUNT_KEY)
    stage = request.session.get(PREAUTH_STAGE_KEY)
    if not account_id or stage != expected_stage:
        return None
    account = Account.objects.filter(pk=account_id, is_active=True, role=ROLE_ADMIN).first()
    if account is None:
        clear_preauth(request)
    return account


def login_view(request):
    if request.web_account is not None:
        return redirect("administration:index")
    error = None
    status_code = 200
    username = ""
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        try:
            result = admin_security.authenticate_web_password(
                username, password, source=_source(request), request_id=_request_id(request))
        except ApiError as exc:
            error = exc.api_message
            status_code = exc.status_code
        else:
            account = result["account"]
            stage = result["stage"]
            if stage == "session":
                start_web_session(request, account, mfa_verified=False)
                return redirect("administration:index")
            request.session.cycle_key()
            request.session[PREAUTH_ACCOUNT_KEY] = account.id
            request.session[PREAUTH_STAGE_KEY] = stage
            if stage == "enroll":
                return redirect("administration:mfa_enroll")
            return redirect("administration:mfa_challenge")
    return render(request, "administration/login.html", {
        "error": error, "username": username,
    }, status=status_code)


def mfa_enroll_view(request):
    account = _preauth_account(request, "enroll")
    if account is None:
        return redirect("administration:login")
    error = None
    status_code = 200
    if request.method == "POST":
        code = request.POST.get("code") or ""
        try:
            raw_codes = admin_security.confirm_mfa_enrollment(
                account, code, source=_source(request), request_id=_request_id(request))
        except ApiError as exc:
            error = exc.api_message
            status_code = exc.status_code
        else:
            request.session.pop(ENROLL_SECRET_KEY, None)
            start_web_session(request, account, mfa_verified=True)
            request.session[RECOVERY_CODES_KEY] = raw_codes
            return redirect("administration:mfa_enroll_complete")
    secret = request.session.get(ENROLL_SECRET_KEY)
    if not secret:
        # Existing pending enrollment is restarted; only a newly generated secret is stored once.
        enrollment = admin_security.start_mfa_enrollment(account, request_id=_request_id(request))
        secret = enrollment["secret"]
        request.session[ENROLL_SECRET_KEY] = secret
        request.session["web_enroll_uri"] = enrollment["provisioning_uri"]
    uri = request.session.get("web_enroll_uri", "")
    return render(request, "administration/mfa_enroll.html", {
        "error": error, "secret": secret, "provisioning_uri": uri,
    }, status=status_code)


@web_login_required
@web_roles_required(ROLE_ADMIN)
def mfa_enroll_complete_view(request):
    raw_codes = request.session.pop(RECOVERY_CODES_KEY, None)
    if raw_codes is None:
        return redirect("administration:index")
    return render(request, "administration/mfa_enroll_complete.html", {
        "recovery_codes": raw_codes,
    })


def mfa_challenge_view(request):
    account = _preauth_account(request, "challenge")
    if account is None:
        return redirect("administration:login")
    error = None
    status_code = 200
    if request.method == "POST":
        code = request.POST.get("code") or ""
        try:
            admin_security.verify_mfa_login(
                account, code, source=_source(request), request_id=_request_id(request))
        except ApiError as exc:
            error = exc.api_message
            status_code = exc.status_code
        else:
            clear_preauth(request)
            start_web_session(request, account, mfa_verified=True)
            return redirect("administration:index")
    return render(request, "administration/mfa_challenge.html", {
        "error": error,
    }, status=status_code)


def logout_view(request):
    account = request.web_account
    if account is not None:
        create_event(
            action="LOGOUT",
            target_type="ACCOUNT",
            target_id=account.id,
            result="SUCCESS",
            actor=account,
            reason="WEB_LOGOUT",
            request_correlation_id=_request_id(request),
        )
        end_web_session(request)
    else:
        request.session.flush()
    return redirect("administration:login")


def reset_password_view(request):
    error = None
    details = []
    status_code = 200
    if request.method == "POST":
        token = request.POST.get("token") or ""
        new_password = request.POST.get("new_password") or ""
        confirm = request.POST.get("confirm_password") or ""
        if new_password != confirm:
            error = "Passwords do not match."
            status_code = 400
        else:
            try:
                admin_security.complete_password_reset(
                    token, new_password, request_id=_request_id(request))
            except ApiError as exc:
                error = exc.api_message
                details = exc.api_details or []
                status_code = exc.status_code
            else:
                return render(request, "administration/reset_password_complete.html")
    return render(request, "administration/reset_password.html", {
        "error": error, "details": details,
    }, status=status_code)


@web_login_required
@web_roles_required(ROLE_ADMIN)
def user_list_view(request):
    accounts = Account.objects.all().order_by("username")
    return render(request, "administration/user_list.html", {"accounts": accounts})


@web_login_required
@web_roles_required(ROLE_ADMIN)
def user_new_view(request):
    error = None
    values = {"role": ROLE_STAFF}
    status_code = 200
    if request.method == "POST":
        values = {
            "username": request.POST.get("username") or "",
            "full_name": request.POST.get("full_name") or "",
            "email": request.POST.get("email") or "",
            "role": request.POST.get("role") or "",
            "reason": request.POST.get("reason") or "",
        }
        try:
            account = admin_security.create_account(
                request.web_account,
                username=values["username"],
                full_name=values["full_name"],
                email=values["email"],
                role=values["role"],
                reason=values["reason"],
                request_id=_request_id(request),
            )
        except ApiError as exc:
            error = exc.api_message
            if exc.api_details:
                error = "; ".join(d.get("message", "") for d in exc.api_details)
            status_code = exc.status_code
        else:
            return redirect("administration:user_detail", account_id=account.id)
    return render(request, "administration/user_new.html", {
        "error": error, "values": values, "roles": ROLE_CHOICES,
    }, status=status_code)


@web_login_required
@web_roles_required(ROLE_STAFF, ROLE_ADMIN)
def external_borrower_new_view(request):
    error = None
    values = {}
    status_code = 200
    if request.method == "POST":
        values = {
            "username": request.POST.get("username") or "",
            "full_name": request.POST.get("full_name") or "",
            "email": request.POST.get("email") or "",
        }
        try:
            account = admin_security.create_account(
                request.web_account,
                username=values["username"],
                full_name=values["full_name"],
                email=values["email"],
                role=ROLE_EXTERNAL_BORROWER,
                request_id=_request_id(request),
            )
        except ApiError as exc:
            error = exc.api_message
            if exc.api_details:
                error = "; ".join(d.get("message", "") for d in exc.api_details)
            status_code = exc.status_code
        else:
            return render(request, "administration/external_borrower_created.html", {
                "created_account": account,
            })
    return render(request, "administration/external_borrower_new.html", {
        "error": error, "values": values,
    }, status=status_code)


def _detail_context(target, **extra):
    active = list(StaffPermission.objects.filter(
        account=target, revoked_at__isnull=True).values_list("permission_code", flat=True))
    context = {
        "target": target,
        "active_permissions": active,
        "staff_permissions": STAFF_PERMISSION_CODES,
        "roles": ROLE_CHOICES,
    }
    context.update(extra)
    return context


@web_login_required
@web_roles_required(ROLE_ADMIN)
def user_detail_view(request, account_id):
    target = get_object_or_404(Account, pk=account_id)
    error = None
    status_code = 200
    extra = {}
    if request.method == "POST":
        actor = request.web_account
        action = request.POST.get("action") or ""
        try:
            if action == "change_role":
                admin_security.change_account_role(
                    actor, target, request.POST.get("role") or "",
                    reason=request.POST.get("reason") or "",
                    request_id=_request_id(request))
            elif action == "grant_permission":
                admin_security.grant_staff_permission(
                    actor, target, request.POST.get("permission_code") or "",
                    request_id=_request_id(request))
            elif action == "revoke_permission":
                admin_security.revoke_staff_permission(
                    actor, target, request.POST.get("permission_code") or "",
                    reason=request.POST.get("reason") or "",
                    request_id=_request_id(request))
            elif action == "deactivate":
                services.deactivate_account(
                    target, actor, reason=request.POST.get("reason") or None)
            elif action == "unlock":
                admin_security.unlock_account(actor, target, request_id=_request_id(request))
            elif action == "initiate_reset":
                reset = admin_security.initiate_password_reset(
                    actor, target, request_id=_request_id(request))
                extra["reset_token_once"] = reset["token"]
                extra["reset_expires_at"] = reset["expires_at"]
                target.refresh_from_db()
                return render(request, "administration/user_detail.html",
                              _detail_context(target, **extra))
            elif action == "reset_mfa":
                admin_security.reset_mfa_enrollment(
                    actor, target, request.POST.get("reason") or "",
                    request_id=_request_id(request))
            elif action == "regenerate_recovery":
                extra["recovery_codes_once"] = admin_security.regenerate_recovery_codes(
                    actor, target, reason=request.POST.get("reason") or "ADMIN_REGENERATED",
                    request_id=_request_id(request))
                target.refresh_from_db()
                return render(request, "administration/user_detail.html",
                              _detail_context(target, **extra))
            else:
                raise ApiError(code="VALIDATION_ERROR", message="Unknown action.",
                               status_code=400)
        except ApiError as exc:
            error = exc.api_message
            if exc.api_details:
                error = "; ".join(d.get("message", "") for d in exc.api_details)
            status_code = exc.status_code
            target.refresh_from_db()
        else:
            return redirect("administration:user_detail", account_id=target.id)
    return render(request, "administration/user_detail.html",
                  _detail_context(target, error=error, **extra), status=status_code)


def forbidden_view(request):
    return render(request, "administration/forbidden.html", status=403)
