"""Environment parsing shared by the Django settings modules."""
from __future__ import annotations

import os
from collections.abc import Mapping

from django.core.exceptions import ImproperlyConfigured


def required_env(name: str, env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    value = source.get(name, "").strip()
    if not value:
        raise ImproperlyConfigured(
            f"{name} is required. Set it in the process environment or deployment "
            "configuration; see .env.example."
        )
    return value


def env_bool(name: str, default: bool, env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    raw = source.get(name)
    if raw is None or raw.strip() == "":
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ImproperlyConfigured(f"{name} must be a boolean value, got {raw!r}.")


def env_list(name: str, default: str = "", env: Mapping[str, str] | None = None) -> list[str]:
    source = os.environ if env is None else env
    raw = source.get(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def postgres_database_from_env(env: Mapping[str, str] | None = None) -> dict[str, object]:
    """Build the production PostgreSQL connection from explicit environment values."""
    source = os.environ if env is None else env
    engine_override = source.get("DB_ENGINE", "").strip()
    if engine_override and engine_override != "django.db.backends.postgresql":
        raise ImproperlyConfigured(
            "Production requires PostgreSQL (DB_ENGINE=django.db.backends.postgresql); "
            f"SQLite or another engine is not permitted, got {engine_override!r}."
        )
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": required_env("DB_NAME", source),
        "USER": required_env("DB_USER", source),
        "PASSWORD": required_env("DB_PASSWORD", source),
        "HOST": required_env("DB_HOST", source),
        "PORT": source.get("DB_PORT", "5432").strip() or "5432",
        "CONN_MAX_AGE": int(source.get("DB_CONN_MAX_AGE", "60")),
    }
