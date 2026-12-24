from datetime import timedelta

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.borrowing import services
from apps.borrowing.models import Loan, OverdueOverride
from apps.borrowing.tests.base import BorrowingTestBase
from apps.inventory.constants import STATE_AVAILABLE, STATE_BORROWED, STATE_RESERVED


class BorrowingAdminBase(BorrowingTestBase):
    def setUp(self):
        super().setUp()
        self.list_url = reverse("administration:borrowing_request_list")
        self.override_url = reverse("administration:overdue_override_list")

    def detail_url(self, req):
        return reverse("administration:borrowing_request_detail", args=[req.id])

    def due_iso(self, days=3):
        return (timezone.now() + timedelta(days=days)).isoformat()


class BorrowingAdminAccessTests(BorrowingAdminBase):
    def test_borrowing_pages_role_gating(self):
        req, _ = self.submit()
        paths = [
            self.list_url,
            self.detail_url(req),
            self.override_url,
        ]
        for path in paths:
            with self.subTest(path=path):
                anonymous = Client().get(path)
                self.assertEqual(anonymous.status_code, 302)
                self.assertIn(reverse("administration:login"), anonymous["Location"])
                student = self.web_client(self.student).get(path)
                self.assertEqual(student.status_code, 302)
                self.assertIn(reverse("administration:login"), student["Location"])

        for path in (self.list_url, self.detail_url(req)):
            response = self.web_client(self.staff_plain).get(path)
            self.assertEqual(response.status_code, 200)
        staff_override = self.web_client(self.staff_plain).get(self.override_url)
        self.assertEqual(staff_override.status_code, 403)
        self.assertTemplateUsed(staff_override, "administration/forbidden.html")

        admin_client = self.web_client(self.admin)
        for path in paths:
            self.assertEqual(admin_client.get(path).status_code, 200)

        self.assertEqual(
            self.web_client(self.staff_approve).get(self.list_url).status_code, 200)
        self.assertEqual(
            self.web_client(self.staff_approve).get(self.detail_url(req)).status_code, 200)
        self.assertEqual(
            self.web_client(self.staff_pickup).get(self.detail_url(req)).status_code, 200)

    def test_list_filter_and_empty_state(self):
        first, _ = self.submit(borrower=self.student, key="first")
        second, _ = self.submit(borrower=self.student2, key="second")
        services.reject_request(self.staff_approve, second.id, reason="Not available")
        client = self.web_client(self.admin)

        listing = client.get(self.list_url)
        self.assertContains(listing, "Borrowing requests")
        self.assertContains(listing, self.detail_url(first))
        self.assertContains(listing, "student2")
        filtered = client.get(self.list_url, {"status": "REJECTED"})
        self.assertContains(filtered, "student2")
        self.assertNotContains(filtered, "Student One")
        invalid_filter = client.get(self.list_url, {"status": "BOGUS"})
        self.assertEqual(invalid_filter.status_code, 200)
        self.assertContains(invalid_filter, "Student One")
        self.assertContains(invalid_filter, "student2")

        empty = client.get(self.list_url, {"status": "FULFILLED"})
        self.assertContains(empty, "No borrowing requests found.")

    def test_unknown_request_returns_404(self):
        client = self.web_client(self.admin)
        response = client.get(
            reverse("administration:borrowing_request_detail", args=[999999]))
        self.assertEqual(response.status_code, 404)


class BorrowingAdminRequestActionTests(BorrowingAdminBase):
    def test_approve_requires_confirmation_permission_and_blocks_self_approval(self):
        req, items = self.submit(count=2)
        url = self.detail_url(req)
        client = self.web_client(self.admin)

        no_confirm = client.post(url, {"action": "approve"})
        self.assertEqual(no_confirm.status_code, 400)
        self.assertContains(no_confirm, "Confirm", status_code=400)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")
        self.assertEqual(AuditEvent.objects.filter(action="REQUEST_APPROVED").count(), 0)

        plain = self.web_client(self.staff_plain).post(
            url, {"action": "approve", "confirm_approve": "1"})
        self.assertEqual(plain.status_code, 403)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")

        approved = self.web_client(self.staff_approve).post(url, {
            "action": "approve",
            "confirm_approve": "1",
            "note": "Approved at desk",
        })
        self.assertRedirects(approved, url, fetch_redirect_response=False)
        req.refresh_from_db()
        self.assertEqual(req.status, "APPROVED")
        self.assertEqual(req.decision_note, "Approved at desk")
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_RESERVED)
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_APPROVED", target_id=req.id).exists())
        detail = client.get(url)
        self.assertContains(detail, "Approved at desk")

        own, _ = self.submit(borrower=self.staff_approve, key="own")
        refused = self.web_client(self.staff_approve).post(self.detail_url(own), {
            "action": "approve", "confirm_approve": "1"})
        self.assertEqual(refused.status_code, 403)
        own.refresh_from_db()
        self.assertEqual(own.status, "PENDING")

    def test_reject_validation_and_success(self):
        req, items = self.submit()
        url = self.detail_url(req)
        client = self.web_client(self.staff_approve)

        no_confirm = client.post(url, {"action": "reject", "reason": "No"})
        self.assertEqual(no_confirm.status_code, 400)
        no_reason = client.post(url, {
            "action": "reject", "confirm_reject": "1", "reason": "   "})
        self.assertEqual(no_reason.status_code, 400)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")

        response = client.post(url, {
            "action": "reject",
            "confirm_reject": "1",
            "reason": "Class reserved",
        })
        self.assertRedirects(response, url, fetch_redirect_response=False)
        req.refresh_from_db()
        self.assertEqual(req.status, "REJECTED")
        self.assertEqual(req.decision_note, "Class reserved")
        items[0].refresh_from_db()
        self.assertEqual(items[0].state, STATE_AVAILABLE)
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_REJECTED", target_id=req.id).exists())

    def test_cancel_reservation_requirement_and_success(self):
        req, items = self.submit(count=2)
        services.approve_request(self.staff_approve, req.id)
        url = self.detail_url(req)

        missing_confirm = self.web_client(self.staff_approve).post(url, {
            "action": "cancel_reservation", "reason": "Not collected"})
        self.assertEqual(missing_confirm.status_code, 400)
        wrong_permission = self.web_client(self.staff_pickup).post(url, {
            "action": "cancel_reservation",
            "confirm_cancel_reservation": "1",
            "reason": "Not collected",
        })
        self.assertEqual(wrong_permission.status_code, 403)
        req.refresh_from_db()
        self.assertEqual(req.status, "APPROVED")

        response = self.web_client(self.staff_approve).post(url, {
            "action": "cancel_reservation",
            "confirm_cancel_reservation": "1",
            "reason": "Not collected",
        })
        self.assertRedirects(response, url, fetch_redirect_response=False)
        req.refresh_from_db()
        self.assertEqual(req.status, "CANCELLED")
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_AVAILABLE)
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_CANCELLED", target_id=req.id).exists())

    def test_pickup_confirmations_dates_partial_and_success(self):
        req, items = self.submit(count=2)
        services.approve_request(self.staff_approve, req.id)
        url = self.detail_url(req)
        lines = list(req.lines.order_by("id"))
        due = self.due_iso()
        base_post = {
            "action": "pickup",
            "confirm_pickup": "1",
            "identity_confirmed": "1",
            "physical_items_confirmed": "1",
            "note": "ID checked",
        }
        for line in lines:
            base_post[f"due_at_{line.id}"] = due
        client = self.web_client(self.staff_pickup)

        self.assertEqual(
            client.post(url, {**base_post, "confirm_pickup": ""}).status_code, 400)
        missing_identity = client.post(
            url, {**base_post, "identity_confirmed": ""})
        self.assertEqual(missing_identity.status_code, 400)
        self.assertContains(missing_identity, "confirm", status_code=400)

        bad_date = client.post(url, {
            **base_post, f"due_at_{lines[0].id}": "not-a-date"})
        self.assertEqual(bad_date.status_code, 400)
        past = (timezone.now() - timedelta(days=1)).isoformat()
        past_post = dict(base_post)
        for line in lines:
            past_post[f"due_at_{line.id}"] = past
        self.assertEqual(client.post(url, past_post).status_code, 400)

        omitted = dict(base_post)
        omitted.pop(f"due_at_{lines[1].id}")
        missing_due = client.post(url, omitted)
        self.assertEqual(missing_due.status_code, 400)

        wrong_permission = self.web_client(self.staff_approve).post(url, base_post)
        self.assertEqual(wrong_permission.status_code, 403)
        req.refresh_from_db()
        self.assertEqual(req.status, "APPROVED")
        self.assertEqual(Loan.objects.count(), 0)

        success = client.post(url, base_post)
        self.assertRedirects(success, url, fetch_redirect_response=False)
        req.refresh_from_db()
        self.assertEqual(req.status, "FULFILLED")
        loan = Loan.objects.get(request=req)
        self.assertEqual(loan.status, "OPEN")
        for line in lines:
            line.refresh_from_db()
            self.assertEqual(line.status, "ON_LOAN")
            self.assertEqual(line.loan_id, loan.id)
            self.assertEqual(line.released_by_id, self.staff_pickup.id)
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_BORROWED)
        self.assertTrue(AuditEvent.objects.filter(
            action="PICKUP_CONFIRMED", target_id=req.id).exists())
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_FULFILLED", target_id=req.id).exists())

    def test_unknown_action_is_rejected(self):
        req, _ = self.submit()
        response = self.web_client(self.admin).post(
            self.detail_url(req), {"action": "bogus"})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Unknown action.", status_code=400)


class BorrowingAdminOverdueOverrideTests(BorrowingAdminBase):
    def test_grant_validation_success_and_audit(self):
        client = self.web_client(self.admin)

        invalid_date = client.post(self.override_url, {
            "action": "grant",
            "borrower_id": self.student.id,
            "reason": "Approved extension",
            "expires_at": "not-a-date",
        })
        self.assertEqual(invalid_date.status_code, 400)
        past = (timezone.now() - timedelta(hours=1)).isoformat()
        self.assertEqual(client.post(self.override_url, {
            "action": "grant",
            "borrower_id": self.student.id,
            "reason": "Approved extension",
            "expires_at": past,
        }).status_code, 400)
        self.assertEqual(client.post(self.override_url, {
            "action": "grant",
            "borrower_id": self.student.id,
            "reason": "   ",
        }).status_code, 400)
        self.assertEqual(OverdueOverride.objects.count(), 0)

        self_grant = client.post(self.override_url, {
            "action": "grant",
            "borrower_id": self.admin.id,
            "reason": "Self",
        })
        self.assertEqual(self_grant.status_code, 403)
        self.assertEqual(OverdueOverride.objects.count(), 0)

        response = client.post(self.override_url, {
            "action": "grant",
            "borrower_id": self.student.id,
            "reason": "Approved extension",
            "expires_at": "",
        })
        self.assertRedirects(response, self.override_url, fetch_redirect_response=False)
        override = OverdueOverride.objects.get()
        self.assertEqual(override.borrower_id, self.student.id)
        self.assertEqual(override.granted_by_id, self.admin.id)
        self.assertEqual(override.reason, "Approved extension")
        self.assertIsNone(override.expires_at)
        self.assertTrue(AuditEvent.objects.filter(
            action="OVERDUE_OVERRIDE_GRANTED", target_id=override.id).exists())
        page = client.get(self.override_url)
        self.assertContains(page, "Approved extension")
        self.assertContains(page, "student")
        self.assertContains(page, "YES")

        future = (timezone.now() + timedelta(days=1)).isoformat()
        timed = client.post(self.override_url, {
            "action": "grant",
            "borrower_id": self.student2.id,
            "reason": "Timed extension",
            "expires_at": future,
        })
        self.assertRedirects(timed, self.override_url, fetch_redirect_response=False)
        self.assertEqual(OverdueOverride.objects.count(), 2)

    def test_revoke_success_already_revoked_and_expired_display(self):
        override = services.grant_overdue_override(
            self.admin, self.student.id, reason="Temporary")
        client = self.web_client(self.admin)
        missing_reason = client.post(self.override_url, {
            "action": "revoke", "override_id": override.id, "reason": "  "})
        self.assertEqual(missing_reason.status_code, 400)
        response = client.post(self.override_url, {
            "action": "revoke",
            "override_id": override.id,
            "reason": "Item returned",
        })
        self.assertRedirects(response, self.override_url, fetch_redirect_response=False)
        override.refresh_from_db()
        self.assertEqual(override.revoked_by_id, self.admin.id)
        self.assertEqual(override.revoke_reason, "Item returned")
        self.assertIsNotNone(override.revoked_at)
        self.assertTrue(AuditEvent.objects.filter(
            action="OVERDUE_OVERRIDE_REVOKED", target_id=override.id).exists())
        again = client.post(self.override_url, {
            "action": "revoke",
            "override_id": override.id,
            "reason": "Again",
        })
        self.assertEqual(again.status_code, 409)
        page = client.get(self.override_url)
        self.assertContains(page, "Item returned")
        self.assertContains(page, "NO")

        past = timezone.now() - timedelta(hours=2)
        expired = services.grant_overdue_override(
            self.admin, self.student2.id, reason="Expired display",
            expires_at=past + timedelta(hours=1), now=past)
        self.assertIsNotNone(expired.expires_at)
        page = client.get(self.override_url)
        self.assertContains(page, "Expired display")
        self.assertContains(page, "NO")

    def test_unknown_override_action_and_borrower(self):
        client = self.web_client(self.admin)
        unknown = client.post(self.override_url, {"action": "bogus"})
        self.assertEqual(unknown.status_code, 400)
        self.assertContains(unknown, "Unknown action.", status_code=400)
        missing_borrower = client.post(self.override_url, {
            "action": "grant", "borrower_id": 999999, "reason": "Nope"})
        self.assertEqual(missing_borrower.status_code, 404)
