from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Coalesce, Lower
from django.utils import timezone

from apps.accounts.constants import (
    ALL_PERMISSION_CODES,
    BORROWER_TYPE_CHOICES,
    ROLE_ADMIN,
    ROLE_CHOICES,
    ROLE_STAFF,
    ROLE_TO_BORROWER_TYPE,
    STAFF_PERMISSION_CODES,
)


class AccountManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, username, full_name, role, borrower_type=None, email=None, password=None, **extra):
        if not username:
            raise ValueError("Username is required.")
        if not full_name:
            raise ValueError("Full name is required.")
        if role not in dict(ROLE_CHOICES):
            raise ValueError("Unknown role.")
        expected_type = ROLE_TO_BORROWER_TYPE[role]
        if borrower_type is not None and borrower_type != expected_type:
            raise ValueError("Borrower type does not match role.")
        if password is None:
            raise ValueError("Password is required.")
        account = self.model(
            username=username.strip(),
            full_name=full_name.strip(),
            email=self.normalize_email(email) if email else None,
            role=role,
            borrower_type=expected_type,
            **extra,
        )
        account.set_password(password)
        account.save(using=self._db)
        return account

    def create_superuser(self, username, full_name, email=None, password=None, **extra):
        return self.create_user(
            username=username,
            full_name=full_name,
            role=ROLE_ADMIN,
            email=email,
            password=password,
            **extra,
        )


class Account(AbstractBaseUser):
    username = models.CharField(max_length=150, unique=True)
    # DB column names follow DATA_MODEL.md while preserving Django auth field hooks.
    password = models.CharField(max_length=255, db_column="password_hash")
    full_name = models.CharField(max_length=200)
    email = models.EmailField(max_length=254, null=True, blank=True)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    borrower_type = models.CharField(max_length=20, choices=BORROWER_TYPE_CHOICES)
    is_active = models.BooleanField(default=True)
    deactivated_at = models.DateTimeField(null=True, blank=True)
    pseudonymized_at = models.DateTimeField(null=True, blank=True)
    last_login = models.DateTimeField(null=True, blank=True, db_column="last_login_at")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = AccountManager()

    USERNAME_FIELD = "username"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("username"), name="account_username_ci_unique"),
            models.CheckConstraint(
                condition=models.Q(role__in=["STUDENT", "EXTERNAL_BORROWER", "STAFF", "ADMIN"]),
                name="account_role_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(borrower_type__in=["STUDENT", "DEPARTMENT_STAFF", "EXTERNAL"]),
                name="account_borrower_type_valid",
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(role="STUDENT", borrower_type="STUDENT"))
                    | (models.Q(role="EXTERNAL_BORROWER", borrower_type="EXTERNAL"))
                    | (models.Q(role__in=["STAFF", "ADMIN"], borrower_type="DEPARTMENT_STAFF"))
                ),
                name="account_role_borrower_type_match",
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(is_active=False) & models.Q(deactivated_at__isnull=False))
                    | (models.Q(is_active=True) & models.Q(deactivated_at__isnull=True))
                ),
                name="account_deactivation_consistent",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(last_login__isnull=True)
                    | models.Q(last_login__gte=models.F("created_at"))
                ),
                name="account_last_login_after_created",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(pseudonymized_at__isnull=True)
                    | (
                        models.Q(is_active=False)
                        & models.Q(
                            pseudonymized_at__gte=Coalesce("deactivated_at", "created_at")
                        )
                    )
                ),
                name="account_pseudonymized_inactive",
            ),
        ]
        indexes = [
            models.Index(fields=["role", "is_active"], name="account_role_active_idx"),
            models.Index(fields=["is_active"], name="account_active_idx"),
            models.Index(fields=["pseudonymized_at"], name="account_pseudonymized_idx"),
        ]

    def __str__(self):
        return self.username

    @property
    def last_login_at(self):
        return self.last_login

    @last_login_at.setter
    def last_login_at(self, value):
        self.last_login = value

    @property
    def is_borrower_role(self):
        return self.role in ("STUDENT", "EXTERNAL_BORROWER")

    def effective_permissions(self):
        if self.role == ROLE_ADMIN:
            return list(ALL_PERMISSION_CODES)
        if self.role == ROLE_STAFF:
            return list(
                self.staff_permissions.filter(revoked_at__isnull=True)
                .order_by("permission_code")
                .values_list("permission_code", flat=True)
            )
        return []

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip()
        super().save(*args, **kwargs)


class StaffPermission(models.Model):
    account = models.ForeignKey(
        Account, on_delete=models.RESTRICT, related_name="staff_permissions")
    permission_code = models.CharField(
        max_length=40, choices=[(code, code) for code in STAFF_PERMISSION_CODES])
    granted_by = models.ForeignKey(
        Account, on_delete=models.RESTRICT, related_name="granted_permissions")
    granted_at = models.DateTimeField(default=timezone.now)
    revoked_by = models.ForeignKey(
        Account, on_delete=models.RESTRICT, null=True, blank=True,
        related_name="revoked_permissions")
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.TextField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "permission_code"],
                condition=models.Q(revoked_at__isnull=True),
                name="staff_permission_active_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(permission_code__in=STAFF_PERMISSION_CODES),
                name="staff_permission_code_valid",
            ),
            models.CheckConstraint(
                condition=~models.Q(granted_by=models.F("account")),
                name="staff_permission_no_self_grant",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(revoked_at__isnull=True, revoked_by__isnull=True)
                    | models.Q(revoked_at__isnull=False, revoked_by__isnull=False)
                ),
                name="staff_permission_revocation_pair",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(revoked_at__isnull=True)
                    | (
                        models.Q(revoke_reason__isnull=False)
                        & ~models.Q(revoke_reason="")
                        & models.Q(revoked_at__gte=models.F("granted_at"))
                    )
                ),
                name="staff_permission_revocation_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["account"], condition=models.Q(revoked_at__isnull=True),
                         name="staff_perm_active_account_idx"),
            models.Index(fields=["permission_code"], name="staff_perm_code_idx"),
        ]

    def clean(self):
        errors = {}
        if self.account_id and self.account.role != ROLE_STAFF:
            errors["account"] = "Permissions may only be granted to STAFF accounts."
        if self.granted_by_id and self.granted_by.role != ROLE_ADMIN:
            errors["granted_by"] = "Granting actor must be an administrator."
        if self.account_id and self.account_id == self.granted_by_id:
            errors["granted_by"] = "An account may not grant itself a permission."
        if self.revoked_at is not None and not (self.revoke_reason or "").strip():
            errors["revoke_reason"] = "A revocation reason is required."
        if errors:
            raise ValidationError(errors)


class AuthSession(models.Model):
    account = models.ForeignKey(Account, on_delete=models.RESTRICT, related_name="auth_sessions")
    refresh_expires_at = models.DateTimeField()
    created_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.CharField(max_length=30, null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(revoked_at__isnull=True, revoke_reason__isnull=True)
                    | models.Q(revoked_at__isnull=False, revoke_reason__isnull=False)
                ),
                name="auth_session_revocation_pair",
            ),
            models.CheckConstraint(
                condition=models.Q(revoke_reason__isnull=True) | models.Q(
                    revoke_reason__in=[
                        "LOGOUT", "REUSE_DETECTED", "PASSWORD_CHANGE",
                        "DEACTIVATED", "ADMIN_ACTION", "EXPIRED",
                    ]),
                name="auth_session_revoke_reason_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["account", "revoked_at"], name="auth_session_account_idx"),
        ]


class AuthAccessToken(models.Model):
    session = models.ForeignKey(AuthSession, on_delete=models.CASCADE, related_name="access_tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    issued_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("issued_at")),
                name="auth_access_expiry_after_issue",
            ),
        ]
        indexes = [
            models.Index(fields=["session", "revoked_at"], name="auth_access_session_idx"),
        ]


class AuthRefreshToken(models.Model):
    session = models.ForeignKey(AuthSession, on_delete=models.CASCADE, related_name="refresh_tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    issued_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    rotated_at = models.DateTimeField(null=True, blank=True)
    replaced_by = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    revoked_at = models.DateTimeField(null=True, blank=True)
    reuse_detected_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("issued_at")),
                name="auth_refresh_expiry_after_issue",
            ),
            models.UniqueConstraint(
                fields=["session"],
                condition=models.Q(rotated_at__isnull=True, revoked_at__isnull=True),
                name="auth_refresh_one_active_per_session",
            ),
        ]
        indexes = [
            models.Index(fields=["session"], name="auth_refresh_session_idx"),
        ]


class AuthenticationThrottle(models.Model):
    """Database-backed failed-authentication counters (keyed by opaque SHA-256 hashes)."""

    scope = models.CharField(max_length=20)
    key_hash = models.CharField(max_length=64)
    failure_count = models.PositiveSmallIntegerField(default=0)
    window_started_at = models.DateTimeField()
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "key_hash"], name="auth_throttle_scope_key_unique"),
        ]


class MfaCredential(models.Model):
    """One TOTP credential per administrator (DATA_MODEL.md §3.17)."""

    account = models.OneToOneField(
        Account, on_delete=models.CASCADE, primary_key=True, related_name="mfa_credential")
    secret_encrypted = models.BinaryField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_used_step = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)


class MfaRecoveryCode(models.Model):
    account = models.ForeignKey(
        Account, on_delete=models.CASCADE, related_name="mfa_recovery_codes")
    code_hash = models.CharField(max_length=64, unique=True)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["account", "used_at"], name="mfa_recovery_account_idx"),
        ]


class PasswordResetToken(models.Model):
    """Administrator-initiated, single-use password reset token (hashed at rest)."""

    account = models.ForeignKey(
        Account, on_delete=models.CASCADE, related_name="password_reset_tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    created_by = models.ForeignKey(
        Account, on_delete=models.RESTRICT, related_name="password_reset_tokens_created")
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("created_at")),
                name="password_reset_expiry_after_created",
            ),
        ]
        indexes = [
            models.Index(fields=["account", "used_at"], name="password_reset_account_idx"),
            models.Index(fields=["expires_at"], name="password_reset_expiry_idx"),
        ]
