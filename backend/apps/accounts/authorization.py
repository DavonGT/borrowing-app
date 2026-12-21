"""Central server-side authorization helpers (SECURITY.md §4, DATA_MODEL.md §3.1)."""

from apps.accounts.constants import (
    ADMIN_ONLY_PERMISSION_CODES,
    ROLE_ADMIN,
    ROLE_STAFF,
    STAFF_PERMISSION_CODES,
)


def is_active_account(account):
    return bool(
        account is not None
        and getattr(account, "is_authenticated", False)
        and getattr(account, "is_active", False)
    )


def has_role(account, *roles):
    return is_active_account(account) and getattr(account, "role", None) in roles


def has_capability(account, permission_code):
    if not is_active_account(account):
        return False
    role = getattr(account, "role", None)
    if permission_code in ADMIN_ONLY_PERMISSION_CODES:
        return role == ROLE_ADMIN
    if permission_code not in STAFF_PERMISSION_CODES:
        return False
    if role == ROLE_ADMIN:
        return True
    if role != ROLE_STAFF:
        return False
    return account.staff_permissions.filter(
        permission_code=permission_code, revoked_at__isnull=True
    ).exists()


def owns_object(account, obj, owner_field="account_id"):
    if not is_active_account(account):
        return False
    return getattr(obj, owner_field, None) == getattr(account, "id", None)
