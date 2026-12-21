"""Password policy helpers (SECURITY.md §6.2, SD-3)."""
from __future__ import annotations

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

MIN_LENGTH = 12
MAX_LENGTH = 128


def validate_password_for_account(password, account=None):
    password = password or ""
    errors = []
    if len(password) < MIN_LENGTH:
        errors.append(f"Password must be at least {MIN_LENGTH} characters.")
    if len(password) > MAX_LENGTH:
        errors.append(f"Password must be at most {MAX_LENGTH} characters.")
    if not errors:
        try:
            validate_password(password, user=account)
        except ValidationError as exc:
            errors.extend(exc.messages)
    if account is not None and password:
        lowered = password.lower()
        tokens = [t for t in (account.full_name or "").replace("-", " ").split() if len(t) >= 3]
        if any(token.lower() in lowered for token in tokens):
            errors.append("Password is too similar to your name.")
    if errors:
        raise ValidationError(errors)
