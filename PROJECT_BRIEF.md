# Project Brief — QR-Based Borrowing Management System

**Status:** Approved v1.0 · **Owner and approver:** Davon Aseo · **Approved:** 2026-12-13

This document defines the vision, problem, users, and objectives of the project. It is the
entry point for all other documentation. It authorizes no implementation on its own; detailed
requirements, architecture, and data models are separate documents.

**Contents:** [1. Problem](#1-problem-statement) · [2. Background](#2-background-and-justification) ·
[3. Users](#3-target-users) · [4. Objectives](#4-project-objectives) · [5. Solution](#5-proposed-solution) ·
[6. Boundaries](#6-project-boundaries) · [7. Success criteria](#7-success-criteria) ·
[8. Decisions](#8-decisions-and-remaining-questions) · [9. Glossary](#9-glossary)

**Revision history**

| Version | Date | Change |
|---|---|---|
| v0.1 | 2026-12-13 | Initial brief. |
| v0.2 | 2026-12-13 | Resolved structural gaps: asset-code fallback, overdue enforcement, account model, data migration, phasing, pickup verification, lost-item handling. Added assumptions, glossary, scale profile. |
| v0.3 | 2026-12-13 | Settled all twelve open questions: state model with reservation expiry, PostgreSQL, loan durations and quota, staff self-approval, external enrollment, borrower type, lot lineage, bulk return condition, damage routing, lost grace period, overdue override, requirements source. |
| v1.0 | 2026-12-13 | Approved by Davon Aseo. No content changes. |

---

## 1. Problem Statement

The department owns physical equipment that is lent out to students, to department staff, and to
staff from other university departments. Today that lending is tracked informally — paper
logbooks, chat messages, spreadsheets, and verbal agreements.

This produces recurring, concrete failures:

- **Uncertain availability.** No authoritative answer to "is this unit available, and where is it?"
  Staff must physically search shelves before promising equipment.
- **Lost and untraceable items.** Records do not reliably connect a specific physical unit to a
  specific borrower, so items disappear without accountability.
- **No dependable due dates.** Overdue equipment is discovered late or not at all, and there is no
  consistent way to spot an overdue loan or act on it before it becomes a loss.
- **Unenforceable return condition.** Damage and missing components are recorded inconsistently
  or not at all, so responsibility cannot be established and the department has no defensible
  record when it needs one. (Recovering costs is a separate matter this system does not handle;
  what is missing today is the evidence.)
- **No borrowing history.** Historical usage cannot be audited, reported, or used to justify
  future equipment purchases.
- **Duplicate and conflicting requests.** Two people can be promised the same item because no
  single record of commitment exists.
- **Uneven authorization.** Anyone with logbook access can effectively approve lending, with no
  traceable approver and no separation between requesting and approving.

The core problem is not the absence of a database. It is the absence of a **single authoritative
record of custody**: who holds which physical item, since when, until when, in what condition, and
under whose approval.

## 2. Background and Justification

**Context.** The department maintains equipment used for coursework, laboratory work, projects,
and events. Demand is bursty — heavy around deadlines and term projects — and the same item is
often wanted by several people at once. Equipment is department property, not personal property,
so losses are institutional costs.

**Why paper and spreadsheets fail here.** A logbook records intent at the moment of writing, but
it cannot enforce rules. It cannot prevent a second borrower from being promised the same unit, it
cannot express "this item is under maintenance," it cannot reliably attribute a return to the
correct transaction, and it degrades quickly when multiple staff members write in it concurrently.
Spreadsheets improve lookup but still lack atomic updates, constraints, and access control.

**Why QR now.** The bottleneck in any manual system is identification: reading a serial number or
hunting a name in a list. A QR label turns identifying a physical unit into a single scan, which
makes the correct workflow faster than the informal one. This is the difference between a system
that gets used and one that gets bypassed.

**Why a server is required.** Equipment availability is shared, contested state. Two devices
cannot independently decide that the same unit is free. The department therefore needs a single
authoritative source for inventory and custody, with the server as the enforcement point for
borrowing rules, and the mobile app as the fast, offline-tolerant client.

**Cost of inaction.** Continued losses, staff time spent on manual reconciliation, inability to
produce usage reports, and no defensible record when an item is damaged or missing.

**Basis of this justification.** The argument above rests on the daily experience of the people
running the current process, not on measured data. No baseline exists: the department does not
currently track loss rates, overdue counts, or staff hours spent reconciling manually, because the
absence of that record is part of the problem. The justification is therefore provisional by
nature, and §7 defines what to measure so it can be confirmed or corrected once the system is in
use.

## 3. Target Users

### 3.1 Borrowers

Anyone who may hold equipment. Borrowing is not a student-only activity; the borrower set is:

- **Students** of the department.
- **Department staff**, who borrow equipment for classes, laboratories, and events in addition to
  their operational duties.
- **External borrowers** — university staff from other departments. They are legitimate borrowers
  but are not department members and hold no operational role in this system.

All borrowers request equipment, see whether a request is pending, approved, or rejected, track
due dates, and review their own borrowing history. They have no authority over inventory,
approvals, or other borrowers' records.

**Needs:** clear availability information, fast request submission, unambiguous status and
deadlines, and confidence that a confirmed request will actually be honored at pickup. External
borrowers additionally need a low-friction way to be identified and held accountable without
being given departmental system privileges.

### 3.2 Department Staff (operators and borrowers)

The primary daily users. They check the borrower's ID against the named account before releasing
equipment, scan QR labels to identify items, process returns, inspect condition, and approve or
reject requests within their assigned permissions.

Department staff are **dual-role**: the same person may be an operator and a borrower. Operating
privileges and borrower identity are therefore separate concerns — holding the `STAFF` role does
not make someone's own borrowing request self-approvable, and the system must not treat "is staff"
as equivalent to "may act on this transaction."

**Needs:** a workflow that is faster than the logbook, handles damaged or unreadable labels, works
despite flaky connectivity, and never lets them accidentally double-book an item.

### 3.3 Administrators (governance)

Manage users, roles, and permissions; maintain equipment, categories, and identifiers; monitor
activity; generate reports; and review audit logs.

**Needs:** accurate inventory state, complete traceability of consequential actions, and control
over who may approve or modify what.

### 3.4 The Department (institutional stakeholder)

Owns the equipment and bears the cost of loss, damage, and staff time. Needs defensible records,
usage reporting to justify purchases, and assurance that access is controlled.

## 4. Project Objectives

**Primary objective.** Establish a single authoritative, auditable record of equipment custody —
what is owned, who holds it, since when, until when, in what condition, approved by whom — and
make the correct workflow faster than the informal one.

**Specific objectives.**

1. **Authoritative inventory.** Every registered item is identified by a stable, unique QR
   identifier and an explicit state. Identifiable equipment is tracked per unit; fungible
   equipment (chairs, tables, cables) is tracked per lot by quantity. No unit can hold two active
   borrowing transactions, and no lot can lend more units than it holds.
2. **Rule-enforcing transactions.** Borrowing and returns are atomic server-side operations that
   validate eligibility, availability, and approval authority, and that decrement or restore lot
   quantities without overselling under concurrency. The backend, not the app, is the authoritative
   enforcement point.
3. **Fast identification.** Scanning a QR label identifies a unit or a lot in one action, with
   manual asset-code lookup as a fallback for damaged labels. Bulk borrowing is a quantity entry
   against a lot, not one scan per chair.
4. **Honest availability.** Displayed availability reflects a validated current state, never a
   cached guess presented as confirmed.
5. **Verified returns.** Returns capture date, condition, and discrepancies, at unit level for
   serialized items and as returned quantities per condition for bulk lots. Damaged or incomplete
   equipment is not returned to available stock automatically.
6. **Traceability.** Every consequential action — registration, modification, identifier
   replacement, lot split, lot merge, quantity adjustment, approval, rejection, pickup, return,
   condition change, lost declaration, permission change, archival — is recorded with actor,
   action, target, before/after values where meaningful, and timestamp, and is visible only to
   authorized roles.
7. **Enforced roles and separation of duties.** Borrowing eligibility and operational authority
   are distinct: a person's role as borrower never grants approval power over their own
   transaction. Students cannot approve their own requests, process their own returns, or touch
   inventory; staff operate strictly within granted permissions; administrative operations are
   protected server-side. External borrowers hold no operational permissions at all.
8. **Workable connectivity handling.** Scanning and cached viewing tolerate interruptions;
   shared-state transactions require server authorization, and pending work is never presented as
   confirmed.
9. **Preserved history.** Borrowing and return records survive user deactivation and equipment
   archival; nothing historical is deleted to satisfy a schema change.
10. **Verifiable quality.** Business rules are covered by automated tests — including duplicate
    and concurrent borrowing, rollback, and permission boundaries — and completion is reported
    from actual test runs, not from a successful build.

## 5. Proposed Solution

An integrated system of three parts backed by one authoritative database.

### 5.1 Android application (borrowers and staff)

Native Android in Java with XML layouts and Material Design 3. Borrowers — students, department
staff, and external university staff — browse and request equipment and track their own
borrowing. Staff use the camera to scan QR labels, process pickups and returns, enter quantities for bulk
lots, record condition, and approve or reject requests. A Room database caches inventory,
categories, and local state, so scanning and lookup stay responsive and pending work is visibly
marked as pending. The app never finalizes a shared transaction on its own authority: a scan
identifies an item, and the server validates and confirms.

### 5.2 Backend API (Django + Django REST Framework)

The single source of truth. Owns the domain model — equipment (serialized units and bulk lots),
categories, borrowers, borrowing transactions, transaction lines carrying units or quantities,
returns, conditions, stock adjustments, audit events — and enforces the business rules inside
database transactions with the appropriate constraints, row locking, and concurrency controls.
Authentication and role-based authorization are enforced on every protected endpoint; roles
supplied by a client are never trusted. Validation, error responses, and pagination follow
consistent conventions.

### 5.3 Administration interface (Django templates + Bootstrap)

A server-rendered web interface for inventory management, category and identifier maintenance,
user and permission administration, activity monitoring, report generation, and audit log review.
JavaScript is used only where the task genuinely requires it.

### 5.4 Item kinds: serialized and bulk

Registered equipment comes in two kinds, because a laptop and a chair cannot be tracked the same
way.

- **`SERIALIZED`** — one identifiable physical unit per record: laptops, cameras, projectors,
  tools. The record *is* the object, carries its own QR label, holds one state, and can be on at
  most one active borrowing transaction at a time.
- **`BULK`** — one record describes a stock lot of interchangeable units: chairs, tables, cables,
  extension cords. The lot carries a QR label identifying the lot (not each chair), retains a
  registered total quantity and an available quantity, and is borrowed by quantity.

Consequences treated as first-class rules, not details:

- **Lot splitting is a real operation.** One physical stack may become two lots, and lots may
  merge. The original lot is closed rather than edited, and its successors record the parent they
  came from, so quantity is never a number rewritten in place and transaction lines always point at
  a lot that still exists. Splitting and merging are audited administrative actions.
- **Availability is arithmetic for bulk, categorical for serialized.** A serialized unit is
  available or not. A lot is available to the extent `available_quantity` permits, and available
  quantity must never be negative — enforced by database constraint, not by convention.
- **Partial returns are normal for bulk.** Ten chairs out, eight back in good condition and two
  damaged, is one return with two condition groups — not two returns, and not ten per-unit records.
  Condition is asserted per returned group, never defaulted silently.
- **Damaged equipment does not return to stock.** Units returned damaged leave available quantity
  and enter `UNDER_MAINTENANCE` for inspection. Nothing re-enters availability without a recorded
  decision about what happens to it.
- **Counts must reconcile.** A lot's total can decline through loss or damage. Every adjustment
  is an explicit, attributed, reasoned action — never a silent edit of a number.

### 5.5 Identification scheme

Serialized units and bulk lots each carry an opaque, stable QR payload of the documented form
`BORROW:ITEM:<unique-identifier>`, backed by a database-level uniqueness constraint. Identifiers
never derive from mutable names, categories, or descriptions, never encode credentials or personal
data, and are never silently reassigned. The scanner distinguishes valid registered codes, unknown
codes, malformed payloads, archived items, already-borrowed items, exhausted lots, and unavailable
items, and surfaces each case distinctly rather than failing silently. This deliberately extends
the one-label-per-physical-item rule to lots — scanning a chair stack identifies the lot and its
remaining quantity, not an individual chair.

**Human-readable asset code.** Every label also prints a short asset code beneath the QR — the
form `ITEM-0001` — resolving to the same record. This is the fallback for a damaged, smudged, or
unreadable label: staff type the code and get the same result as a scan. The asset code carries
its own database-level uniqueness constraint, is issued once at registration, and is replaced only
through the same audited action that replaces a QR identifier. For bulk lots the code identifies
the lot, consistent with the QR.

**Ambiguity is not resolved silently.** A scan or typed code that matches nothing, matches an
archived item, or matches an item already on loan produces an explicit refusal, never a guess at
the nearest match.

### 5.6 Equipment state model

The seven-state model is approved: `AVAILABLE`, `BORROWED`, `RESERVED`, `UNDER_MAINTENANCE`,
`DAMAGED`, `LOST`, `ARCHIVED`. Transitions are governed by the transaction rules and enumerated
explicitly in the state-machine document — no transition exists because a client asked for it.

Two properties are fixed here because they change user behavior:

- **`RESERVED` expires.** Approval holds equipment for 48 hours. Uncollected reservations lapse
  automatically and the equipment returns to availability, so an approved request cannot quietly
  remove stock from circulation. Staff may cancel earlier.
- **`RESERVED` never applies to a lot as a whole by accident.** A lot is partly borrowed when
  some units are out and partly reserved when some are held; availability is the arithmetic
  remainder, not the lot's state alone.

States change only through validated operations recorded in the audit log, never by direct edit.

### 5.7 Rules the system enforces

These are settled operating rules, not suggestions, and each is enforced server-side.

**Borrowing rights**

- **Quota: three concurrent loans.** A borrower may hold at most three active borrowing
  transactions. A bulk line counts as one loan regardless of quantity; the number of units taken
  does not consume the quota.
- **Due date: set by staff at pickup, maximum 14 days.** Staff choose the due date for each loan
  within two weeks. The date is recorded on the transaction, so overdue is a comparison against a
  stated commitment rather than a default.
- **Staff are borrowers too, and cannot self-approve.** A staff member's own request must be
  approved by a different authorized staff member. The approver's identity is part of the record.

**Requests and reservations**

- **Approved means held, briefly.** Approval reserves the equipment for 48 hours. Uncollected
  reservations lapse automatically and the equipment returns to availability.
- **External borrowers are enrolled by staff.** University staff from other departments are
  created as accounts by department staff, then request directly. Every loan still requires staff
  approval, so enrollment is convenience, not authority.
- **Borrower type is descriptive, not a rule switch.** Student, department staff, and external
  borrowers are recorded distinctly for reporting and identification, but quota and duration rules
  are uniform across all three. No eligibility rule branches on type today.

**Pickup**

- **Identity is confirmed before release.** Staff compare the borrower's physical ID against the
  named account and confirm the check. The confirmation is recorded against the transaction, so a
  completed pickup names the person who released the equipment. An unconfirmed handover is not a
  pickup.
- **Overdue blocks new borrowing — for everyone, including staff.** An overdue loan prevents new
  requests until it is resolved. An administrator may override with a recorded reason; the
  override is audited like any other privileged action.

**Loss and damage**

- **Damaged returns are withheld.** Equipment returned damaged leaves available stock and enters
  `UNDER_MAINTENANCE`. Nothing re-enters availability without a decision.
- **Only administrators declare loss.** Loss may be declared at any time; the declaration records
  whether it is early or past due and requires a reason (DL-01). The item moves to `LOST`,
  leaves available stock, and the transaction closes with the declaration recorded. Staff cannot
  write off equipment in the heat of a busy desk.

### 5.8 Data migration and cutover

The system does not launch empty. The department's current equipment list is imported once, so
inventory exists on day one, and currently open loans are re-entered by hand during cutover so
availability is accurate at go-live.

What is deliberately not imported: historical paper transactions. Reconstructing past lending from
a logbook would produce records of unknown completeness, and a partial history is worse than an
honest cutover date. The system's borrowing history therefore begins at go-live, and that boundary
is stated wherever history is reported.

### 5.9 Data and deployment

Production runs on **PostgreSQL**. SQLite is used for local development and automated tests only.
The concurrency rules in §4 — atomic borrowing, no oversell, row-level locking — are validated
against PostgreSQL, because that is where they must hold. Schema changes are applied through
migrations, with existing data preserved.

## 6. Project Boundaries

### 6.1 In scope

- Equipment, category, and inventory management with stable QR identifiers.
- QR label generation and printing for registered items, plus manual asset-code lookup.
- Borrowers: request submission, own status and due dates, own history — covering students,
  department staff, and external borrowers from other university departments.
- Staff: scanning, pickup processing, return processing, condition recording, approval and
  rejection within assigned permissions, including the case where the operator borrows equipment
  themselves.
- Administrators: user, role, and permission management; inventory and identifier maintenance;
  activity monitoring; audit log review.
- Reports in the first release: utilization per item, borrower activity, and overdue/lost/damaged
  equipment.
- One-time import of the existing equipment list, with open loans re-entered at cutover (§5.8).
- Equipment of both kinds: serialized units and bulk lots, with lot creation, splitting, merging,
  quantity-aware borrowing and partial quantity returns.
- Server-enforced transaction integrity: atomic borrowing and returns, duplicate and concurrent
  request prevention, quantity-oversell prevention, rollback on failure.
- Enforced operating rules: three-loan quota, staff-set due dates capped at 14 days, 48-hour
  reservation expiry, overdue blocking with audited administrative override, 14-day loss threshold.
- Audit logging of consequential actions.
- Cached mobile viewing and connectivity-tolerant scanning, with server authorization for
  shared-state changes.
- Automated backend and Android tests for the rules above, plus the end-to-end borrow/return flow.

### 6.2 Out of scope

- **Multi-organization tenancy.** This system serves one college department. It is not a
  general-purpose platform for arbitrary organizations, and no tenant model, per-tenant
  configuration, or self-service onboarding is part of this work.
- **Cross-institution lending.** Lending to persons outside the university, inter-library or
  consortium loans, inter-departmental custody transfers, and equipment transfers between
  organizations. (External *borrowers* who are university staff from other departments **are** in
  scope; lending to other institutions is not.)
- **Payments, fines, invoicing, and cost recovery.** Condition and damage are recorded; monetary
  consequences are outside this system.
- **Procurement, purchasing, budgeting, and asset depreciation accounting.**
- **Consumables and expendable supplies.** The system tracks returnable equipment. Paper,
  batteries, and tape are not modeled. Note that bulk is *not* synonymous with consumable: a lot
  of chairs is returnable and in scope, while a box of batteries is not.
- **Per-unit tracking of bulk items.** Chairs in a lot are interchangeable by design; the system
  will not identify which specific chair a borrower received. Anything needing that must be
  registered as a serialized item instead.
- **Physical stock-taking and cycle-count campaigns**, and reconciliation investigation workflows.
  The system records quantity adjustments with attribution; it does not run inventory audits or
  schedule counts.
- **Real-time hardware telemetry**, RFID, Bluetooth tag tracking, and geolocation of items.
- **Digitization of historical paper records.** The borrowing history begins at cutover; past
  logbook entries are not reconstructed (§5.8).
- **Shared accounts.** One login per person; no shared staff or kiosk accounts, because audit
  attribution depends on knowing which individual acted.
- **Identity provider integration** (campus SSO/LDAP) unless separately approved; authentication
  is implemented within the system.
- **Native iOS, web-based borrower clients, or cross-platform frameworks.** The borrower and staff
  client is a native Android application.
- **Messaging infrastructure** — email, SMS, and push notifications to borrowers — unless
  separately approved.
- **Analytics/BI platforms and data warehousing.**
- **Kotlin, React/Vue/Angular, or other frameworks** excluded by the approved stack.
- **Public or anonymous access** to inventory or borrowing records.
- **Guaranteed offline transaction authorization.** Multiple devices cannot independently confirm
  the same shared state while disconnected; that limitation is accepted and communicated in the
  UI rather than engineered around.

### 6.3 Constraints

- Approved stack only: Java + native Android; Python + Django + Django REST Framework; Django
  templates + Bootstrap; PostgreSQL for production, SQLite for development and tests.
- Correctness, reliability, and security take precedence over speed of delivery or additional
  features.
- Every feature must trace to a stated requirement; no unrequested features.
- Data integrity and historical records are preserved across migrations and archival.
- Completion is demonstrated by executed tests and updated documentation, not by compiling code.
- One account per person. No shared logins, no shared "desk" account.
- Report content is fixed to the three reports named in §6.1; additional reporting requires
  approval rather than accumulating silently.

### 6.4 Assumptions

These are taken as true. Each is recorded because if one fails, scope or design must change.

1. **Scale is small.** Under 100 registered items and under 500 borrowers, with only a handful of
   loans open at once. This is what justifies simple pagination, a modest Room cache, and
   report queries that need no aggregation infrastructure. Exceeding it materially triggers a
   review rather than silent degradation.
2. **Label printing is available.** A printer capable of durable QR labels exists, and someone owns
   the task of printing and attaching them.
3. **Android devices are available.** Staff and borrowers have Android phones able to run the app
   and scan.
4. **Network reaches the storage area.** Scanning and confirmation work online at the desk, so
   offline handling is a resilience measure, not the normal path.
5. **No external asset registry.** There is no university system this must synchronize with; this
   system is the record of truth for department equipment.
6. **Bulk and serialized equipment both exist** and the distinction is real: some items are
   identifiable units, others are interchangeable stock.

### 6.5 Phasing

Delivery is in two phases, so a usable system exists before the hardest modeling is done.

**Phase 1 — Core custody loop.** Serialized equipment, registration and QR labels, borrower
requests, staff approval and rejection, pickup with identity confirmation, returns with condition,
the `AVAILABLE`/`BORROWED`/`RESERVED` states, permissions, audit logging, and the three reports.

**Phase 2 — Quantity holdings.** Bulk lots, lot creation, splitting and merging, quantity-aware
borrowing, partial returns with condition groups, stock adjustments, and the lot-related states.

Phase 1 must be operable on its own; Phase 2 extends it without invalidating Phase 1 records. The
bulk model is specified now (§5.4, §5.6) even though it ships second — the data model must not
make Phase 2 a rewrite.

## 7. Success Criteria

The project succeeds when, in normal department operation:

1. Staff can answer "is this unit available?" and "how many chairs are left?" from the system and
   trust both answers.
2. A pickup and a return can be completed with a scan and a confirmation, faster than the current
   logbook process — including a ten-chair request, which must not require ten scans.
3. No item can be simultaneously promised or lent to two borrowers, and no lot can have more units
   on loan than it holds.
4. Every active loan names its borrower, its approving staff member, the confirming staff member
   who released it, its due date, and — for bulk lines — the quantity.
5. Damaged or incomplete returns are recorded and do not silently re-enter available stock, whether
   the discrepancy is one laptop or three of ten chairs.
6. Any consequential action can be attributed to an actor at a point in time, including lot splits
   and quantity adjustments.
7. Borrowers cannot perform staff or administrative operations, and no client-side-only restriction
   is relied upon.
8. Borrowing history remains queryable after a borrower graduates, leaves the department, or an
   item is archived.
9. An overdue loan is visible without anyone consulting a logbook, and the overdue borrower is
   blocked from new requests until it is resolved — unless an administrator overrode it, and that
   override is visible in the record.
10. An approved request that is never collected releases its equipment within 48 hours without
    staff intervention.
11. Inventory accuracy can be checked on demand: a spot-check of the shelf matches the system's
    stated availability.

**Baseline measurement.** Success criteria 2 and 9 are relative claims, and no baseline exists
(§2). During the first month of operation, the department records the numbers the current process
never had — overdue count, loss count, time per handover, and inventory-accuracy spot-check results
— so these criteria become measurable rather than asserted. Targets are set from that baseline, not
invented here.

## 8. Decisions and Remaining Questions

### 8.1 Decisions

Settled by the project owner. Each is recorded because a later reader will otherwise assume it was
either obvious or arbitrary.

| Decision | Resolution |
|---|---|
| State model | The seven states are approved; `RESERVED` expires after 48 hours. |
| Production database | PostgreSQL; SQLite for development and tests. |
| Default loan duration | Staff set the due date at pickup, capped at 14 days. |
| Borrowing quota | Three concurrent loans per borrower; bulk quantity does not consume quota. |
| Staff self-approval | Not permitted; a different authorized staff member must approve. |
| External borrower enrollment | Staff create the account; the borrower then requests directly. |
| Borrower identity model | Type is stored and descriptive; no eligibility rule branches on it. |
| Lot split and merge | Original lot closes; successors record lineage. Quantity is never edited in place. |
| Bulk return condition | Recorded once per returned condition group, never silently defaulted. |
| Damaged returns | Withheld from availability and moved to `UNDER_MAINTENANCE`. |
| Lost declaration | Administrator only, no earlier than 14 days past due. |
| Overdue blocking | Applies to all borrowers; administrator may override with a recorded reason. |
| Requirements source | No authoritative requirements document exists. `REQUIREMENTS.md` will be drafted from this brief and corrected by the owner. |

### 8.2 Still open

These remain undecided. None blocks the drafting of requirements; each must be settled before the
feature that depends on it is implemented.

1. **Condition taxonomy.** Which condition values exist (good, damaged, missing components,
   unusable?) and which roles may assign each. The brief requires condition to be recorded but has
   never defined the vocabulary, and both serialized returns and bulk condition groups depend on it.
2. **Accepted identification at pickup.** Which documents staff accept as ID — student ID,
   university ID, something else — and specifically what counts for an external borrower whose
   department the staff may not know.
3. **Early loss declaration — resolved 2026-12-18 (DL-01).** An administrator may declare loss at
   any time; the declaration records `EARLY` or `PAST_DUE_14_DAYS` and a mandatory reason. See
   `docs/DECISION_LOG.md`.
4. **Category semantics.** Categories are currently a grouping label. Whether they carry any
   behavior — reporting rollups, label templates, permitted borrower types — is unsettled. With
   durations staff-set, categories may legitimately stay purely descriptive.
5. **Account security mechanics.** Password policy, reset path, and account deactivation
   procedure for local accounts. Required before the first user is enrolled, since identity
   provider integration is out of scope.

## 9. Glossary

Terms used throughout this document and the documents derived from it.

| Term | Meaning |
|---|---|
| **Actor** | Any person performing an action: borrower, staff member, or administrator. Every audited action names one. |
| **Asset code** | Short human-readable identifier printed under the QR (e.g. `ITEM-0001`), resolving to the same record. The fallback when a label is unreadable. |
| **Availability** | What the system asserts may be borrowed right now. Categorical for a serialized unit, arithmetic for a bulk lot. |
| **Borrower** | Anyone permitted to hold equipment: student, department staff, or external university staff. |
| **Bulk lot** | One record describing interchangeable units of the same item (chairs, tables, cables), tracked by quantity rather than individual identity. |
| **Custody** | The state of a specific item being held by a specific borrower under a specific transaction. The system's central record. |
| **Cutover** | The point at which the system becomes authoritative. Borrowing history begins here; earlier paper records are not reconstructed. |
| **Loan (borrowing transaction)** | The record of equipment leaving the department: borrower, approving staff member, releasing staff member, due date, and lines. |
| **Lot split / merge** | An administrative operation dividing one physical lot into two, or combining lots. Audited; never silent. |
| **Pickup** | Handover of approved equipment, completed only once staff confirm the borrower's identity. |
| **Return** | Equipment coming back: date, condition, and discrepancies, at unit level or as quantities per condition group. |
| **Serialized unit** | One identifiable physical object (laptop, camera, tool) with its own record, QR label, and state. |
| **Stock adjustment** | An attributed, reasoned change to a lot's quantity — loss, damage, correction. Never an unlogged edit. |
| **Transaction line** | The part of a loan describing what was taken: one serialized unit, or a quantity from one bulk lot. |
