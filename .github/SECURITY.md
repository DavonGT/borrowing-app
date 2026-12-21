# Security Policy

## Reporting a vulnerability

Use GitHub **private security advisories** for this repository (Security → Report a vulnerability).
Do not open a public issue, pull request, or discussion containing vulnerability details.

Department security contact: `security@<department-domain>`

> **Placeholder:** This role-based address is recorded under `docs/SECURITY.md` SD-12. Replace
> `<department-domain>` with the confirmed institutional domain before production deployment.

Include the affected component, reproduction steps, impact, and any suggested remediation. Do not
include passwords, bearer tokens, TOTP secrets, recovery codes, or personal data in a report.

## Scope

The Android client, Django backend and REST API, administration interface, and deployment
configuration described in `docs/ARCHITECTURE.md` and `docs/API_SPECIFICATION.md`.

The security requirements and controls are defined in `docs/SECURITY.md`.
