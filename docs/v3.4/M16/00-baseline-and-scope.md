# M16 — 00 — Baseline and Scope

> **Milestone:** M16 — SOC Investigation, Alert Governance and independent Manager Review
> **Branch:** `feature/v3.4-m16-alert-governance` (from `dev` @ `3bc8e86`)
> **Base commit:** `3bc8e8638fc112af79e75e066f08dc9485de3203`
> **Repository:** `https://github.com/Albert-Tuan/sentinel-auth`
> **Gate:** M14 and M15 are CLOSED. M16 is AUTHORIZED.

---

## 1. Scope

M16 moves an alert from a mutable record with a direct "resolve" button to a
GOVERNED investigation:

* a 7-state lifecycle;
* investigation ownership by the assigned SOC analyst;
* immutable investigation records, one per round;
* a Manager decision that is the ONLY way to close an alert;
* protective actions that stay immediate but become auditable and idempotent.

**In scope:** Detection schema, migration, service layer, API, frontend SOC and
Manager workflows, Manager analytics compatibility, acceptance tests, docs.

**Out of scope:** the Core enforcement engine itself (unchanged), MFA, the ML
service, and any change to D11's last-active-admin rule (it is preserved).

## 2. Baseline survey

| Area | Baseline behaviour | M16 change |
|---|---|---|
| `alerts.status` | 4 states: open, acknowledged, resolved, false_positive | 7 states |
| Closure | `POST /alerts/{id}/resolve` | disabled (410); submit + approve |
| Investigation record | none | `alert_investigations` (immutable) |
| Manager record | none | `alert_reviews` (one per investigation) |
| Protective actions | `alert:{id}:{action}` idempotency | explicit `operation_id` |
| Action outcome | success / 502 / 409 | typed `applied`/`refused`/`failed`/`unknown` |
| Manager analytics | 4-status canonical list | 7-status canonical list |

## 3. Bounded contexts

The Detection schema is the only schema M16 changes. `users` remains owned by
Core; the Detection tables reference it by UUID without a cross-database foreign
key. Detection still never mutates Core state directly: a protective action is
still a request to Core's internal actions endpoint.

## 4. Table counts

| Database | Before | After |
|---|---|---|
| `sentinel_detection` | 10 | **12** (`+alert_investigations`, `+alert_reviews`) |
| legacy single-database layout | 26 | **28** |

## 5. Baseline verification

The baseline is the `dev` commit above; nothing was inherited from an
unmerged branch. The M14 and M15 suites pass on it before any M16 change.
