# Critic Review Report

**Target:** `docs/USER_FLOWS.md` (lines 1–635)
**Context:** `docs/PRD.md`, `PROJECT_BRIEF.md`

## Reviewer Status

| Reviewer | Status |
| --- | --- |
| `egm-design` | completed |
| `egm-structural` | completed |
| `egm-style` | completed |

## Prioritized Findings

### Missing alternatives evaluation — Major

**Reviewer lens:** `egm-design`, `egm-structural`
**Affected scope:** Whole document, especially lines 3–7 and 624–635.

The feature-spec standard requires an evaluation of viable alternatives with specific rejection reasons. This document describes chosen workflows and scope exclusions but does not explain what other approaches were considered or why they were rejected. Add an alternatives section or link to an approved decision record that contains that evaluation.

### Loss declaration timing conflicts with approved policy — Major

**Reviewer lens:** `egm-design`
**Affected scope:** Flow 10, lines 588 and 630.

The flow frames early loss declaration and the 14-day threshold as unresolved. `PROJECT_BRIEF.md` v1.0 §8.1 settles the policy: an administrator declares loss only when an item is at least 14 days overdue. Align the flow and open-decision list with that rule, or identify an explicit conflict in the governing requirements.

### Pickup adds an unsupported staff restriction — Major

**Reviewer lens:** `egm-design`
**Affected scope:** Flow 6, line 364.

The flow requires another staff member to confirm pickup when a staff member borrows equipment. The PRD and project brief require identity verification and recording the releasing staff member, but do not establish this additional restriction. Remove it or get it approved and reflected in the governing requirements.

### Guide promises a repeated flow structure that is absent — Major

**Reviewer lens:** `egm-structural`
**Affected scope:** Lines 15–21; Flows 2–10.

The guide says each flow lists server enforcement, but only Flow 1 has a dedicated `Server enforcement` section; later flows embed rules inline or omit them. Either revise the guide to describe the actual variable structure or add the promised section consistently.

### Flows 9–10 omit sections promised by the guide — Major

**Reviewer lens:** `egm-structural`
**Affected scope:** Flows 9–10, lines 486–595.

The guide says flows include Preconditions and Rules. Flows 9 and 10 omit Preconditions, and Flow 10 also omits Rules. Add the missing sections or revise the guide’s stated convention.

### Sign-in audit rule is subjective — Major

**Reviewer lens:** `egm-style`
**Affected scope:** Line 115.

“Logged where operationally useful” gives no criterion for deciding which sign-in events are recorded. Name the events to log or remove the qualifier.

### Conversational wording and repetition reduce precision — Nit

**Reviewer lens:** `egm-style`
**Affected scope:** Lines 5, 25–26, 127, 170, 192, 214, 460, 604, 616.

Phrases such as “a user can actually hit,” “without double-promising it,” “a typed fallback,” “not speculative data entry,” “reissue blindly,” and “out of band” are colloquial or ambiguous. Use direct operational wording. The pending/server-confirmation and audit conventions are also repeated; state each convention once and emphasize flow-specific differences.

### Registration postcondition repeats an unapproved alternative — Nit

**Reviewer lens:** `egm-style`
**Affected scope:** Lines 161 and 163.

The postcondition permits `UNDER_MAINTENANCE`, then the open decision says registration defaults to `AVAILABLE` pending approval. Remove the unapproved alternative from the postcondition or mark it explicitly as proposed.
