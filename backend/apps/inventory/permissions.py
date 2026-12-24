"""Authorization checks for inventory endpoints."""

from rest_framework import permissions

from apps.accounts.authorization import has_role
from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF


class IsInventoryStaffOrAdmin(permissions.BasePermission):
    message = "Staff access is required."
    code = "permission_denied"

    def has_permission(self, request, view):
        return has_role(request.user, ROLE_STAFF, ROLE_ADMIN)
