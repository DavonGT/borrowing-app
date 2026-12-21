# QR-Based Borrowing Management System

Department equipment borrowing and inventory management for Android (students/staff), a Django REST
API backend, and a Django Templates + Bootstrap administration interface. See `AGENTS.md` and
`docs/` for requirements, architecture, and decisions.

This repository currently contains the Phase 0 scaffold only. No borrowing, inventory, return, or
authentication workflow is implemented yet.

## Repository layout

| Path | Purpose |
|---|---|
| `backend/` | Django project (`config/`) and domain apps (`apps/accounts`, `inventory`, `borrowing`, `returns`, `audit`, `administration`) with layer placeholders |
| `backend/apps/administration/` | Administration templates, local Bootstrap 5.3.9 assets, and scaffold view |
| `android/` | Native Java Android app scaffold (Gradle wrapper, `app/` module, Room/network/testing foundations) |
| `docs/` | Requirements, rules, architecture, API/QR/security/offline specs, task list, decision log, version pins |

Pinned versions are recorded in `docs/VERSION_PINS.md`.

## Prerequisites

- Python 3.13 (local verification used 3.13.5)
- JDK 21 (local verification used OpenJDK 21.0.13.1)
- Android SDK with platform 36 and build-tools 36.0.0 (`ANDROID_HOME` or `android/local.properties`)
- PostgreSQL 18.x for production deployments only (not needed for local SQLite development/tests)

## Backend local setup

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements/dev.txt
cp .env.example .env
set -a; . ./.env; set +a
cd backend
python manage.py migrate
python manage.py check
python manage.py runserver
```

Requirements are pinned in `backend/requirements/base.txt`; `dev.txt`, `test.txt`, and `prod.txt`
extend it. Settings are split into `config.settings.dev`, `config.settings.test`, and
`config.settings.prod`. Required environment variables are validated at startup; production
refuses SQLite and short/missing secrets. `.env` is never committed and Django does not load it
automatically. `MFA_ENCRYPTION_KEY` (at least 32 bytes) is required and encrypts TOTP secrets
at rest; set it to a separate random value from `DJANGO_SECRET_KEY`. The administration
interface is served at `/administration/` and uses bundled Bootstrap assets only (no CDN).
Staff sign in with password; administrators must enroll/verify TOTP; password reset tokens are
generated from user management (administrators) and delivered out of band.

## Backend tests

```sh
cd backend
DJANGO_SETTINGS_MODULE=config.settings.test ../.venv/bin/python manage.py test
```

The test profile uses in-memory SQLite by default. To run against PostgreSQL, set
`DJANGO_TEST_DB=postgresql`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, and `DB_HOST` (optional
`TEST_DB_NAME`). PostgreSQL must be owned by the deployment/test environment.

## Android local setup and build

Set `ANDROID_HOME` (or create `android/local.properties` with `sdk.dir=...`). The API base URL is
not committed; supply an HTTPS URL at build time:

```sh
cd android
./gradlew :app:testDebugUnitTest
./gradlew :app:assembleDebug -PborrowingApiBaseUrl=https://api.example.edu/
./gradlew :app:compileDebugAndroidTestJavaWithJavac
# With a connected device/emulator:
./gradlew :app:connectedDebugAndroidTest
```

The URL may also be supplied via the `BORROWING_API_BASE_URL` environment variable. Java and XML
layouts only; `minSdk` 26, `compileSdk`/`targetSdk` 36, Material 3 theme, Room database with the
approved `pending_operation` queue entity, CameraX + bundled ML Kit barcode scanning dependency,
and an OkHttp/Gson API client foundation.

## Current limitations

- The administration scaffold has no authentication or TOTP enforcement yet; do not expose it.
- API endpoints under `/api/v1/` are empty placeholders.
- PostgreSQL migrations/tests and Android instrumentation tests were not executed locally because
  PostgreSQL and the target device matrix are external prerequisites (`TASK-M0-13`).
