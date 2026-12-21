"""Single append-only audit creation service."""

import copy

from apps.audit.constants import AUDIT_ACTIONS, AUDIT_RESULTS
from apps.audit.models import AuditEvent

SENSITIVE_KEY_PARTS = (
    "password", "token", "secret", "authorization", "totp", "recovery_code", "code_hash",
)


def _reject_sensitive(value, path="values"):
    if isinstance(value, dict):
        for key, nested in value.items():
            lowered = str(key).lower()
            if any(part in lowered for part in SENSITIVE_KEY_PARTS):
                raise ValueError(f"Sensitive key '{path}.{key}' cannot be stored in an audit event.")
            _reject_sensitive(nested, f"{path}.{key}")
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _reject_sensitive(nested, f"{path}[{index}]")


def create_event(
    *,
    action,
    target_type,
    result="SUCCESS",
    actor=None,
    actor_role_snapshot=None,
    target_id=None,
    before_values=None,
    after_values=None,
    reason=None,
    request_correlation_id=None,
    occurred_at=None,
):
    if action not in AUDIT_ACTIONS:
        raise ValueError(f"Unknown audit action: {action}")
    if result not in AUDIT_RESULTS:
        raise ValueError(f"Unknown audit result: {result}")
    if actor is not None and actor_role_snapshot is None:
        actor_role_snapshot = actor.role
    if before_values is not None:
        _reject_sensitive(before_values, "before_values")
    if after_values is not None:
        _reject_sensitive(after_values, "after_values")
    kwargs = dict(
        actor=actor,
        actor_role_snapshot=actor_role_snapshot,
        action=action,
        target_type=target_type,
        target_id=target_id,
        result=result,
        before_values=copy.deepcopy(before_values),
        after_values=copy.deepcopy(after_values),
        reason=reason,
        request_correlation_id=(request_correlation_id or None),
    )
    if occurred_at is not None:
        kwargs["occurred_at"] = occurred_at
    return AuditEvent.objects.create(**kwargs)
