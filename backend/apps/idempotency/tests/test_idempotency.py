from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.accounts.constants import ROLE_STUDENT
from apps.accounts.models import Account
from apps.idempotency.models import IdempotencyRecord
from apps.idempotency.services import execute_idempotent, request_fingerprint
from config.api_errors import ApiError

KEY = "12345678-1234-4234-8234-123456789012"


class IdempotencyServiceTests(TestCase):
    def setUp(self):
        self.actor = Account.objects.create_user(
            username="student", full_name="Student One", role=ROLE_STUDENT,
            password="valid-password-123")
        self.other = Account.objects.create_user(
            username="student2", full_name="Student Two", role=ROLE_STUDENT,
            password="valid-password-123")

    def test_first_request_replay_and_payload_conflict(self):
        calls = []

        def handler():
            calls.append(1)
            return 201, {"id": 42, "status": "created"}, "BORROWING_REQUEST", 42

        first = execute_idempotent(
            self.actor, KEY, "submit_request", {}, {"lines": [{"equipment_id": 7}]}, handler)
        self.assertEqual(first.status_code, 201)
        self.assertFalse(first.replay)
        self.assertEqual(calls, [1])
        record = IdempotencyRecord.objects.get(actor=self.actor, idempotency_key=KEY)
        self.assertEqual(record.resource_type, "BORROWING_REQUEST")
        self.assertEqual(record.resource_id, 42)
        self.assertEqual(record.request_fingerprint,
                         request_fingerprint("submit_request", {}, {"lines": [{"equipment_id": 7}]}))
        self.assertEqual(record.expires_at - record.created_at, timedelta(days=30))

        replay = execute_idempotent(
            self.actor, KEY, "submit_request", {}, {"lines": [{"equipment_id": 7}]}, handler)
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(replay.body, {"id": 42, "status": "created"})
        self.assertTrue(replay.replay)
        self.assertEqual(len(calls), 1)

        with self.assertRaises(ApiError) as ctx:
            execute_idempotent(
                self.actor, KEY, "submit_request", {}, {"lines": [{"equipment_id": 8}]}, handler)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.api_code, "IDEMPOTENCY_KEY_REUSED")
        self.assertEqual(len(calls), 1)

        # Same key is scoped per actor.
        other_result = execute_idempotent(
            self.other, KEY, "submit_request", {}, {"lines": [{"equipment_id": 7}]}, handler)
        self.assertFalse(other_result.replay)
        self.assertEqual(len(calls), 2)

    def test_path_parameters_and_operation_are_part_of_fingerprint(self):
        calls = []
        handler = lambda: (calls.append(1) or (200, {"ok": True}))
        execute_idempotent(self.actor, KEY, "approve_request", {"id": 1}, {}, handler)
        with self.assertRaises(ApiError) as ctx:
            execute_idempotent(self.actor, KEY, "approve_request", {"id": 2}, {}, handler)
        self.assertEqual(ctx.exception.api_code, "IDEMPOTENCY_KEY_REUSED")
        with self.assertRaises(ApiError) as ctx:
            execute_idempotent(self.actor, KEY, "reject_request", {"id": 1}, {}, handler)
        self.assertEqual(ctx.exception.api_code, "IDEMPOTENCY_KEY_REUSED")
        self.assertEqual(len(calls), 1)

    def test_key_validation(self):
        handler = lambda: (200, {"ok": True})
        for bad in [None, "", "short", "x" * 65, "has space in key 123", "tab\tkey-1234567890"]:
            with self.assertRaises(ApiError) as ctx:
                execute_idempotent(self.actor, bad, "op", {}, {}, handler)
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertEqual(ctx.exception.api_code, "VALIDATION_ERROR")
        # 16 and 64 chars accepted.
        execute_idempotent(self.actor, "a" * 16, "op", {}, {}, handler)
        execute_idempotent(self.actor, "b" * 64, "op", {}, {}, handler)

    def test_deterministic_4xx_error_is_stored_and_replayed(self):
        calls = []

        def handler():
            calls.append(1)
            raise ApiError(code="EQUIPMENT_NOT_AVAILABLE", message="Item unavailable.",
                           details=[{"field": "lines", "message": "unavailable"}], status_code=409)

        with self.assertRaises(ApiError) as first:
            execute_idempotent(self.actor, KEY, "submit_request", {}, {"x": 1}, handler)
        self.assertEqual(first.exception.status_code, 409)
        self.assertEqual(len(calls), 1)
        self.assertEqual(IdempotencyRecord.objects.get().response_status, 409)

        with self.assertRaises(ApiError) as replay:
            execute_idempotent(self.actor, KEY, "submit_request", {}, {"x": 1}, handler)
        self.assertEqual(replay.exception.status_code, 409)
        self.assertEqual(replay.exception.api_code, "EQUIPMENT_NOT_AVAILABLE")
        self.assertEqual(replay.exception.headers.get("Idempotent-Replay"), "true")
        self.assertEqual(len(calls), 1)

    def test_401_and_429_are_not_stored_and_can_retry(self):
        calls = []

        def unauthorized():
            calls.append("401")
            raise ApiError(code="AUTHENTICATION_REQUIRED", message="Authentication required.",
                           status_code=401)

        with self.assertRaises(ApiError):
            execute_idempotent(self.actor, KEY, "op", {}, {}, unauthorized)
        self.assertFalse(IdempotencyRecord.objects.filter(actor=self.actor).exists())

        def limited():
            calls.append("429")
            raise ApiError(code="RATE_LIMITED", message="Too many requests.", status_code=429,
                           headers={"Retry-After": "5"})

        with self.assertRaises(ApiError):
            execute_idempotent(self.actor, KEY, "op", {}, {}, limited)
        self.assertFalse(IdempotencyRecord.objects.filter(actor=self.actor).exists())

        outcome = execute_idempotent(self.actor, KEY, "op", {}, {}, lambda: (201, {"ok": True}))
        self.assertEqual(outcome.status_code, 201)
        self.assertEqual(calls, ["401", "429"])

    def test_5xx_failure_is_retained_and_replayed(self):
        calls = []

        def failing():
            calls.append(1)
            raise ApiError(code="SERVICE_UNAVAILABLE", message="Retry later.",
                           status_code=503, headers={"Retry-After": "2"})

        with self.assertRaises(ApiError) as first:
            execute_idempotent(self.actor, KEY, "op", {}, {"a": 1}, failing)
        self.assertEqual(first.exception.status_code, 503)
        record = IdempotencyRecord.objects.get(actor=self.actor, idempotency_key=KEY)
        self.assertEqual(record.response_status, 503)

        with self.assertRaises(ApiError) as replay:
            execute_idempotent(self.actor, KEY, "op", {}, {"a": 1}, failing)
        self.assertEqual(replay.exception.status_code, 503)
        self.assertEqual(replay.exception.headers.get("Retry-After"), "1")
        self.assertEqual(len(calls), 1)

    def test_unexpected_exception_is_stored_as_500_and_replayed(self):
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("database exploded")

        with self.assertRaises(RuntimeError):
            execute_idempotent(self.actor, KEY, "op", {}, {"a": 1}, boom)
        record = IdempotencyRecord.objects.get(actor=self.actor, idempotency_key=KEY)
        self.assertEqual(record.response_status, 500)
        self.assertEqual(record.response_body["error"]["code"], "INTERNAL_ERROR")

        with self.assertRaises(ApiError) as replay:
            execute_idempotent(self.actor, KEY, "op", {}, {"a": 1}, boom)
        self.assertEqual(replay.exception.status_code, 500)
        self.assertEqual(replay.exception.api_code, "INTERNAL_ERROR")
        self.assertEqual(len(calls), 1)

    def test_in_progress_record_returns_conflict_with_retry_after(self):
        now = timezone.now()
        IdempotencyRecord.objects.create(
            actor=self.actor, idempotency_key=KEY, operation="op",
            request_fingerprint=request_fingerprint("op", {}, {"a": 1}),
            created_at=now, expires_at=now + timedelta(days=30))
        called = []
        with self.assertRaises(ApiError) as ctx:
            execute_idempotent(self.actor, KEY, "op", {}, {"a": 1},
                               lambda: called.append(1) or (200, {}))
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.api_code, "IDEMPOTENCY_IN_PROGRESS")
        self.assertEqual(ctx.exception.headers.get("Retry-After"), "1")
        self.assertEqual(called, [])

    def test_expired_record_allows_new_execution(self):
        calls = []
        handler = lambda: (calls.append(1) or (200, {"n": len(calls)}))
        execute_idempotent(self.actor, KEY, "op", {}, {"a": 1}, handler)
        old = timezone.now() - timedelta(days=31)
        IdempotencyRecord.objects.filter(actor=self.actor, idempotency_key=KEY).update(
            created_at=old, expires_at=old + timedelta(days=30))
        outcome = execute_idempotent(self.actor, KEY, "op", {}, {"a": 2}, handler)
        self.assertFalse(outcome.replay)
        self.assertEqual(outcome.body, {"n": 2})
        self.assertEqual(IdempotencyRecord.objects.count(), 1)
