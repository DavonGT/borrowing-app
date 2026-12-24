"""Request-processing helpers for Idempotency-Key commands (API_SPECIFICATION.md §10)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.idempotency.models import IdempotencyRecord
from config.api_errors import ApiError, error_payload

RETENTION = timedelta(days=30)


@dataclass(frozen=True)
class IdempotentOutcome:
    status_code: int
    body: object
    replay: bool = False


def validate_idempotency_key(key):
    if not isinstance(key, str) or not (16 <= len(key) <= 64):
        raise ApiError(
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            details=[{"field": "header.Idempotency-Key",
                      "message": "Idempotency-Key must be 16–64 printable ASCII characters."}],
            status_code=400,
        )
    if any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in key):
        raise ApiError(
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            details=[{"field": "header.Idempotency-Key",
                      "message": "Idempotency-Key must contain printable ASCII characters."}],
            status_code=400,
        )
    return key


def canonical_request(operation, path_params=None, body=None):
    payload = {
        "operation": operation,
        "path": path_params or {},
        "body": {} if body is None else body,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def request_fingerprint(operation, path_params=None, body=None):
    canonical = canonical_request(operation, path_params, body)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _error_body(code, message, details=None, request_id=None):
    return error_payload(code=code, message=message, details=details or [],
                         request_id=request_id)


def _stored_error(body, status_code):
    err = (body or {}).get("error", {}) if isinstance(body, dict) else {}
    headers = {"Idempotent-Replay": "true"}
    if status_code == 503:
        headers["Retry-After"] = "1"
    return ApiError(
        code=err.get("code", "ERROR"),
        message=err.get("message", "Request failed."),
        details=err.get("details", []),
        status_code=status_code,
        headers=headers,
    )


def execute_idempotent(actor, key, operation, path_params, body, handler,
                       request_id=None, now=None):
    """Execute ``handler`` at most once for (actor, key).

    ``handler`` receives no arguments and returns ``(status_code, response_body)`` or
    ``(status_code, response_body, resource_type, resource_id)``. Deterministic 4xx errors and
    5xx errors are stored and replayed; 401 and 429 delete the record.
    """
    validate_idempotency_key(key)
    if actor is None or not getattr(actor, "is_authenticated", False):
        raise ApiError(code="AUTHENTICATION_REQUIRED", message="Authentication required.",
                       status_code=401)
    fingerprint = request_fingerprint(operation, path_params, body)
    now = now or timezone.now()
    outcome = None
    pending_error = None
    unexpected_error = None

    with transaction.atomic():
        record = (
            IdempotencyRecord.objects.select_for_update()
            .filter(actor=actor, idempotency_key=key)
            .first()
        )
        if record is not None and record.expires_at <= now:
            record.delete()
            record = None

        created = False
        if record is None:
            try:
                with transaction.atomic():
                    record = IdempotencyRecord.objects.create(
                        idempotency_key=key,
                        actor=actor,
                        operation=operation,
                        request_fingerprint=fingerprint,
                        created_at=now,
                        expires_at=now + RETENTION,
                    )
                created = True
            except IntegrityError:
                record = (
                    IdempotencyRecord.objects.select_for_update()
                    .get(actor=actor, idempotency_key=key)
                )

        if not created:
            if record.operation != operation or record.request_fingerprint != fingerprint:
                pending_error = ApiError(
                    code="IDEMPOTENCY_KEY_REUSED",
                    message="This idempotency key was already used for a different request.",
                    status_code=409,
                )
            elif record.response_status is None:
                pending_error = ApiError(
                    code="IDEMPOTENCY_IN_PROGRESS",
                    message="An identical request is still being processed. Retry shortly.",
                    status_code=409,
                    headers={"Retry-After": "1"},
                )
            elif record.response_status >= 400:
                pending_error = _stored_error(record.response_body, record.response_status)
            else:
                outcome = IdempotentOutcome(
                    record.response_status, record.response_body, replay=True)
        else:
            try:
                with transaction.atomic():
                    result = handler()
                if len(result) == 2:
                    status_code, response_body = result
                    resource_type, resource_id = None, None
                else:
                    status_code, response_body, resource_type, resource_id = result
                record.response_status = int(status_code)
                record.response_body = response_body
                record.resource_type = resource_type
                record.resource_id = resource_id
                record.save(update_fields=[
                    "response_status", "response_body", "resource_type", "resource_id"])
                outcome = IdempotentOutcome(int(status_code), response_body, replay=False)
            except ApiError as exc:
                if exc.status_code in (401, 429):
                    record.delete()
                    pending_error = exc
                else:
                    body_out = _error_body(
                        exc.api_code, exc.api_message, exc.api_details, request_id)
                    record.response_status = exc.status_code
                    record.response_body = body_out
                    record.save(update_fields=["response_status", "response_body"])
                    pending_error = exc
            except DjangoValidationError as exc:
                details = [{"message": m} for m in exc.messages]
                body_out = _error_body(
                    "VALIDATION_ERROR", "Request validation failed.", details, request_id)
                record.response_status = 400
                record.response_body = body_out
                record.save(update_fields=["response_status", "response_body"])
                pending_error = ApiError(
                    code="VALIDATION_ERROR", message="Request validation failed.",
                    details=details, status_code=400)
            except Exception as exc:
                body_out = _error_body(
                    "INTERNAL_ERROR", "An unexpected error occurred.", [], request_id)
                record.response_status = 500
                record.response_body = body_out
                record.save(update_fields=["response_status", "response_body"])
                unexpected_error = exc

    if unexpected_error is not None:
        raise unexpected_error
    if pending_error is not None:
        raise pending_error
    return outcome
