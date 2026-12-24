from datetime import timedelta

from django.test import Client, TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.constants import (
    ROLE_ADMIN, ROLE_EXTERNAL_BORROWER, ROLE_STAFF, ROLE_STUDENT,
)
from apps.accounts.models import Account, MfaCredential, StaffPermission
from apps.borrowing import services
from apps.borrowing.models import BorrowingLine, BorrowingRequest
from apps.inventory import services as inventory_services

PASSWORD = "valid-password-123"


class BorrowingTestBase(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_superuser(
            username="admin", full_name="Admin One", password=PASSWORD)
        MfaCredential.objects.create(
            account=self.admin, secret_encrypted=b"x", confirmed_at=timezone.now())
        self.staff_approve = Account.objects.create_user(
            username="staff_approve", full_name="Staff Approve", role=ROLE_STAFF,
            password=PASSWORD)
        self.staff_pickup = Account.objects.create_user(
            username="staff_pickup", full_name="Staff Pickup", role=ROLE_STAFF,
            password=PASSWORD)
        self.staff_plain = Account.objects.create_user(
            username="staff_plain", full_name="Staff Plain", role=ROLE_STAFF,
            password=PASSWORD)
        StaffPermission.objects.create(
            account=self.staff_approve, permission_code="APPROVE_REQUEST",
            granted_by=self.admin)
        StaffPermission.objects.create(
            account=self.staff_pickup, permission_code="PROCESS_PICKUP",
            granted_by=self.admin)
        self.student = Account.objects.create_user(
            username="student", full_name="Student One", role=ROLE_STUDENT,
            password=PASSWORD)
        self.student2 = Account.objects.create_user(
            username="student2", full_name="Student Two", role=ROLE_STUDENT,
            password=PASSWORD)
        self.external = Account.objects.create_user(
            username="external", full_name="External One",
            role=ROLE_EXTERNAL_BORROWER, password=PASSWORD)
        self.category = inventory_services.create_category(self.admin, name="Cameras")

    def equipment(self, name="Camera"):
        return inventory_services.register_equipment(
            self.admin, name=name, category_id=self.category.id,
            initial_condition_code="GOOD", description=f"{name} description")

    def submit(self, borrower=None, count=1, now=None, key="request"):
        borrower = borrower or self.student
        items = [self.equipment(f"{borrower.username}-{key}-{i}") for i in range(count)]
        req = services.submit_request(
            borrower, [item.id for item in items], now=now)
        return req, items

    def approve(self, req, actor=None, now=None, days=0):
        return services.approve_request(
            actor or self.staff_approve, req.id,
            now=(now + timedelta(days=days)) if now else None)

    def api_post(self, path, body, user, key=None):
        client = APIClient()
        client.force_authenticate(user=user)
        headers = {} if key is None else {"HTTP_IDEMPOTENCY_KEY": key}
        return client.post(path, body, format="json", **headers)

    def api_get(self, path, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client.get(path)

    def web_client(self, account):
        client = Client()
        session = client.session
        now = timezone.now()
        session["web_account_id"] = account.id
        session["web_login_at"] = now.isoformat()
        session["web_last_seen"] = now.isoformat()
        session["web_mfa_verified"] = account.role == ROLE_ADMIN
        session.save()
        return client


def open_lines(borrower):
    return BorrowingLine.objects.filter(
        request__requester=borrower, closed_at__isnull=True)
