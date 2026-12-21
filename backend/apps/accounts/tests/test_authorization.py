from types import SimpleNamespace

from django.test import override_settings
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.test import APITestCase
from rest_framework.views import APIView

from apps.accounts.constants import ROLE_ADMIN, ROLE_STAFF, ROLE_STUDENT
from apps.accounts.models import Account, StaffPermission
from apps.accounts.permissions import (
    HasCapability,
    IsActiveAccount,
    IsAdmin,
    IsObjectOwner,
    require_capability,
)


class AdminOnlyView(APIView):
    permission_classes = [IsActiveAccount, IsAdmin]

    def get(self, request):
        return Response({"ok": True})


class ReportsView(APIView):
    permission_classes = [IsActiveAccount, require_capability("VIEW_REPORTS")]

    def get(self, request):
        return Response({"ok": True})


# Also exercises the view.required_capability lookup path.
class CapabilityView(APIView):
    permission_classes = [HasCapability]
    required_capability = "APPROVE_REQUEST"

    def get(self, request):
        return Response({"ok": True})


class OwnedObjectView(APIView):
    permission_classes = [IsObjectOwner]
    owner_field = "owner_id"

    def get(self, request):
        obj = SimpleNamespace(owner_id=int(request.query_params.get("owner", "0")))
        self.check_object_permissions(request, obj)
        return Response({"ok": True})


@override_settings(ROOT_URLCONF="config.tests.urls")
class AuthorizationTests(APITestCase):
    def setUp(self):
        self.admin = Account.objects.create_user(
            username="admin", full_name="Admin", role=ROLE_ADMIN, password="valid-password-123")
        self.staff = Account.objects.create_user(
            username="staff", full_name="Staff", role=ROLE_STAFF, password="valid-password-123")
        self.other_staff = Account.objects.create_user(
            username="staff2", full_name="Staff Two", role=ROLE_STAFF, password="valid-password-123")
        self.student = Account.objects.create_user(
            username="student", full_name="Student", role=ROLE_STUDENT, password="valid-password-123")
        self.owner_id = 777

    def test_admin_role_check_and_admin_error_code(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get("/api/v1/auth/admin-only/").status_code, 200)

        self.client.force_authenticate(self.staff)
        response = self.client.get("/api/v1/auth/admin-only/", {"role": "ADMIN"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "ADMIN_REQUIRED")

    def test_capability_grant_revocation_and_client_tampering(self):
        grant = StaffPermission.objects.create(
            account=self.staff, permission_code="VIEW_REPORTS", granted_by=self.admin)
        self.client.force_authenticate(self.staff)
        self.assertEqual(
            self.client.get("/api/v1/auth/reports/", {"role": "ADMIN"}).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/auth/capability/").status_code, 403)

        self.client.force_authenticate(self.other_staff)
        response = self.client.get("/api/v1/auth/reports/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "PERMISSION_DENIED")

        grant.revoked_at = grant.granted_at
        grant.revoked_by = self.admin
        grant.revoke_reason = "No longer required"
        grant.save()
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.get("/api/v1/auth/reports/").status_code, 403)

        self.client.force_authenticate(self.student)
        self.assertEqual(
            self.client.post("/api/v1/auth/reports/", {"role": "STAFF"}, format="json").status_code,
            403,
        )

    def test_admin_implicit_capability_and_borrower_denial(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get("/api/v1/auth/reports/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/auth/capability/").status_code, 200)

        self.client.force_authenticate(self.student)
        response = self.client.get("/api/v1/auth/reports/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "PERMISSION_DENIED")

    def test_object_ownership(self):
        self.client.force_authenticate(self.student)
        ok = self.client.get("/api/v1/auth/owned/", {"owner": self.student.id})
        self.assertEqual(ok.status_code, 200)
        denied = self.client.get("/api/v1/auth/owned/", {"owner": self.admin.id})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(denied.json()["error"]["code"], "OBJECT_ACCESS_DENIED")

    def test_inactive_account_denied(self):
        self.student.is_active = False
        self.student.deactivated_at = self.student.created_at
        self.student.save()
        self.client.force_authenticate(self.student)
        response = self.client.get("/api/v1/auth/reports/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "ACCOUNT_INACTIVE")
