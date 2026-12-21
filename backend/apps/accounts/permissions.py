"""DRF permission classes deriving authority only from the server-side identity."""

from rest_framework import permissions

from apps.accounts.authorization import has_capability, has_role, is_active_account, owns_object
from apps.accounts.constants import ADMIN_ONLY_PERMISSION_CODES, ROLE_ADMIN, ROLE_STAFF
from config.api_errors import ApiError


class IsActiveAccount(permissions.BasePermission):
    message = "Account is not active."
    code = "account_inactive"

    def has_permission(self, request, view):
        return is_active_account(request.user)


class IsAdmin(permissions.BasePermission):
    message = "Administrator access is required."
    code = "admin_required"

    def has_permission(self, request, view):
        return has_role(request.user, ROLE_ADMIN)


class IsStaff(permissions.BasePermission):
    message = "Staff access is required."
    code = "permission_denied"

    def has_permission(self, request, view):
        return has_role(request.user, ROLE_STAFF)


class HasCapability(permissions.BasePermission):
    """Checks a capability named by the view's ``required_capability``."""

    message = "You do not have the required permission."
    code = "permission_denied"

    def has_permission(self, request, view):
        capability = getattr(self, "required_capability", None) or getattr(
            view, "required_capability", None)
        if not capability:
            return False
        if capability in ADMIN_ONLY_PERMISSION_CODES:
            if has_role(request.user, ROLE_ADMIN):
                return True
            self.message = "Administrator access is required."
            self.code = "admin_required"
            return False
        if has_capability(request.user, capability):
            return True
        self.message = "You do not have the required permission."
        self.code = "permission_denied"
        return False


def require_capability(capability):
    class CapabilityPermission(HasCapability):
        required_capability = capability

    CapabilityPermission.__name__ = f"Require_{capability}"
    return CapabilityPermission


class IsObjectOwner(permissions.BasePermission):
    def has_permission(self, request, view):
        return is_active_account(request.user)

    def has_object_permission(self, request, view, obj):
        owner_field = getattr(view, "owner_field", "account_id")
        if not owns_object(request.user, obj, owner_field):
            raise ApiError(
                code="OBJECT_ACCESS_DENIED",
                message="You do not have access to this record.",
                status_code=403,
            )
        return True
