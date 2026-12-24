from datetime import timedelta
from unittest.mock import patch

from django.db import OperationalError
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.borrowing import services
from apps.borrowing.models import BorrowingLine, BorrowingRequest, Loan
from apps.borrowing.tests.base import BorrowingTestBase, open_lines
from apps.inventory.constants import STATE_AVAILABLE, STATE_BORROWED, STATE_RESERVED
from apps.inventory.models import EquipmentStateTransition

KEY = "a" * 16
KEY2 = "b" * 16
KEY3 = "c" * 16
_KEY_COUNTER = 0


def fresh_key():
    global _KEY_COUNTER
    _KEY_COUNTER += 1
    return f"key-{_KEY_COUNTER:012d}"


class BorrowingApiBase(BorrowingTestBase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()

    def as_user(self, account):
        self.client.force_authenticate(user=account)

    def get(self, path, user):
        self.as_user(user)
        return self.client.get(path)

    def post(self, path, body, user, key="auto"):
        self.as_user(user)
        if key == "auto":
            key = fresh_key()
        headers = {} if key is None else {"HTTP_IDEMPOTENCY_KEY": key}
        return self.client.post(path, body, format="json", **headers)

    def assert_error(self, response, status_code, code):
        self.assertEqual(response.status_code, status_code, response.content)
        body = response.json()
        self.assertEqual(body["error"]["code"], code)
        self.assertIn("message", body["error"])
        self.assertIn("details", body["error"])
        self.assertIn("request_id", body["error"])
        return body["error"]

    def submit_api(self, user, items, key=KEY):
        return self.post(
            "/api/v1/borrowing-requests/",
            {"lines": [{"equipment_id": item.id} for item in items]},
            user, key=key)


class BorrowingAuthenticationAndEligibilityApiTests(BorrowingApiBase):
    def test_endpoints_require_authentication_and_active_account(self):
        requests = [
            ("get", "/api/v1/me/eligibility/", None),
            ("get", "/api/v1/borrowing-requests/", None),
            ("get", "/api/v1/borrowing-requests/1/", None),
            ("get", "/api/v1/loans/", None),
            ("get", "/api/v1/loans/1/", None),
            ("post", "/api/v1/borrowing-requests/", {"lines": [{"equipment_id": 1}]}),
            ("post", "/api/v1/borrowing-requests/1/cancel/", {"reason": "x"}),
            ("post", "/api/v1/borrowing-requests/1/approve/", {}),
            ("post", "/api/v1/borrowing-requests/1/reject/", {"reason": "x"}),
            ("post", "/api/v1/borrowing-requests/1/cancel-reservation/", {"reason": "x"}),
            ("post", "/api/v1/borrowing-requests/1/pickup/", {"lines": []}),
        ]
        for method, path, body in requests:
            with self.subTest(path=path):
                client = APIClient()
                if method == "post":
                    response = client.post(
                        path, body, format="json", HTTP_IDEMPOTENCY_KEY=KEY)
                else:
                    response = client.get(path)
                self.assert_error(response, 401, "AUTHENTICATION_REQUIRED")

        self.student.is_active = False
        self.student.deactivated_at = timezone.now()
        self.student.save(update_fields=["is_active", "deactivated_at"])
        response = self.get("/api/v1/me/eligibility/", self.student)
        self.assert_error(response, 403, "ACCOUNT_INACTIVE")

    def test_eligibility_reports_quota_overdue_and_active_override(self):
        self.as_user(self.student)
        response = self.client.get("/api/v1/me/eligibility/")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body, {
            "can_submit_request": True,
            "active_loan_count": 0,
            "max_active_loans": 3,
            "overdue_loan_count": 0,
            "blocking_reasons": [],
            "active_overdue_override": None,
            "checked_at": body["checked_at"],
        })
        self.assertTrue(body["checked_at"].endswith("Z"))
        self.assert_error(
            self.client.get("/api/v1/me/eligibility/?extra=1"), 400,
            "INVALID_QUERY_PARAMETER")

        # Create one overdue loan through the service layer with an injectable past clock.
        past = timezone.now() - timedelta(days=5)
        req, _ = self.submit(now=past)
        services.approve_request(self.staff_approve, req.id, now=past)
        services.pickup_request(
            self.staff_pickup, req.id,
            lines=[{"line_id": req.lines.get().id,
                    "due_at": past + timedelta(days=1)}],
            identity_confirmed=True, physical_items_confirmed=True, now=past)
        self.as_user(self.student)
        body = self.client.get("/api/v1/me/eligibility/").json()
        self.assertFalse(body["can_submit_request"])
        self.assertEqual(body["active_loan_count"], 1)
        self.assertEqual(body["overdue_loan_count"], 1)
        reason = body["blocking_reasons"][0]
        self.assertEqual(reason["code"], "OVERDUE_LOAN")
        self.assertEqual(reason["loan_id"], Loan.objects.get(request=req).id)
        self.assertIsNotNone(reason["due_at"])
        self.assertIn("message", reason)

        override = services.grant_overdue_override(
            self.admin, self.student.id, reason="Return agreed", now=timezone.now())
        body = self.client.get("/api/v1/me/eligibility/").json()
        self.assertTrue(body["can_submit_request"])
        self.assertEqual(body["active_overdue_override"]["id"], override.id)
        self.assertEqual(body["active_overdue_override"]["borrower"]["id"], self.student.id)
        self.assertTrue(body["active_overdue_override"]["active"])
        self.assertEqual(body["blocking_reasons"], [])

    def test_submission_and_quota_blocking_reason(self):
        req, _ = self.submit(count=2)
        self.as_user(self.student)
        body = self.client.get("/api/v1/me/eligibility/").json()
        self.assertTrue(body["can_submit_request"])
        self.assertEqual(body["active_loan_count"], 2)
        self.assertEqual(body["max_active_loans"], 3)
        # A 2-line submission with 2 open lines exceeds the quota.
        items = [self.equipment("Quota A"), self.equipment("Quota B")]
        refused = self.submit_api(self.student, items, key=KEY)
        error = self.assert_error(refused, 409, "QUOTA_EXCEEDED")
        self.assertEqual(error["details"][0]["meta"]["max_active_loans"], 3)
        self.assertEqual(error["details"][0]["meta"]["active_open_lines"], 2)
        self.assertEqual(error["details"][0]["meta"]["requested_lines"], 2)
        self.assertEqual(open_lines(self.student).count(), 2)


class BorrowingSubmissionApiTests(BorrowingApiBase):
    def test_submit_returns_201_with_request_and_line_representation(self):
        first = self.equipment("First Camera")
        second = self.equipment("Second Camera")
        response = self.submit_api(self.student, [first, second])
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(body["status"], "PENDING")
        self.assertEqual(body["requester"], {
            "id": self.student.id,
            "username": "student",
            "full_name": "Student One",
            "role": "STUDENT",
            "borrower_type": self.student.borrower_type,
        })
        self.assertIsNone(body["decided_by"])
        self.assertIsNone(body["decided_at"])
        self.assertIsNone(body["decision_note"])
        self.assertIsNone(body["cancelled_by"])
        self.assertIsNone(body["cancelled_at"])
        self.assertIsNone(body["cancellation_reason"])
        self.assertIsNone(body["closed_at"])
        self.assertIsNone(body["loan"])
        self.assertTrue(body["submitted_at"].endswith("Z"))
        self.assertEqual(len(body["lines"]), 2)
        self.assertEqual([line["equipment"]["id"] for line in body["lines"]],
                         [first.id, second.id])
        for line in body["lines"]:
            self.assertEqual(line["status"], "PENDING")
            self.assertIsNone(line["reserved_at"])
            self.assertIsNone(line["reserved_until"])
            self.assertIsNone(line["picked_up_at"])
            self.assertIsNone(line["due_at"])
            self.assertIsNone(line["released_by"])
            self.assertIsNone(line["loan_id"])
            self.assertIsNone(line["closed_at"])
            self.assertIsNone(line["close_reason"])
            self.assertIsNone(line["return"])
            self.assertEqual(set(line["equipment"]),
                             {"id", "name", "asset_code", "state", "category"})
            self.assertTrue(line["equipment"]["asset_code"])
        for item in (first, second):
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_AVAILABLE)
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_SUBMITTED", target_id=body["id"]).exists())

    def test_submit_idempotency_replay_reuse_and_missing_key(self):
        item = self.equipment("Idempotent Camera")
        first = self.submit_api(self.student, [item], key=KEY)
        self.assertEqual(first.status_code, 201)
        request_id = first.json()["id"]
        self.assertNotIn("Idempotent-Replay", first)
        replay = self.submit_api(self.student, [item], key=KEY)
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(replay.json()["id"], request_id)
        self.assertEqual(replay["Idempotent-Replay"], "true")
        self.assertEqual(BorrowingRequest.objects.count(), 1)

        other = self.equipment("Other Camera")
        reused = self.submit_api(self.student, [other], key=KEY)
        self.assert_error(reused, 409, "IDEMPOTENCY_KEY_REUSED")
        self.assertEqual(BorrowingRequest.objects.count(), 1)

        missing = self.submit_api(self.student, [other], key=None)
        self.assert_error(missing, 400, "VALIDATION_ERROR")
        short = self.post(
            "/api/v1/borrowing-requests/",
            {"lines": [{"equipment_id": other.id}]}, self.student, key="short")
        self.assert_error(short, 400, "VALIDATION_ERROR")

    def test_submit_validation_errors_are_replayed_and_unknown_fields_reported(self):
        item = self.equipment("Validation Camera")
        payload = {"lines": [{"equipment_id": item.id}], "extra": True}
        first = self.post("/api/v1/borrowing-requests/", payload, self.student, key=KEY)
        error = self.assert_error(first, 400, "VALIDATION_ERROR")
        detail = next(d for d in error["details"] if d["field"] == "extra")
        self.assertEqual(detail["code"], "UNKNOWN_FIELD")
        replay = self.post("/api/v1/borrowing-requests/", payload, self.student, key=KEY)
        self.assert_error(replay, 400, "VALIDATION_ERROR")
        self.assertEqual(replay["Idempotent-Replay"], "true")
        self.assertEqual(BorrowingRequest.objects.count(), 0)

        self.as_user(self.student)
        malformed = self.client.post(
            "/api/v1/borrowing-requests/", data="{not json",
            content_type="application/json", HTTP_IDEMPOTENCY_KEY=KEY2)
        self.assert_error(malformed, 400, "MALFORMED_JSON")
        array_body = self.client.post(
            "/api/v1/borrowing-requests/", data="[]",
            content_type="application/json", HTTP_IDEMPOTENCY_KEY=KEY3)
        self.assert_error(array_body, 400, "MALFORMED_JSON")

        for body in [
            {},
            {"lines": []},
            {"lines": [{"equipment_id": item.id, "extra": 1}]},
            {"lines": [{"equipment_id": item.id}, {"equipment_id": item.id}]},
            {"lines": [{"equipment_id": 999999}]},
            {"lines": [{"equipment_id": "abc"}]},
            {"lines": [{"equipment_id": 1}] * 4},
        ]:
            with self.subTest(body=body):
                response = self.post(
                    "/api/v1/borrowing-requests/", body, self.student)
                self.assert_error(response, 400, "VALIDATION_ERROR")
        self.assertEqual(open_lines(self.student).count(), 0)

    def test_submit_business_conflicts(self):
        item = self.equipment("Busy Camera")
        services.submit_request(self.student, [item.id])
        error = self.assert_error(
            self.submit_api(self.student2, [item], key=KEY), 409,
            "EQUIPMENT_ALREADY_IN_ACTIVE_REQUEST")
        meta = next(d for d in error["details"] if d.get("meta"))["meta"]
        self.assertEqual(meta["equipment_id"], item.id)
        self.assertIn("request_id", meta)

        from apps.inventory import services as inventory_services
        archived = self.equipment("Archived Camera")
        inventory_services.archive_equipment(self.admin, archived.id, reason="Old")
        self.assert_error(
            self.submit_api(self.student2, [archived], key=KEY2), 409, "ITEM_ARCHIVED")

        damaged = inventory_services.register_equipment(
            self.admin, name="Damaged Camera", category_id=self.category.id,
            initial_condition_code="DAMAGED", notes="Broken")
        error = self.assert_error(
            self.submit_api(self.student2, [damaged], key=KEY3), 409,
            "EQUIPMENT_NOT_AVAILABLE")
        self.assertEqual(error["details"][0]["meta"]["equipment_id"], damaged.id)


class BorrowingListAndDetailApiTests(BorrowingApiBase):
    def test_request_list_scope_filters_ordering_and_pagination(self):
        now = timezone.now()
        first, _ = self.submit(
            borrower=self.student, count=1, now=now - timedelta(hours=2), key="first")
        second, _ = self.submit(
            borrower=self.student, count=1, now=now - timedelta(hours=1), key="second")
        services.reject_request(self.staff_approve, second.id, reason="No")
        other, _ = self.submit(
            borrower=self.student2, count=1, now=now, key="other")

        # Borrower sees own only, cannot filter another requester.
        body = self.get("/api/v1/borrowing-requests/", self.student).json()
        self.assertEqual(body["count"], 2)
        self.assertEqual({row["id"] for row in body["results"]}, {first.id, second.id})
        self.assert_error(
            self.get(f"/api/v1/borrowing-requests/?requester={self.student2.id}",
                     self.student),
            403, "PERMISSION_DENIED")
        own_filter = self.get(
            f"/api/v1/borrowing-requests/?requester={self.student.id}", self.student)
        self.assertEqual(own_filter.status_code, 200)
        self.assertEqual(own_filter.json()["count"], 2)

        # Operational staff and admins see all and can filter by requester/status.
        for account in (self.staff_approve, self.admin):
            with self.subTest(account=account.username):
                all_rows = self.get("/api/v1/borrowing-requests/", account).json()
                self.assertEqual(all_rows["count"], 3)
                self.assertEqual(
                    {row["id"] for row in all_rows["results"]},
                    {first.id, second.id, other.id})
        filtered = self.get(
            f"/api/v1/borrowing-requests/?requester={self.student.id}&status=REJECTED",
            self.staff_approve).json()
        self.assertEqual([row["id"] for row in filtered["results"]], [second.id])
        self.assertEqual(
            self.get("/api/v1/borrowing-requests/", self.staff_plain).json()["count"], 0)

        ascending = self.get(
            "/api/v1/borrowing-requests/?ordering=submitted_at", self.staff_approve).json()
        self.assertEqual([row["id"] for row in ascending["results"]],
                         [first.id, second.id, other.id])
        descending = self.get(
            "/api/v1/borrowing-requests/?ordering=-submitted_at", self.staff_approve).json()
        self.assertEqual([row["id"] for row in descending["results"]],
                         [other.id, second.id, first.id])

        paged = self.get(
            "/api/v1/borrowing-requests/?page_size=1", self.staff_approve).json()
        self.assertEqual(paged["count"], 3)
        self.assertEqual(len(paged["results"]), 1)
        self.assertIsNotNone(paged["next"])

        before = now - timedelta(minutes=90)
        recent = self.get(
            "/api/v1/borrowing-requests/?submitted_before="
            f"{before.isoformat().replace('+00:00', 'Z')}", self.staff_approve).json()
        self.assertEqual([row["id"] for row in recent["results"]], [first.id])

        for path, code in [
            ("?unknown=1", "INVALID_QUERY_PARAMETER"),
            ("?page_size=51", "INVALID_QUERY_PARAMETER"),
            ("?page=0", "INVALID_QUERY_PARAMETER"),
            ("?status=BOGUS", "VALIDATION_ERROR"),
            ("?ordering=id", "VALIDATION_ERROR"),
            ("?submitted_after=nope", "VALIDATION_ERROR"),
            ("?requester=abc", "VALIDATION_ERROR"),
            ("?requester=0", "VALIDATION_ERROR"),
        ]:
            with self.subTest(path=path):
                self.assert_error(
                    self.get(
                        f"/api/v1/borrowing-requests/{path}", self.staff_approve),
                    400, code)

    def test_request_detail_scoping_and_404(self):
        req, _ = self.submit()
        self.assertEqual(
            self.get(f"/api/v1/borrowing-requests/{req.id}/", self.student).status_code,
            200)
        self.assert_error(
            self.get(f"/api/v1/borrowing-requests/{req.id}/", self.student2),
            403, "OBJECT_ACCESS_DENIED")
        self.assertEqual(
            self.get(
                f"/api/v1/borrowing-requests/{req.id}/", self.staff_approve).status_code,
            200)
        self.assertEqual(
            self.get(f"/api/v1/borrowing-requests/{req.id}/", self.admin).status_code, 200)
        self.assert_error(
            self.get(f"/api/v1/borrowing-requests/{req.id}/", self.staff_plain),
            403, "OBJECT_ACCESS_DENIED")
        self.assert_error(
            self.get("/api/v1/borrowing-requests/999999/", self.staff_approve),
            404, "NOT_FOUND")


class BorrowingCommandApiTests(BorrowingApiBase):
    def test_cancel_rules_permissions_and_replay(self):
        req, items = self.submit()
        replay_body = {"reason": "Changed mind"}
        first = self.post(
            f"/api/v1/borrowing-requests/{req.id}/cancel/",
            replay_body, self.student, key=KEY)
        self.assertEqual(first.status_code, 200, first.content)
        body = first.json()
        self.assertEqual(body["status"], "CANCELLED")
        self.assertEqual(body["cancellation_reason"], "Changed mind")
        self.assertEqual(body["cancelled_by"]["id"], self.student.id)
        self.assertIsNotNone(body["cancelled_at"])
        self.assertIsNotNone(body["closed_at"])
        self.assertEqual(body["lines"][0]["status"], "CANCELLED")
        self.assertEqual(body["lines"][0]["close_reason"], "CANCELLED")
        items[0].refresh_from_db()
        self.assertEqual(items[0].state, STATE_AVAILABLE)
        replay = self.post(
            f"/api/v1/borrowing-requests/{req.id}/cancel/",
            replay_body, self.student, key=KEY)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay["Idempotent-Replay"], "true")
        self.assertEqual(AuditEvent.objects.filter(
            action="REQUEST_CANCELLED", target_id=req.id).count(), 1)

        req2, _ = self.submit(borrower=self.student2, key="student2")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req2.id}/cancel/",
                {"reason": "Not mine"}, self.student, key=KEY2),
            403, "OBJECT_ACCESS_DENIED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req2.id}/cancel/",
                {"reason": "Staff"}, self.staff_plain, key=KEY3),
            403, "PERMISSION_DENIED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req2.id}/cancel/",
                {}, self.student2, key=KEY2),
            400, "VALIDATION_ERROR")

        services.approve_request(self.staff_approve, req2.id)
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req2.id}/cancel/",
                {"reason": "Late"}, self.student2, key=KEY3),
            409, "REQUEST_NOT_PENDING")

    def test_approve_permissions_self_approval_success_and_replay(self):
        req, items = self.submit(count=2)
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/approve/", {}, self.student),
            403, "PERMISSION_DENIED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/approve/", {}, self.staff_pickup),
            403, "PERMISSION_DENIED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/approve/", {}, self.staff_plain),
            403, "PERMISSION_DENIED")

        own, _ = self.submit(borrower=self.staff_approve, key="own")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{own.id}/approve/", {}, self.staff_approve),
            403, "SELF_APPROVAL_FORBIDDEN")

        response = self.post(
            f"/api/v1/borrowing-requests/{req.id}/approve/",
            {"note": "Bring student ID"}, self.staff_approve, key=KEY)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["status"], "APPROVED")
        self.assertEqual(body["decision_note"], "Bring student ID")
        self.assertEqual(body["decided_by"]["id"], self.staff_approve.id)
        self.assertIsNotNone(body["decided_at"])
        for line in body["lines"]:
            self.assertEqual(line["status"], "RESERVED")
            self.assertIsNotNone(line["reserved_at"])
            self.assertIsNotNone(line["reserved_until"])
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_RESERVED)

        replay = self.post(
            f"/api/v1/borrowing-requests/{req.id}/approve/",
            {"note": "Bring student ID"}, self.staff_approve, key=KEY)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay["Idempotent-Replay"], "true")
        self.assertEqual(AuditEvent.objects.filter(
            action="REQUEST_APPROVED", target_id=req.id).count(), 1)
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/approve/", {},
                self.staff_approve, key=KEY2),
            409, "REQUEST_NOT_PENDING")

    def test_reject_rules_self_rejection_and_deterministic_error_replay(self):
        req, items = self.submit()
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/reject/",
                {"reason": "No"}, self.student, key=KEY),
            403, "PERMISSION_DENIED")
        own, _ = self.submit(borrower=self.staff_approve, key="own")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{own.id}/reject/",
                {"reason": "Self"}, self.staff_approve),
            403, "SELF_REJECTION_FORBIDDEN")

        missing_reason = self.post(
            f"/api/v1/borrowing-requests/{req.id}/reject/",
            {}, self.staff_approve, key=KEY3)
        self.assert_error(missing_reason, 400, "VALIDATION_ERROR")
        replay = self.post(
            f"/api/v1/borrowing-requests/{req.id}/reject/",
            {}, self.staff_approve, key=KEY3)
        self.assert_error(replay, 400, "VALIDATION_ERROR")
        self.assertEqual(replay["Idempotent-Replay"], "true")

        response = self.post(
            f"/api/v1/borrowing-requests/{req.id}/reject/",
            {"reason": "Class reserved"}, self.staff_approve, key=KEY)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["status"], "REJECTED")
        self.assertEqual(body["decision_note"], "Class reserved")
        self.assertEqual(body["lines"][0]["close_reason"], "REJECTED")
        items[0].refresh_from_db()
        self.assertEqual(items[0].state, STATE_AVAILABLE)
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_REJECTED", target_id=req.id).exists())
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/reject/",
                {"reason": "Again"}, self.staff_approve),
            409, "REQUEST_NOT_PENDING")

    def test_cancel_reservation_releases_items_and_rejects_after_pickup(self):
        req, items = self.submit(count=2)
        services.approve_request(self.staff_approve, req.id)
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/cancel-reservation/",
                {"reason": "No"}, self.staff_pickup, key=KEY),
            403, "PERMISSION_DENIED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/cancel-reservation/",
                {"reason": "No"}, self.student, key=KEY2),
            403, "PERMISSION_DENIED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/cancel-reservation/",
                {}, self.staff_approve, key=KEY3),
            400, "VALIDATION_ERROR")

        response = self.post(
            f"/api/v1/borrowing-requests/{req.id}/cancel-reservation/",
            {"reason": "Not collected"}, self.staff_approve, key=KEY)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["status"], "CANCELLED")
        self.assertEqual(body["cancellation_reason"], "Not collected")
        self.assertTrue(all(line["status"] == "CANCELLED" for line in body["lines"]))
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_AVAILABLE)
            self.assertTrue(EquipmentStateTransition.objects.filter(
                equipment=item, source_type="STAFF_CANCELLATION").exists())
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/cancel-reservation/",
                {"reason": "Again"}, self.staff_approve, key=KEY2),
            409, "REQUEST_NOT_CANCELLABLE")

        picked, _ = self.submit(key="picked")
        services.approve_request(self.staff_approve, picked.id)
        services.pickup_request(
            self.staff_pickup, picked.id,
            lines=[{"line_id": picked.lines.get().id,
                    "due_at": timezone.now() + timedelta(days=2)}],
            identity_confirmed=True, physical_items_confirmed=True)
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{picked.id}/cancel-reservation/",
                {"reason": "Late"}, self.staff_approve),
            409, "REQUEST_NOT_CANCELLABLE")


class BorrowingPickupApiTests(BorrowingApiBase):
    def _due(self, days=3):
        return (timezone.now() + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_pickup_success_creates_loan_and_replays_idempotently(self):
        req, items = self.submit()
        services.approve_request(self.staff_approve, req.id)
        line = req.lines.get()
        due = self._due()
        payload = {
            "lines": [{"line_id": line.id, "due_at": due}],
            "identity_confirmed": True,
            "physical_items_confirmed": True,
            "note": "Student ID checked",
        }
        response = self.post(
            f"/api/v1/borrowing-requests/{req.id}/pickup/",
            payload, self.staff_pickup, key=KEY)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["status"], "FULFILLED")
        self.assertIsNotNone(body["closed_at"])
        self.assertEqual(body["loan"]["status"], "OPEN")
        self.assertIsNotNone(body["loan"]["opened_at"])
        self.assertIsNone(body["loan"]["closed_at"])
        body_line = body["lines"][0]
        self.assertEqual(body_line["status"], "ON_LOAN")
        self.assertEqual(body_line["loan_id"], body["loan"]["id"])
        self.assertEqual(body_line["released_by"]["id"], self.staff_pickup.id)
        self.assertEqual(body_line["due_at"], due)
        self.assertIsNotNone(body_line["picked_up_at"])
        items[0].refresh_from_db()
        self.assertEqual(items[0].state, STATE_BORROWED)
        self.assertEqual(Loan.objects.count(), 1)
        self.assertEqual(Loan.objects.get().status, "OPEN")
        self.assertTrue(AuditEvent.objects.filter(
            action="PICKUP_CONFIRMED", target_id=req.id).exists())
        self.assertTrue(AuditEvent.objects.filter(
            action="REQUEST_FULFILLED", target_id=req.id).exists())

        replay = self.post(
            f"/api/v1/borrowing-requests/{req.id}/pickup/",
            payload, self.staff_pickup, key=KEY)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay["Idempotent-Replay"], "true")
        self.assertEqual(replay.json()["loan"]["id"], body["loan"]["id"])
        self.assertEqual(Loan.objects.count(), 1)

    def test_pickup_validations_permissions_and_refusals_are_atomic(self):
        req, items = self.submit(count=2)
        services.approve_request(self.staff_approve, req.id)
        lines = list(req.lines.order_by("id"))
        due = self._due()
        valid_lines = [{"line_id": line.id, "due_at": due} for line in lines]
        base = {
            "lines": valid_lines,
            "identity_confirmed": True,
            "physical_items_confirmed": True,
        }
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                base, self.student),
            403, "PERMISSION_DENIED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                base, self.staff_approve),
            403, "PERMISSION_DENIED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                {**base, "identity_confirmed": False}, self.staff_pickup),
            400, "CONFIRMATION_REQUIRED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                {"lines": valid_lines, "physical_items_confirmed": True},
                self.staff_pickup),
            400, "CONFIRMATION_REQUIRED")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                {**base, "lines": [{"line_id": lines[0].id, "due_at": "not-a-date"}]},
                self.staff_pickup),
            400, "INVALID_DUE_DATE")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                {**base, "lines": [{"line_id": line.id, "due_at": None}
                                   for line in lines]},
                self.staff_pickup),
            400, "INVALID_DUE_DATE")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                {**base, "lines": [{"line_id": line.id,
                                    "due_at": self._due(days=15)}
                                   for line in lines]},
                self.staff_pickup),
            400, "INVALID_DUE_DATE")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                {**base, "lines": [{"line_id": 999999, "due_at": due}]},
                self.staff_pickup),
            400, "VALIDATION_ERROR")
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                {**base, "lines": [valid_lines[0]]}, self.staff_pickup),
            409, "PARTIAL_PICKUP_NOT_SUPPORTED")

        # Lapsed reservation is refused before any expiry job runs.
        lapsed = timezone.now() - timedelta(hours=49)
        BorrowingLine.objects.filter(pk=lines[0].pk).update(
            reserved_at=lapsed,
            reserved_until=lapsed + timedelta(hours=48))
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                base, self.staff_pickup),
            409, "RESERVATION_EXPIRED")

        req.refresh_from_db()
        self.assertEqual(req.status, "APPROVED")
        self.assertEqual(Loan.objects.count(), 0)
        for item in items:
            item.refresh_from_db()
            self.assertEqual(item.state, STATE_RESERVED)

    def test_self_pickup_and_not_approved_are_refused(self):
        req, _ = self.submit(borrower=self.student, key="unapproved")
        due = self._due()
        line = req.lines.get()
        payload = {
            "lines": [{"line_id": line.id, "due_at": due}],
            "identity_confirmed": True,
            "physical_items_confirmed": True,
        }
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{req.id}/pickup/",
                payload, self.staff_pickup),
            409, "REQUEST_NOT_APPROVED")

        own, _ = self.submit(borrower=self.staff_pickup, key="selfpick")
        services.approve_request(self.staff_approve, own.id)
        own_payload = {
            "lines": [{"line_id": own.lines.get().id, "due_at": due}],
            "identity_confirmed": True,
            "physical_items_confirmed": True,
        }
        self.assert_error(
            self.post(
                f"/api/v1/borrowing-requests/{own.id}/pickup/",
                own_payload, self.staff_pickup),
            403, "SELF_PICKUP_FORBIDDEN")


class BorrowingLoanApiTests(BorrowingApiBase):
    def _make_loan(self, borrower, due, key="loan", now=None):
        item = self.equipment(f"{borrower.username}-{key}-camera")
        req = services.submit_request(borrower, [item.id], now=now)
        services.approve_request(self.staff_approve, req.id, now=now)
        services.pickup_request(
            self.staff_pickup, req.id,
            lines=[{"line_id": req.lines.get().id, "due_at": due}],
            identity_confirmed=True, physical_items_confirmed=True, now=now)
        return Loan.objects.get(request=req), item

    def test_loan_list_scope_filters_ordering_and_overdue_fields(self):
        base = timezone.now()
        future_student, _ = self._make_loan(
            self.student, base + timedelta(days=3), key="future", now=base)
        student2_loan, _ = self._make_loan(
            self.student2, base + timedelta(days=1), key="other", now=base)
        overdue_loan, _ = self._make_loan(
            self.student, base - timedelta(days=4), key="overdue",
            now=base - timedelta(days=5))

        own = self.get("/api/v1/loans/", self.student).json()
        self.assertEqual(own["count"], 2)
        self.assertEqual({row["id"] for row in own["results"]},
                         {overdue_loan.id, future_student.id})
        self.assert_error(
            self.get(f"/api/v1/loans/?borrower={self.student2.id}", self.student),
            403, "PERMISSION_DENIED")
        self.assertEqual(
            self.get("/api/v1/loans/", self.staff_plain).json()["count"], 0)

        for account in (self.staff_approve, self.admin):
            with self.subTest(account=account.username):
                all_loans = self.get("/api/v1/loans/", account).json()
                self.assertEqual(all_loans["count"], 3)

        filtered = self.get(
            f"/api/v1/loans/?borrower={self.student.id}", self.staff_approve).json()
        self.assertEqual({row["id"] for row in filtered["results"]},
                         {overdue_loan.id, future_student.id})
        overdue = self.get("/api/v1/loans/?overdue=true", self.staff_approve).json()
        self.assertEqual([row["id"] for row in overdue["results"]], [overdue_loan.id])
        not_overdue = self.get("/api/v1/loans/?overdue=false", self.staff_approve).json()
        self.assertEqual({row["id"] for row in not_overdue["results"]},
                         {future_student.id, student2_loan.id})
        inactive = self.get("/api/v1/loans/?active=false", self.staff_approve).json()
        self.assertEqual(inactive["count"], 0)

        due_before = (base + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        before_rows = self.get(
            f"/api/v1/loans/?due_before={due_before}", self.staff_approve).json()
        self.assertEqual({row["id"] for row in before_rows["results"]},
                         {overdue_loan.id, student2_loan.id})
        ascending = self.get(
            "/api/v1/loans/?ordering=due_at", self.staff_approve).json()
        self.assertEqual(
            [row["id"] for row in ascending["results"]],
            [overdue_loan.id, student2_loan.id, future_student.id])
        opened = self.get(
            "/api/v1/loans/?ordering=opened_at", self.staff_approve).json()
        self.assertEqual(opened["count"], 3)

        overdue_row = next(
            row for row in overdue["results"] if row["id"] == overdue_loan.id)
        self.assertTrue(overdue_row["overdue"])
        self.assertGreaterEqual(overdue_row["days_overdue"], 4)
        self.assertEqual(overdue_row["status"], "OPEN")
        self.assertIsNone(overdue_row["closed_at"])
        self.assertEqual(overdue_row["borrower"]["id"], self.student.id)
        self.assertEqual(overdue_row["request_id"], overdue_loan.request_id)
        self.assertEqual(len(overdue_row["lines"]), 1)
        self.assertEqual(overdue_row["lines"][0]["status"], "ON_LOAN")
        self.assertTrue(overdue_row["opened_at"].endswith("Z"))
        future_row = next(
            row for row in not_overdue["results"] if row["id"] == future_student.id)
        self.assertFalse(future_row["overdue"])
        self.assertEqual(future_row["days_overdue"], 0)

        for path, code in [
            ("?unknown=1", "INVALID_QUERY_PARAMETER"),
            ("?active=maybe", "VALIDATION_ERROR"),
            ("?overdue=1", "VALIDATION_ERROR"),
            ("?borrower=0", "VALIDATION_ERROR"),
            ("?ordering=status", "VALIDATION_ERROR"),
            ("?due_before=bad", "VALIDATION_ERROR"),
            ("?page_size=0", "INVALID_QUERY_PARAMETER"),
        ]:
            with self.subTest(path=path):
                self.assert_error(
                    self.get(f"/api/v1/loans/{path}", self.staff_approve), 400, code)

    def test_loan_detail_scoping_and_unknown(self):
        loan, _ = self._make_loan(self.student, timezone.now() + timedelta(days=2))
        self.assertEqual(self.get(f"/api/v1/loans/{loan.id}/", self.student).status_code, 200)
        self.assert_error(
            self.get(f"/api/v1/loans/{loan.id}/", self.student2),
            403, "OBJECT_ACCESS_DENIED")
        self.assertEqual(
            self.get(f"/api/v1/loans/{loan.id}/", self.staff_approve).status_code, 200)
        self.assertEqual(self.get(f"/api/v1/loans/{loan.id}/", self.admin).status_code, 200)
        self.assert_error(
            self.get(f"/api/v1/loans/{loan.id}/", self.staff_plain),
            403, "OBJECT_ACCESS_DENIED")
        self.assert_error(
            self.get("/api/v1/loans/999999/", self.staff_approve),
            404, "NOT_FOUND")


class BorrowingEquipmentActivityApiTests(BorrowingApiBase):
    def test_current_activity_is_visible_only_to_operational_staff_and_admins(self):
        item = self.equipment("Activity Camera")
        req = services.submit_request(self.student, [item.id])
        line = req.lines.get()

        for account, visible in [
            (self.student, False),
            (self.student2, False),
            (self.staff_plain, False),
            (self.admin, True),
            (self.staff_approve, True),
        ]:
            with self.subTest(account=account.username):
                response = self.get(f"/api/v1/equipment/{item.id}/", account)
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertEqual("current_activity" in body, visible)
                if visible:
                    activity = body["current_activity"]
                    self.assertEqual(activity["request_id"], req.id)
                    self.assertEqual(activity["line_id"], line.id)
                    self.assertEqual(activity["status"], "PENDING")
                    self.assertEqual(activity["borrower"]["id"], self.student.id)
                    self.assertIsNone(activity["reserved_until"])
                    self.assertIsNone(activity["due_at"])
                    self.assertFalse(activity["overdue"])
                listing = self.get("/api/v1/equipment/", account).json()["results"]
                row = next(r for r in listing if r["id"] == item.id)
                self.assertEqual("current_activity" in row, visible)
                if visible:
                    self.assertEqual(row["current_activity"]["request_id"], req.id)

        services.approve_request(self.staff_approve, req.id)
        activity = self.get(
            f"/api/v1/equipment/{item.id}/", self.staff_pickup).json()["current_activity"]
        self.assertEqual(activity["status"], "RESERVED")
        self.assertIsNotNone(activity["reserved_until"])
        self.assertIsNone(activity["due_at"])
        self.assertFalse(activity["overdue"])

    def test_overdue_overrides_are_not_mounted_on_mobile_api(self):
        for account in (self.student, self.staff_approve, self.admin):
            with self.subTest(account=account.username):
                self.assertEqual(
                    self.get("/api/v1/overdue-overrides/", account).status_code, 404)
                response = self.post(
                    "/api/v1/overdue-overrides/",
                    {"borrower_id": self.student.id, "reason": "No route"},
                    account, key=KEY)
                self.assertEqual(response.status_code, 404)


class BorrowingRetryApiTests(BorrowingApiBase):
    def test_exhausted_deadlock_returns_503_and_replays_with_retry_after(self):
        item = self.equipment("Contended Camera")
        body = {"lines": [{"equipment_id": item.id}]}
        with patch(
            "apps.borrowing.services.create_event",
            side_effect=OperationalError("deadlock detected"),
        ) as mocked:
            first = self.post(
                "/api/v1/borrowing-requests/", body, self.student, key=KEY)
        self.assert_error(first, 503, "SERVICE_UNAVAILABLE")
        self.assertEqual(first["Retry-After"], "1")
        self.assertEqual(mocked.call_count, 4)
        self.assertFalse(BorrowingRequest.objects.exists())

        with patch(
            "apps.borrowing.services.create_event",
            side_effect=AssertionError("handler must not run on replay"),
        ):
            replay = self.post(
                "/api/v1/borrowing-requests/", body, self.student, key=KEY)
        self.assert_error(replay, 503, "SERVICE_UNAVAILABLE")
        self.assertEqual(replay["Retry-After"], "1")
        self.assertEqual(replay["Idempotent-Replay"], "true")
        self.assertFalse(BorrowingRequest.objects.exists())
