# M14 — API and Frontend Impact

> **Milestone:** M14 — Baseline Audit, RBAC Hardening & Separation of Duties
> **Date:** 2026-12-07

---

## 1. Backend API changes

### 1.1 What changed in the *authorization*, and what did not

M14 changed **which roles are accepted** by existing routes. It did **not**
add, remove, rename or reshape a single endpoint, and it did not change a
single request or response body.

| Kind | Count in M14 |
|---|---|
| New endpoints | **0** |
| Removed endpoints | **0** |
| Renamed endpoints | **0** |
| Changed request/response schemas | **0** |
| Endpoints with a changed role guard | **9** |
| Endpoints with a changed response status for a specific role | **5** (the new 409 / 403 on role assignment) |

### 1.2 The changed route guards

| Route | Before | After |
|---|---|---|
| `POST /api/v1/alerts/{id}/acknowledge` | `SOC_ANALYST`, `SECURITY_MANAGER` | `SOC_ANALYST` |
| `POST /api/v1/alerts/{id}/resolve` | `SOC_ANALYST`, `SECURITY_MANAGER` | `SOC_ANALYST` |
| `POST /api/v1/alerts/{id}/assign` | `SOC_ANALYST`, `SECURITY_MANAGER` | `SOC_ANALYST` |
| `POST /api/v1/alerts/{id}/actions` | `SOC_ANALYST`, `SECURITY_MANAGER` | `SOC_ANALYST` |
| `POST /api/v1/alerts/{id}/timeline` | `SOC_ANALYST`, `SECURITY_MANAGER` | `SOC_ANALYST` |
| `GET /api/v1/policies` | `SECURITY_ADMIN`, `SECURITY_MANAGER` | + `SOC_ANALYST` |
| `GET /api/v1/policies/{id}` | `SECURITY_ADMIN`, `SECURITY_MANAGER` | + `SOC_ANALYST` |
| `GET /api/v1/admin/audit-logs` | `SECURITY_ADMIN` | + `SECURITY_MANAGER` |
| `POST /api/v1/admin/users/{id}/roles` | `SECURITY_ADMIN` | + the SoD rules (409 / 403) |

### 1.3 New status codes

| Endpoint | Situation | Status | Body |
|---|---|---|---|
| `POST /api/v1/admin/users/{id}/roles` | the account already holds a privileged role | **409** | `{"detail": "Separation of Duties: an account may hold at most one privileged role (SECURITY_ADMIN, SOC_ANALYST, SECURITY_MANAGER). Revoke the existing privileged role before granting another one. The account already holds: SOC_ANALYST. Requested: SECURITY_ADMIN."}` |
| `POST /api/v1/admin/users/{id}/roles` | the target is the calling administrator | **403** | `{"detail": "An administrator cannot grant a privileged role to their own account. Separation of Duties requires another administrator to make the grant."}` |
| `POST /api/v1/alerts/{id}/timeline` | a server-owned event type | **400** | `{"detail": "event_type 'escalated' is a server-owned lifecycle event and cannot be created by a client. Permitted client event types: ['note_added']."}` |
| `POST /api/v1/alerts/{id}/timeline` | an empty comment | **422** | `{"detail": "comment must not be empty — a timeline note has to carry content"}` |

### 1.4 The timeline contract, precisely

```
POST /api/v1/alerts/{alert_id}/timeline
```

| Rule | Detail |
|---|---|
| Who may call it | `SOC_ANALYST` only |
| Which `event_type` | `note_added` only — the single member of `CLIENT_TIMELINE_EVENT_TYPES` |
| Which `event_type` are refused | `created`, `assigned`, `unassigned`, `acknowledged`, `escalated`, `status_changed`, `resolved`, `false_positive` — the members of `SERVER_OWNED_TIMELINE_EVENT_TYPES` |
| The `comment` | must be non-empty after trimming; the trimmed value is stored |
| The actor | derived from the authenticated context (`ctx.user.id`), **never** from the request body |
| The timestamp | the database's `created_at`; the client cannot supply one |
| Historical rows | untouched — the endpoint only APPENDS |

Source: `app/alerts.py:79-124` (the vocabulary) and `app/alerts.py:867-937`
(the endpoint).

### 1.5 The role-assignment contract, precisely

```
POST /api/v1/admin/users/{user_id}/roles      {"role": "<ROLE_ID>"}
```

| Situation | Status | Side effects |
|---|---|---|
| the role is unknown | 422 | none |
| the account does not exist | 404 | none |
| the role is not configured in `roles` | 422 | none |
| the target is the calling admin and the role is privileged | **403** | none |
| the account already holds the role | 200 | **none** — no row, no session revocation, no audit entry |
| the account already holds a *different* privileged role | **409** | none |
| the grant succeeds | 200 | the row is written, the target's sessions are revoked, one `assign_role` audit entry is written |

### 1.6 The audit-log route, split from user management

`GET /api/v1/admin/audit-logs` is now readable by `SECURITY_ADMIN` **and**
`SECURITY_MANAGER`. Every other `/api/v1/admin/*` route remains
`SECURITY_ADMIN`-only:

```
GET    /api/v1/admin/users             → SECURITY_ADMIN
POST   /api/v1/admin/users/{id}/roles   → SECURITY_ADMIN
DELETE /api/v1/admin/users/{id}/roles/… → SECURITY_ADMIN
POST   /api/v1/admin/users/{id}/lock    → SECURITY_ADMIN
DELETE /api/v1/admin/users/{id}/lock    → SECURITY_ADMIN
PUT    /api/v1/admin/users/{id}/mfa     → SECURITY_ADMIN
GET    /api/v1/admin/audit-logs         → SECURITY_ADMIN, SECURITY_MANAGER   ← the only one
```

---

## 2. Frontend changes

### 2.1 The centralized route table (`frontend/src/app/router/policy.ts`)

The existing design — one `SECTIONS` table consulted by the guards and the
navigation — was **kept**. M14 changed the table's contents and **split one
section into two**.

#### Before

```ts
{
  id: 'admin',
  prefixes: ['/admin'],
  routes: [
    { path: PATHS.adminUsers, page: 'admin-users' },
    { path: PATHS.auditLogs,  page: 'audit-logs'  },
  ],
  roles: [UserRole.SECURITY_ADMIN],
  nav: [
    { label: 'Người dùng',       path: PATHS.adminUsers },
    { label: 'Nhật ký kiểm toán', path: PATHS.auditLogs  },
  ],
}
```

#### After

```ts
{
  id: 'admin-users',
  prefixes: [PATHS.adminUsers],
  routes: [{ path: PATHS.adminUsers, page: 'admin-users' }],
  roles: [UserRole.SECURITY_ADMIN],
  nav: [{ label: 'Người dùng', path: PATHS.adminUsers }],
  landingPriority: 30,
},
{
  id: 'audit-logs',
  prefixes: [PATHS.auditLogs],
  routes: [{ path: PATHS.auditLogs, page: 'audit-logs' }],
  roles: [UserRole.SECURITY_ADMIN, UserRole.SECURITY_MANAGER],
  nav: [{ label: 'Nhật ký kiểm toán', path: PATHS.auditLogs }],
  landingPriority: 28,
}
```

**Why the split is required.** The Manager needs to read the audit trail
(D09). With one `/admin` section, adding the Manager to the section would
have added the Manager to the user directory, the role-grant screen, the lock
screen and the MFA-administration screen — a full IAM surface that D01
forbids. Two sections, two guards, two navigation entries.

**Landing priority.** The policy section's `landingPriority` moved from `25`
to `19`. With the SOC now able to reach the policy section, the landing path
is decided by the highest priority among the **reachable** sections — at 25
the SOC analyst would have landed on the policy list instead of the alert
queue they actually work in. The admin still lands on the user directory (30)
and the Manager on the dashboard (40).

### 2.2 The new capability helpers

Added to `frontend/src/app/router/policy.ts` — the **same module** that
already held the route table, so there is no second permission source:

```ts
export const ALERT_MUTATION_ROLES: UserRole[] = [UserRole.SOC_ANALYST]
export const POLICY_MUTATION_ROLES: UserRole[] = [UserRole.SECURITY_ADMIN]

export function canMutateAlerts(roles: UserRole[]): boolean
export function canWritePolicies(roles: UserRole[]): boolean

export const PRIVILEGED_ROLES: UserRole[] = [
  UserRole.SECURITY_ADMIN,
  UserRole.SOC_ANALYST,
  UserRole.SECURITY_MANAGER,
]
export const BASE_ROLE: UserRole = UserRole.USER

export function existingPrivilegedRole(roles: UserRole[]): UserRole | undefined
export function roleGrantConflict(options: {
  targetRoles: UserRole[]
  requestedRole: UserRole
  isSelf: boolean
}): string | null
```

Each helper mirrors exactly one backend rule:

| Helper | Backend counterpart |
|---|---|
| `canMutateAlerts` | `app/alerts.py` — the five write routes are `SOC_ANALYST` only |
| `canWritePolicies` | `app/detection.py` — the three write routes are `SECURITY_ADMIN` only |
| `existingPrivilegedRole` | `app/authz.py::PRIVILEGED_ROLES` |
| `roleGrantConflict` | `app/iam.py::assign_role` — the 409 and the 403 |

### 2.3 Per-screen changes

| Screen | Change |
|---|---|
| `AlertActionPanel.tsx` | when `canMutateAlerts` is false the whole mutation panel is replaced by a read-only heading and an explicit notice. **No** acknowledge, assign, resolve, note or protective-action control is rendered. |
| `PolicyListPage.tsx` | the "Chỉnh sửa" control and the "Đã đóng băng" placeholder are rendered only when `canWritePolicies` is true. A read-only caller sees neither. |
| `PolicyDetailPage.tsx` | the edit and activate controls are gated on `canWritePolicies`; a read-only caller sees an explicit notice. |
| `PolicyEditor.tsx` | gained a `readOnlyNote?: string` prop, so the editor can distinguish a **frozen** policy (a lifecycle fact) from a **role-based** read-only mode (an authorization fact). The two states are not conflated. |
| `UserManagementPage.tsx` | the role-assignment dialog is validated with `roleGrantConflict` before the request is sent. The reason is shown as an `role="alert"` paragraph and the confirm button is disabled. |

### 2.4 The IAM conflict message

`roleGrantConflict` returns one of three strings:

| Situation | Message |
|---|---|
| self-grant of a privileged role | `Bạn không thể tự cấp vai trò đặc quyền cho chính mình — quyền này phải do quản trị viên khác cấp.` |
| the target already holds the requested role | `Tài khoản này đã có vai trò <ROLE>. Cấp lại sẽ không có tác dụng.` |
| the target holds a different privileged role | `Tài khoản này đã có vai trò đặc quyền <HELD>. Theo nguyên tắc phân tách trách nhiệm, một tài khoản chỉ được giữ một vai trò đặc quyền — hãy thu hồi <HELD> trước khi cấp <REQUESTED>.` |

`null` means the grant is legal.

### 2.5 401 / 403 / 409 handling

The frontend already routes 401 to the login screen and renders 403 as an
error. M14 added the **409** case to the IAM screen: the conflict detail
from the backend is surfaced, but the request is now prevented before it is
sent, so a 409 is the exceptional path rather than the normal one.

---

## 3. Compatibility summary for the API consumers

| Consumer | Impact |
|---|---|
| The SOC analyst web client | **gains** the policy screens; **loses** nothing |
| The Manager web client | **loses** the five alert mutation controls and the policy write controls; **gains** the audit-log screen |
| The Admin web client | unchanged on the screen level; the IAM screen gains a pre-flight validation |
| The internal `/api/v1/internal/*` callers | **unchanged** — the trust boundary is untouched |
| The Manager facade (`app/manager.py`) | **unchanged** |
| The ML service | **unchanged** |
| Any external script that called the alert mutations as a Manager | **will now receive 403** — this is the intended D01 behaviour and is called out in `06-implementation-handoff.md` as a preparation item |

---

## 4. Files changed

### 4.1 Backend

| File | Nature of the change |
|---|---|
| `app/authz.py` | the role vocabulary, the SoD helpers, the 409 constant and message |
| `app/iam.py` | the SoD enforcement, the self-grant refusal, the unique-violation conversion, the base-role guard, the Manager read access to the audit logs |
| `app/alerts.py` | the write routes restricted to the SOC, the timeline vocabulary, the note validation |
| `app/detection.py` | the SOC added to the two policy read routes |

`app/login_history.py`, `app/manager.py`, `app/internal_actions.py`,
`app/models.py` and `app/schemas.py` were inspected and **did not require a
change**.

### 4.2 Frontend

| File | Nature of the change |
|---|---|
| `frontend/src/app/router/policy.ts` | the section split, the SOC on the policies, the capability helpers, the SoD conflict helper |
| `frontend/src/features/alerts/components/AlertActionPanel.tsx` | the read-only Manager panel |
| `frontend/src/features/policies/pages/PolicyListPage.tsx` | the read-only policy cards |
| `frontend/src/features/policies/pages/PolicyDetailPage.tsx` | the read-only policy detail |
| `frontend/src/features/policies/components/PolicyEditor.tsx` | the `readOnlyNote` prop |
| `frontend/src/features/admin/pages/UserManagementPage.tsx` | the role-grant validation |
| `frontend/src/test/SignedInHarness.tsx` | **new** — the authenticated render harness the role tests need |
| `frontend/src/test/fixtures.ts` | the `makeAuthApi` helper |
| `frontend/src/test/renderApp.tsx` | the `signedIn` render option |

### 4.3 Infrastructure and tests

| File | Nature of the change |
|---|---|
| `infra/postgres/schema-core-v3.4.sql` | **new** — the fresh-install Core schema |
| `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` | **new** — the upgrade migration |
| `scripts/ci_bootstrap_postgres.sh` | loads the v3.4 Core schema |
| `infra/postgres/init/00-init-databases.sh` | same |
| `tests/test_m14_rbac.py` | **new** — 63 tests |
| `tests/test_m14_separation_of_duties_postgres.py` | **new** — 12 tests against real PostgreSQL |
| `tests/test_rbac.py` | two assertions updated to the D01/D09 behaviour |
| `tests/test_core_iam_extensions.py` | the grant target changed to a non-privileged account; a new D03 test added |
| `tests/test_detection_soc_completion.py` | the escalation-marker test now asserts the 400 |
| `tests/test_postgres_policy_crud.py` | the SOC policy-read test updated; a SOC write-refusal test added |
| `tests/test_postgres_security.py` | the SOC policy-activation test now proves read-allowed + write-refused |

---

## 5. What was deliberately NOT implemented

| Not implemented | Belongs to |
|---|---|
| A policy approval endpoint | M15 |
| An alert review / closure-confirmation endpoint | M16 |
| A Manager "approve" or "reject" control | M15 / M16 |
| A generic status-mutation endpoint | forbidden by the task |
| A placeholder approval endpoint that always succeeds | forbidden by the task |
| The escalation endpoint | approved design, implementation still pending (see `07-open-findings-and-decisions.md`) |

M14 changed **who may do what with the existing endpoints**. It did not add
any new governance workflow. The direct Admin activation path and the direct
SOC closure path still exist on this development branch and are documented in
`06-implementation-handoff.md` as **M15/M16 replacement items**.
