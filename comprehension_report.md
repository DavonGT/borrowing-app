## What this proposes

The document defines Phase 1 workflows for students, external borrowers, staff, and administrators across the Android app and administration interface. It describes authentication, item registration and labeling, requests, approval, pickup, returns, maintenance, inventory management, and overdue handling, including server rules, failure branches, and audit records. Shared-state changes require server confirmation; scans identify items but do not authorize actions. Several policy details remain open for approval.

## How the existing system works, per this document

The document does not describe an existing implementation or deployed system; it specifies intended behavior and says it authorizes no implementation. Per these flows, the server is authoritative for permissions, item state, and transaction outcomes, while the app can cache inventory and browse offline. Requests become pending when submitted, approval reserves equipment, pickup starts a loan, and return closes loan lines while restoring availability only when the condition permits.

## Findings

### Competing pending requests are not addressed — Major

**Affected scope:** Flow 4, “Borrowing request”; Flow 5, “Borrowing approval and rejection.”

The document says a pending request does not reserve equipment, while claiming the flow avoids double-promising. Different borrowers can submit requests for the same available item, and only approval rechecks availability. Clarify that requests may conflict and define how staff handle competing pending requests.

### Unlabeled registered equipment may appear borrowable — Major

**Affected scope:** Flow 2, “Equipment registration.”

Registration creates an item as `AVAILABLE`, but the rules say it must not enter circulation without a verified label. The postconditions say it remains unlabeled until Flow 3, without saying whether it is borrowable during that interval. Specify how its state or visibility prevents borrowing before labeling is complete.

### “Serialized” is undefined — Nit

**Affected scope:** Scope statement; Flow 2.

`SERIALIZED` is identified as the only operable Phase 1 item kind, and bulk lots are deferred, but the document does not explain what “serialized” means. Add a brief definition of what qualifies for registration.
