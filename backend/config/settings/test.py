"""Test settings: in-memory SQLite by default; PostgreSQL selectable for concurrency tests.

This module is for tests only. It never overrides production startup configuration.
"""
from __future__ import annotations

import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-secret-not-for-deployment")
os.environ.setdefault("MFA_ENCRYPTION_KEY", "test-only-mfa-encryption-key-32-bytes")
os.environ.setdefault("DJANGO_DEBUG", "False")
os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "testserver,localhost,127.0.0.1")

from .base import *  # noqa: E402,F401,F403

DEBUG = False
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS") or ["testserver"]  # noqa: F405

if os.environ.get("DJANGO_TEST_DB", "sqlite").strip().lower() == "postgresql":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": required_env("DB_NAME"),  # noqa: F405
            "USER": required_env("DB_USER"),  # noqa: F405
            "PASSWORD": required_env("DB_PASSWORD"),  # noqa: F405
            "HOST": required_env("DB_HOST"),  # noqa: F405
            "PORT": os.environ.get("DB_PORT", "5432").strip() or "5432",
            "TEST": {"NAME": os.environ.get("TEST_DB_NAME", "test_borrowing")},
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        }
    }

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
TEST_RUNNER = "django.test.runner.DiscoverRunner"
AUTH_PROGRESSIVE_DELAY_BASE_SECONDS = 0
