"""Local development settings: SQLite only, verbose errors, local hosts."""
from __future__ import annotations

import os

from .base import *  # noqa: F401,F403

DEBUG = True

_hosts = env_list("DJANGO_ALLOWED_HOSTS")
ALLOWED_HOSTS = _hosts or ["localhost", "127.0.0.1", "[::1]"]

_sqlite_path = os.environ.get("DJANGO_SQLITE_PATH", "").strip()
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": _sqlite_path or BASE_DIR / "db.sqlite3",  # noqa: F405
    }
}
