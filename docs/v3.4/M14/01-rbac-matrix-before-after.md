# M14 — RBAC Matrix, Before and After

> **Milestone:** M14 — Baseline Audit, RBAC Hardening & Separation of Duties
> **Date:** 2026-12-07
> **Decisions applied:** D01, D02, D04, D05, D09

---

## 1. How to read this document

* **Before** = the v3.3 Final baseline on branch `fix/admin-account-lock`
  at commit `1463544`.
* **After** = the M14 working tree.
* `✔` = allowed · `✘` = refused with HTTP 403 (backend) or hidden (frontend).

The backend column is the security boundary. The frontend column is a
usability control only.

---

## 2. The role model after M14

```
                 every account
                       │
                    USER  (base role — never removed, always present)
                       │
        ┌──────────────┼──────────────┐
        │              │              │
  SECURITY_ADMIN  SOC_ANALYST  SECURITY_MANAGER
        │              │              │
   IAM + policy   operational    governance read
   lifecycle     mutations      (D01)
```

The three privileged roles are **mutually exclusive** (D03). The base role
`USER` is not privileged and is unaffected by that rule.

---

## 3. Backend matrix — before and after

### 3.1 Alert operations (`app/alerts.py`)

| Endpoint | Method | Before | After | Change |
|---|---|---|---|---|
| `/api/v1/alerts` | GET | SOC, MANAGER | SOC, MANAGER | — |
| `/api/v1/alerts/{id}` | GET | SOC, MANAGER | SOC, MANAGER | — |
| `/api/v1/alerts/{id}/evidence` | GET | SOC, MANAGER | SOC, MANAGER | — |
| `/api/v1/alerts/{id}/timeline` | GET | SOC, MANAGER | SOC, MANAGER | — |
| `/api/v1/alerts/{id}/acknowledge` | POST | SOC, **MANAGER** | **SOC only** | D01 |
| `/api/v1/alerts/{id}/resolve` | POST | SOC, **MANAGER** | **SOC only** | D01, D04 |
| `/api/v1/alerts/{id}/assign` | POST | SOC, **MANAGER** | **SOC only** | D01 |
| `/api/v1/alerts/{id}/actions` | POST | SOC, **MANAGER** | **SOC only** | D01, D05 |
| `/api/v1/alerts/{id}/timeline` | POST | SOC, **MANAGER** | **SOC only**, notes only | D01, Step E |

Source: `app/alerts.py:368-937` (reads `:368-436`, writes `:535-724`, timeline `:847-937`).

> **D04 note.** The Manager's *final closure confirmation* is **M16**. M14 does
> **not** implement it. In M14 the Manager simply cannot resolve an alert
> through the legacy operational endpoint — the closure path is closed to the
> Manager until M16 replaces it. No placeholder endpoint was created.

### 3.2 Policy operations (`app/detection.py`)

| Endpoint | Method | Before | After | Change |
|---|---|---|---|---|
| `/api/v1/policies` | GET | ADMIN, MANAGER | ADMIN, MANAGER, **SOC** | D09 |
| `/api/v1/policies/{id}` | GET | ADMIN, MANAGER | ADMIN, MANAGER, **SOC** | D09 |
| `/api/v1/policies` | POST | ADMIN | ADMIN | — |
| `/api/v1/policies/{id}` | PUT | ADMIN | ADMIN | — |
| `/api/v1/policies/{id}/activate` | POST | ADMIN | ADMIN | — |

Source: `app/detection.py:1347-1580` (reads `:1347-1400`, writes `:1403-1580`).

> **D02 note.** "Admin creates → Manager approves → Admin activates" is the
> **M15** policy-approval workflow. M14 keeps the direct Admin activation path
> in place on the development branch, exactly as the task instructed, and adds
> no approval endpoint.

### 3.3 IAM administration (`app/iam.py`)

| Endpoint | Method | Before | After | Change |
|---|---|---|---|---|
| `/api/v1/admin/users` | GET | ADMIN | ADMIN | — |
| `/api/v1/admin/users/{id}/roles` | POST | ADMIN | ADMIN + **SoD rules** | D03 |
| `/api/v1/admin/users/{id}/roles/{role}` | DELETE | ADMIN | ADMIN + **base-role refusal** | D03.1 |
| `/api/v1/admin/users/{id}/lock` | POST | ADMIN | ADMIN | — |
| `/api/v1/admin/users/{id}/lock` | DELETE | ADMIN | ADMIN | — |
| `/api/v1/admin/users/{id}/mfa` | PUT | ADMIN | ADMIN | — |
| `/api/v1/admin/audit-logs` | GET | ADMIN | ADMIN, **MANAGER** | D09 |

Source: `app/iam.py:192-444`.

### 3.4 Other read surfaces

| Endpoint | Method | Before | After | Change |
|---|---|---|---|---|
| `/api/v1/login-attempts` | GET | SOC, MANAGER | SOC, MANAGER | — (D01 keeps the Manager read) |
| `/api/v1/manager/dashboard` | GET | MANAGER | MANAGER | — |
| `/api/v1/manager/trends` | GET | MANAGER | MANAGER | — |
| `/api/v1/manager/alerts` | GET | MANAGER | MANAGER | — |
| `/api/v1/manager/soc-kpi` | GET | MANAGER | MANAGER | — |
| `/api/v1/manager/ml-stats` | GET | MANAGER | MANAGER | — |
| `/api/v1/internal/*` | * | `X-Internal-Secret` | `X-Internal-Secret` | — (trust boundary intact) |

Source: `app/login_history.py:113-115`, `app/manager.py:1787-2039`,
`app/internal_actions.py:80`.

### 3.5 Role assignment — the three new responses

| Situation | Before | After |
|---|---|---|
| Grant a **second** privileged role to a privileged account | 200 (both roles stored) | **409 Conflict** — names the conflicting roles |
| Grant a privileged role to the **administrator's own** account | 200 | **403 Forbidden** — self-approval refused |
| Grant a role the account **already holds** | 200 + a duplicate-free no-op | 200, **no write, no session revocation, no audit entry** |

Source: `app/iam.py:218-308`, `app/authz.py:206-253`.

---

## 4. Per-role summary after M14

### 4.1 `USER` — the base role

| Capability | Result |
|---|---|
| Self-service account (profile, sessions, devices, MFA enrolment) | ✔ retained |
| Any privileged operational or governance API | ✘ 403 |
| Alert queue, evidence, timeline | ✘ 403 |
| Policy list and detail | ✘ 403 |
| Manager analytics | ✘ 403 |
| Administrative audit logs | ✘ 403 |
| IAM administration | ✘ 403 |

### 4.2 `SOC_ANALYST` — the operational role

| Capability | Result |
|---|---|
| Alert queue, detail, evidence, timeline (read) | ✔ retained |
| Acknowledge, assign, resolve, protective action | ✔ retained |
| Add an ordinary timeline note | ✔ retained |
| **Policy list and detail (read)** | ✔ **new** (D09) |
| Create / edit / activate a policy | ✘ 403 |
| Manager analytics | ✘ 403 |
| Administrative audit logs | ✘ 403 |
| IAM administration | ✘ 403 |

### 4.3 `SECURITY_MANAGER` — the governance role (D01)

| Capability | Result |
|---|---|
| Alert queue, detail, evidence, timeline (read) | ✔ retained |
| Login history (read) | ✔ retained |
| Policy list and detail (read) | ✔ retained |
| Manager Analytics | ✔ retained |
| **Administrative audit logs (read)** | ✔ **new** (D09) |
| Acknowledge an alert | ✘ 403 (was 200) |
| Assign an alert | ✘ 403 (was 200) |
| Resolve an alert (legacy endpoint) | ✘ 403 (was 200) |
| Add a SOC timeline note | ✘ 403 (was 200) |
| Request a protective action | ✘ 403 (was 200) |
| Create / edit / activate a policy | ✘ 403 |
| Manage users, roles, account locks, others' MFA | ✘ 403 |
| Self-service account | ✔ retained |

> **D04 / M16.** The Manager's *final closure confirmation* is not implemented
> in M14. In M14 the Manager has **no** closure path at all: the legacy
> operational endpoint is closed to the Manager and the governance endpoint
> does not exist yet. This is a deliberate, temporary state.

### 4.4 `SECURITY_ADMIN` — the IAM role

| Capability | Result |
|---|---|
| User directory, role grant/revoke, locks, MFA administration | ✔ retained |
| Audit logs (read) | ✔ retained |
| Policy create / edit / activate | ✔ retained **temporarily** on the M14 branch (D02/M15 replaces it) |
| Acknowledge / assign / resolve an alert | ✘ 403 — **the Admin gained no SOC right** |
| Manager Analytics | ✘ 403 — **the Admin gained no Manager right** |
| Grant a second privileged role to a privileged account | ✘ 409 (D03) |
| Grant a privileged role to themselves | ✘ 403 (D03.3) |

---

## 5. Frontend matrix — before and after

### 5.1 Route sections (`frontend/src/app/router/policy.ts`)

| Section | Before | After | Change |
|---|---|---|---|
| `alerts` | SOC, MANAGER | SOC, MANAGER | — |
| `policies` | ADMIN, MANAGER | ADMIN, MANAGER, **SOC** | D09 |
| `admin` (one section: users **and** audit logs) | ADMIN | — | split |
| `admin-users` | *(did not exist)* | ADMIN | new section |
| `audit-logs` | *(did not exist)* | ADMIN, **MANAGER** | new section — D09 |
| `manager` | MANAGER | MANAGER | — |
| `self-service` | every authenticated user | every authenticated user | — |

The split is the point: **RBAC-14** requires that giving the Manager the audit
trail does not expose the user-management routes. One `/admin` section gated by
`SECURITY_ADMIN` could not deliver that.

### 5.2 Mutation controls

| Control | Before | After | Change |
|---|---|---|---|
| Acknowledge / assign / resolve / note / protective action | SOC, MANAGER | **SOC only** | D01 |
| Policy create / edit / activate | ADMIN | **ADMIN only** (SOC and MANAGER see read-only) | D01, D09 |
| Role assignment (IAM screen) | always enabled | disabled + explained on a SoD conflict or a self-grant | D03 |

### 5.3 Centralized capability helpers (new)

| Helper | Source of truth | Mirrors |
|---|---|---|
| `canMutateAlerts(roles)` | `ALERT_MUTATION_ROLES = [SOC_ANALYST]` | `app/alerts.py` |
| `canWritePolicies(roles)` | `POLICY_MUTATION_ROLES = [SECURITY_ADMIN]` | `app/detection.py` |
| `existingPrivilegedRole(roles)` | `PRIVILEGED_ROLES` | `app/authz.py::PRIVILEGED_ROLES` |
| `roleGrantConflict({targetRoles, requestedRole, isSelf})` | the same table | `app/iam.py::assign_role` |

These live in the **one** existing policy module — no component re-implements
the rule, so there is a single frontend copy to keep in step with the backend.

---

## 6. Change summary at a glance

| Metric | Before | After |
|---|---|---|
| Endpoints where the Manager can still mutate | 5 | **0** |
| Roles that can read the policy list | 2 | **3** |
| Roles that can read the administrative audit logs | 1 | **2** |
| Client-creatable timeline event types | 9 | **1** (`note_added`) |
| Database-level protection for the SoD rule | none | partial unique index |
| Distinct privileged roles an account may hold | unbounded | **1** |
