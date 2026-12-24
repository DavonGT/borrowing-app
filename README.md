# QR-Based Borrowing Management System

Department equipment borrowing and inventory management for Android (students/staff), a Django REST
API backend, and a Django Templates + Bootstrap administration interface. See `AGENTS.md` and
`docs/` for requirements, architecture, and decisions.

This repository contains the Phase 0 delivery foundations, M1 (platform foundation,
authentication, authorization, audit, MFA, user administration, idempotency foundation, and
administration interface), M2 backend inventory (categories, equipment registration/edit/
archival, QR identifiers and payload codec, state-transition history, identifier replacement,
scan-resolution/manual lookup API, label PDF generation, inventory admin pages, and audit
coverage), M3 backend borrowing (request submission, three-active-loan quota, overdue blocking
and administrator override, approval/rejection, atomic 48-hour reservations and expiry jobs,
pickup/loans, reservation cancellation, borrower APIs, admin pages, and audit coverage), and the
Phase 2 authentication and authorization foundation for the Android client (login,
Keystore-encrypted session storage, single-flight token refresh/expiry handling, explicit/offline
sign-out, and an authentication-gated home screen). Returns (M4), M5 reporting/audit review, and
the remaining Android client workflows are not implemented yet; see
`docs/TASKS.md`, `docs/LABEL_PRINTING_PROCEDURE.md`, and `docs/TEST_PLAN.md` §18.5 for the
current status and execution record.

## Repository layout

| Path | Purpose |
|---|---|
| `backend/` | Django project (`config/`) and domain apps (`apps/accounts`, `inventory`, `borrowing`, `returns`, `audit`, `administration`); inventory and borrowing are implemented, returns remains a placeholder |
| `backend/apps/administration/` | Administration templates, local Bootstrap 5.3.9 assets, and scaffold view |
| `android/` | Native Java Android app (Gradle wrapper, `app/` module, authentication UI/session layers, Room/network/testing foundations) |
| `scripts/` | Local test harnesses, including `run_android_auth_integration.py` for Android-to-Django HTTPS authentication integration tests |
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

Android authentication uses a direct Android Keystore non-exportable AES-256-GCM key to encrypt
the session file (no Jetpack Security Crypto, no plain preferences/Room/files/logs, atomic file
replacement, backup disabled, `FLAG_SECURE` on auth screens). The access token (15 minutes) is
refreshed once via the rotating refresh token (7 days); failed refresh clears credentials and
returns to login, while network failures retain credentials. Explicit sign-out revokes the server
session and clears local user-scoped data; offline sign-out warns that the server session remains
active until expiry.

To run the env-gated Android-to-Django HTTPS integration tests (temporary SQLite DB, seeded
student/staff/admin accounts, self-signed test certificate, real Django WSGI over TLS):

```sh
python3 scripts/run_android_auth_integration.py
```

## Current limitations

- Returns (M4), reporting/audit review (M5), and Android inventory/borrowing/return product
  workflows are not implemented yet.
- Backend tests passed on SQLite (221 total tests, including 59 borrowing tests with 4
  PostgreSQL-gated concurrency tests skipped and saved-image QR label verification); the
  PostgreSQL rerun for the M2/M3 schemas and concurrency suite is pending because local PostgreSQL
  credentials were unavailable. Physical printer/stock/lighting label checks also remain pending
  (saved-image verification per `DL-30`).
- The Android API client currently covers authentication and `/me/` endpoints only; inventory,
  borrowing, and return DTOs/endpoints follow in later milestones.
- Android JVM unit tests use in-process HTTP stubs; the real Django HTTPS integration tests are
  env-gated by `BORROWING_IT_BASE_URL` and `BORROWING_IT_CA_CERT` and are run through the
  integration script above.
- GitHub Actions CI has not been executed on a CI runner (on hold; tracked under `TASK-M0-12` and
  `TASK-M1-18`).
- PostgreSQL 18 CI-runner verification and the full Android device matrix remain pending;
  recorded local PostgreSQL 17.12 and connected-device results are in `docs/TEST_PLAN.md` §18.5.
- External prerequisites (`TASK-M0-13`: device matrix, label printer, equipment list, production
  infrastructure/operations contacts, security email) and Phase 0 exit sign-off (`TASK-M0-14`)
  remain open.
