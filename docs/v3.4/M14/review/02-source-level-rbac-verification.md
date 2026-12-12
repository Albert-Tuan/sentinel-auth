# M14-R1 — 02 — Source-Level RBAC Verification

> **Milestone:** M14-R1 — Leader Review, Verification and Acceptance Gate
> **Date:** 2026-12-08
> **Scope:** Task B only
> **Method:** static inspection of the real source, a route/guard
> enumeration of the live FastAPI application, and a review of the six
> modified baseline assertions.
> **Verdict:** **PASS** on all ten verification points, with one scope
> clarification on point 10 (see §5.10).

---

## 1. The authoritative route/guard inventory

The inventory below was produced from the **live** application object
(`app.main.app`), not from documentation. Every `/api/v1` route is
listed with the role guard that its dependency chain carries.

| Method | Path | Guard |
|---|---|---|
| GET | `/api/v1/admin/users` | `SECURITY_ADMIN` |
| POST | `/api/v1/admin/users/{user_id}/roles` | `SECURITY_ADMIN` |
| DELETE | `/api/v1/admin/users/{user_id}/roles/{role_id}` | `SECURITY_ADMIN` |
| POST | `/api/v1/admin/users/{user_id}/lock` | `SECURITY_ADMIN` |
| DELETE | `/api/v1/admin/users/{user_id}/lock` | `SECURITY_ADMIN` |
| PUT | `/api/v1/admin/users/{user_id}/mfa` | `SECURITY_ADMIN` |
| GET | `/api/v1/admin/audit-logs` | `SECURITY_ADMIN`, `SECURITY_MANAGER` |
| GET | `/api/v1/alerts` | `SOC_ANALYST`, `SECURITY_MANAGER` |
| GET | `/api/v1/alerts/{alert_id}` | `SOC_ANALYST`, `SECURITY_MANAGER` |
| GET | `/api/v1/alerts/{alert_id}/evidence` | `SOC_ANALYST`, `SECURITY_MANAGER` |
| POST | `/api/v1/alerts/{alert_id}/acknowledge` | `SOC_ANALYST` |
| POST | `/api/v1/alerts/{alert_id}/resolve` | `SOC_ANALYST` |
| POST | `/api/v1/alerts/{alert_id}/assign` | `SOC_ANALYST` |
| POST | `/api/v1/alerts/{alert_id}/actions` | `SOC_ANALYST` |
| GET | `/api/v1/alerts/{alert_id}/timeline` | `SOC_ANALYST`, `SECURITY_MANAGER` |
| POST | `/api/v1/alerts/{alert_id}/timeline` | `SOC_ANALYST` |
| GET | `/api/v1/policies` | `SECURITY_ADMIN`, `SECURITY_MANAGER`, `SOC_ANALYST` |
| GET | `/api/v1/policies/{policy_id}` | `SECURITY_ADMIN`, `SECURITY_MANAGER`, `SOC_ANALYST` |
| POST | `/api/v1/policies` | `SECURITY_ADMIN` |
| PUT | `/api/v1/policies/{policy_id}` | `SECURITY_ADMIN` |
| POST | `/api/v1/policies/{policy_id}/activate` | `SECURITY_ADMIN` |
| GET | `/api/v1/login-attempts` | `SOC_ANALYST`, `SECURITY_MANAGER` |
| GET | `/api/v1/manager/dashboard` | `SECURITY_MANAGER` |
| GET | `/api/v1/manager/trends` | `SECURITY_MANAGER` |
| GET | `/api/v1/manager/alerts` | `SECURITY_MANAGER` |
| GET | `/api/v1/manager/soc-kpi` | `SECURITY_MANAGER` |
| GET | `/api/v1/manager/ml-stats` | `SECURITY_MANAGER` |

**Self-service** (every authenticated user, unchanged by M14):
`/api/v1/auth/me`, `/api/v1/auth/sessions`,
`/api/v1/auth/sessions/{session_id}`, `/api/v1/auth/logout`,
`/api/v1/auth/logout-all`, `/api/v1/devices*`, `/api/v1/auth/mfa/verify`,
`/api/v1/auth/refresh`.

**Internal trust boundary** (`X-Internal-Secret`, *not* RBAC):
`/api/v1/internal/actions`, `/api/v1/internal/users/{user_id}`,
`/api/v1/internal/login-events`,
`/api/v1/internal/login-attempts/{login_attempt_id}`,
`/api/v1/internal/pre-token-check`,
`/api/v1/internal/analytics/core`,
`/api/v1/internal/analytics/detection`,
`/api/v1/internal/ml/features`, `/api/v1/internal/ml/health`,
`/api/v1/internal/ml/score`.

**Pre-existing, unchanged by M14:** `GET /api/v1/internal/health` is a
liveness probe with no role guard. It is **byte-identical to HEAD**
(`git show HEAD:app/detection.py` line 1251) and is **not** an M14
artifact. It exposes only a status string and the active policy version.
Recorded as a pre-existing observation, not an M14 finding.

### 1.1 Source references

| File | Guard lines |
|---|---|
| `app/authz.py` | `require_roles` factory at `:172-195`; role vocabulary at `:41-70`; SoD helpers at `:198-254` |
| `app/iam.py` | `:191` (users), `:220` (assign), `:313` (revoke), `:351` (lock), `:379` (unlock), `:407` (mfa), `:444` (audit-logs) |
| `app/alerts.py` | `:370, :423, :436` (reads) · `:539, :586, :665, :724, :871` (writes) |
| `app/detection.py` | `:1349, :1379` (policy reads) · `:1406, :1505, :1579` (policy writes) |
| `app/manager.py` | `:1787, :1857, :1916, :1992, :2037` — all five are `GET` |
| `app/login_history.py` | `GET /login-attempts` → `SOC_ANALYST`, `SECURITY_MANAGER` |

---

## 2. The ten verification points

### 2.1 Manager cannot execute ordinary SOC mutations — **PASS**

`app/alerts.py` — the five operational write routes require
`require_roles("SOC_ANALYST")` **only**:

| Route | Line | Guard |
|---|---|---|
| `POST /alerts/{id}/acknowledge` | `:539` | `SOC_ANALYST` |
| `POST /alerts/{id}/resolve` | `:586` | `SOC_ANALYST` |
| `POST /alerts/{id}/assign` | `:665` | `SOC_ANALYST` |
| `POST /alerts/{id}/actions` | `:724` | `SOC_ANALYST` |
| `POST /alerts/{id}/timeline` | `:871` | `SOC_ANALYST` |

The Manager holds `SECURITY_MANAGER`, which is not in any of those
allow-lists, so `require_roles` answers **403**.

**Evidence:** `tests/test_m14_rbac.py::TestRbac01ManagerForbiddenMutations`
(8 tests) and `tests/test_rbac.py::test_acknowledge_security_manager_forbidden`
(now asserting 403).

### 2.2 Manager cannot execute policy mutations — **PASS**

`app/detection.py` — `POST /policies` (`:1505`), `PUT /policies/{id}`
(`:1579`) and `POST /policies/{id}/activate` (`:1406`) all require
`require_roles("SECURITY_ADMIN")` **only**. The Manager's
`SECURITY_MANAGER` grants it the two READ routes (`:1349`, `:1379`) and
nothing else.

**Evidence:** `tests/test_m14_rbac.py::TestRbac03SocPolicyAccess` and
`tests/test_postgres_security.py::test_a_soc_analyst_cannot_activate_a_policy`
(now asserting the **read succeeds** and the **activation is still 403**).

### 2.3 Manager can read audit logs without gaining IAM administration — **PASS**

`app/iam.py:444`:
`ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN", "SECURITY_MANAGER"))`.

Every **other** `/api/v1/admin/*` route remains `SECURITY_ADMIN`-only
(`:191`, `:220`, `:313`, `:351`, `:379`, `:407`). The Manager can reach
exactly one admin route — a read.

**Frontend:** the frontend does **not** grant the Manager the whole admin
area. `frontend/src/app/router/policy.ts` splits it:

* `admin-users` section — `roles: [UserRole.SECURITY_ADMIN]`, prefix
  `PATHS.adminUsers` (`:173-183`);
* `audit-logs` section — `roles: [UserRole.SECURITY_ADMIN, UserRole.SECURITY_MANAGER]`,
  prefix `PATHS.auditLogs` (`:194-205`).

`sectionForPath()` (`:404-424`) picks the **longest matching prefix**,
so `/admin/users` cannot fall into the `audit-logs` section, and
`canAccessPath()` (`:436-444`) refuses it for the Manager.

**Evidence:** `tests/test_m14_rbac.py::TestRbac02ManagerReads`,
`frontend/src/app/router/policy.test.ts`, `frontend/src/app/router/guards.test.tsx`.

### 2.4 SOC can read policies without gaining policy mutation rights — **PASS**

`app/detection.py:1349` and `:1379` add `SOC_ANALYST` to the two read
routes. The three write routes (`:1406`, `:1505`, `:1579`) are
untouched and remain `SECURITY_ADMIN`-only.

**Frontend:** the policy section is readable by the SOC
(`policy.ts:152-158`), but the *write* capability is a separate,
explicit table: `POLICY_MUTATION_ROLES = [UserRole.SECURITY_ADMIN]`
(`policy.ts:302`) and `canWritePolicies(roles)` (`:317-319`). The
`PolicyEditor` consumes `canWritePolicies` and renders a read-only mode
rather than the write controls.

**Evidence:** `tests/test_m14_rbac.py::TestRbac03SocPolicyAccess`,
`tests/test_postgres_policy_crud.py::test_a_soc_analyst_can_read_the_detail`
**and** the newly added
`test_a_soc_analyst_cannot_edit_the_detail` (a negative counterpart that
did not exist before).

### 2.5 USER cannot gain privileged access — **PASS**

No route in §1 lists `USER` in a privileged guard. `require_roles`
(`app/authz.py:187-193`) computes `ctx.roles & frozenset(allowed_roles)`
and raises **403** when the intersection is empty. A `USER`-only account
has an empty intersection with every privileged allow-list.

The self-service surface (`:60` above) requires a session but **no
privileged role**, which is correct and unchanged.

**Evidence:** `tests/test_m14_rbac.py::TestRbac04UserCannotAccessPrivilegedEndpoints`.

### 2.6 Internal service authentication remains unchanged — **PASS**

`app/internal_auth.py` was **not modified by M14** — it does not appear in
the M14 edit inventory and `git diff HEAD -- app/internal_auth.py` is
empty. The `X-Internal-Secret` verification (`verify_internal_secret`,
`app/internal_auth.py:159-181`, constant-time comparison via
`secrets.compare_digest`) is intact, and the internal routers
(`app/internal_actions.py`, `app/core_analytics.py`,
`app/detection_analytics.py`, `app/ml.py`) are untouched.

**Evidence:** `tests/test_m14_rbac.py::TestRbac16Boundaries`,
`tests/test_internal_auth.py`, `tests/test_internal_actions.py`.

### 2.7 No alternative route, alias or generic handler bypasses the restriction — **PASS**

Verified by enumerating the **live** route table (not by reading the
modules):

1. **Every `/api/v1` route was enumerated** and its guard listed in §1.
   There is exactly one route per (method, path) — no duplicate
   registration, no second handler for the same path.
2. **The IAM router is mounted once**, at prefix `/api/v1/admin`
   (`app/main.py:117`). The role-management surface has **no** alternative
   spelling: the only role-assignment route is
   `POST /api/v1/admin/users/{user_id}/roles`, and the only role-removal
   route is `DELETE /api/v1/admin/users/{user_id}/roles/{role_id}`.
   A search of the whole `app/` tree for `UserRole(` finds exactly **one**
   write site outside the models: `app/iam.py:282`.
3. **No generic "update user" handler** exists that could accept a role
   list. Account *edit* is explicitly outside the IAM router's scope
   (see the module docstring of `app/iam.py`).
4. **The frontend has one permission source.** `policy.ts` is the single
   table; `RequireRole`, `HomeRedirect`, `resolvePostLoginPath` and the
   navigation builder all derive from `SECTIONS`. There is no second
   allow-list to drift.
5. **The path-matching is segment-exact.** `sectionForPath` matches
   `pathname === prefix || pathname.startsWith(prefix + '/')`, so
   `/admin/usersomething` does **not** match the `admin-users` prefix and
   `/alertsomething` does **not** match the `alerts` prefix.

**Evidence:** the route enumeration in §1 was produced from
`app.main.app` at review time; `frontend/src/app/router/policy.test.ts`
(36 tests) covers the prefix matching.

### 2.8 Actor identity and timestamps come from trusted server-side context — **PASS**

`app/alerts.py:867-940` (`add_timeline_event`):

* the actor is `get_authenticated_user_id(ctx)` (`app/authz.py:262-264`),
  i.e. the **authenticated session's** user id — **not** anything from the
  request body;
* the actor type is the literal `"user"`;
* the timestamp is the database column's `created_at`
  (`_create_timeline_event`, `app/alerts.py:338`), which the client cannot
  supply;
* the client IP is taken from `ctx.request` via `get_client_ip(ctx.request)`
  — the server's view of the connection.

The request schema (`TimelineEventCreate`) carries only `event_type` and
`comment`; it has **no** `actor_id`, `actor_type`, `created_at` or
`timestamp` field, so a client cannot supply them even if it tried.

**Evidence:** `tests/test_m14_rbac.py::TestRbac12TimelineIntegrity`.

### 2.9 Whitespace-only timeline notes are rejected — **PASS**

`app/alerts.py:918-923`:

```python
comment = (request.comment or "").strip()
if not comment:
    raise HTTPException(
        status_code=422,
        detail="comment must not be empty — a timeline note has to carry content",
    )
```

The `.strip()` runs **before** the emptiness test, so a note of `"   "`,
`"\t\n"` or `None` is refused with **422**.

### 2.10 Existing self-service permissions remain available to privileged users — **PASS (with a clarification)**

**Clarification for the Leader — this corrects an M14-report wording
error.** The M14 open-findings document describes the Manager as "a
read-only role with **no** governance write at all" (R-02). That is
accurate **for the current milestone**, but it must not be read as the
Manager's *final* role definition: **the Manager gains explicit
policy-review write access in M15 and explicit alert-review write access
in M16.** The final Manager role is therefore **not** a role without write
operations.

**Verification that nothing was lost:** the self-service section is
unchanged.

* `policy.ts:207-222` — `self-service` section, `access: 'any-session'`,
  `roles: [...ALL_ROLES]`, prefixes `PATHS.sessions`, `PATHS.devices`,
  `PATHS.profile`. Every authenticated user — including every privileged
  role — reaches it.
* The backend self-service routes are gated by
  `get_current_auth_context` (a session), **not** by a role allow-list,
  so a privileged role never *loses* self-service access.
* `landingPathFor()` (`policy.ts:490-505`) picks the highest-priority
  reachable section; the self-service section has priority 10, so the
  Admin (30), the Manager (40) and the SOC (20/19) land on their own
  areas but never lose self-service.

**Evidence:** `frontend/src/app/router/policy.test.ts` (self-service
section assertions), `frontend/src/app/router/homeRedirect.test.tsx`
(12 tests).

---

## 3. Frontend mutation components

| Component | M14 change | Backend counterpart |
|---|---|---|
| `frontend/src/features/alerts/components/AlertActionPanel.tsx` | the acknowledge / assign / resolve / action / note controls are gated by `canMutateAlerts(roles)`; the Manager sees a read-only notice (I-06) | `app/alerts.py:539, 586, 665, 724, 871` |
| `frontend/src/features/policies/components/PolicyEditor.tsx` | a `readOnlyNote` prop (I-07) distinguishes a role-based read-only mode from the "frozen policy" lifecycle state; the write controls are gated by `canWritePolicies(roles)` | `app/detection.py:1505, 1579` |
| `frontend/src/features/policies/pages/PolicyListPage.tsx` | the create button is gated by `canWritePolicies` | `app/detection.py:1505` |
| `frontend/src/features/policies/pages/PolicyDetailPage.tsx` | the edit / activate controls are gated by `canWritePolicies` | `app/detection.py:1579, 1406` |
| `frontend/src/features/admin/pages/UserManagementPage.tsx` | the role-grant dialog is gated by `roleGrantConflict({ targetRoles, requestedRole, isSelf })`, which mirrors the backend's 409 and 403 | `app/iam.py:256-280` |

**The backend remains authoritative** (R-06). The frontend tables are a
usability layer; every rule behind them has a backend test.

---

## 4. The six modified baseline assertions

The Leader asked for the before/after intent of each modification and why
each is legitimate. **No test was deleted and no coverage was weakened.**

### 4.1 `tests/test_rbac.py` — 2 assertions

**(a) `test_acknowledge_security_manager_allowed` → `..._forbidden`**

* *Before:* asserted that the Manager **could** acknowledge an alert (200).
* *After:* asserts the Manager is **refused** (403), with the reason in the
  docstring (`M14 / D01`).
* *Why legitimate:* the assertion encoded the **pre-M14 behaviour** that
  decision D01 explicitly reverses. Keeping it would have made the suite
  assert a behaviour the Project Owner has ruled out.
* *Coverage:* not weakened — the endpoint is still exercised end to end
  with a privileged role; only the expected status changed, and the
  **negative** direction is now asserted.

**(b) `test_get_policies_soc_analyst_forbidden` → `..._allowed`**

* *Before:* asserted the SOC **could not** read the policy list (403).
* *After:* asserts the SOC **can** (200).
* *Why legitimate:* D09 adds `SOC_ANALYST` to the policy read routes. The
  old assertion directly contradicts the approved decision.
* *Coverage:* not weakened — the *write* half is covered separately
  (§4.3).

### 4.2 `tests/test_postgres_security.py` — 1 assertion

* *Before:* `test_a_soc_analyst_cannot_activate_a_policy` asserted that
  the SOC's `GET /api/v1/policies` returned 403 — i.e. it used the *read*
  as a proxy for the *write*.
* *After:* the test performs the **read** (now 200) **and** an explicit
  `POST /policies/{id}/activate` (still 403).
* *Why legitimate:* under D09 the read is no longer a valid proxy for the
  write restriction, so the test had to probe the write endpoint directly.
* *Coverage:* **strengthened** — the old test asserted one status; the new
  test asserts two, on two different endpoints.

### 4.3 `tests/test_postgres_policy_crud.py` — 1 assertion

* *Before:* `test_a_soc_analyst_cannot_read_the_detail` asserted 403 on
  `GET /policies/{id}`.
* *After:* renamed to `..._can_read_the_detail`, asserting 200 — **and a
  new negative test was added**, `test_a_soc_analyst_cannot_edit_the_detail`,
  which asserts that `PUT /policies/{id}` is still refused.
* *Why legitimate:* D09 grants the read; it does not grant the write.
* *Coverage:* **strengthened** — one test became two, and the removed
  negative assertion was replaced by a negative assertion on the write
  endpoint, which is the permission that actually matters.

### 4.4 `tests/test_detection_soc_completion.py` — 1 assertion

* *Before:* `test_timeline_accepts_the_escalation_marker` asserted that a
  client **could** post the `escalated` marker (200, and that the stored
  event type was `escalated`).
* *After:* `test_timeline_rejects_the_escalation_marker` asserts a
  controlled **400** and that the detail mentions `server-owned`.
* *Why legitimate:* Step E makes the lifecycle events server-owned. The
  old assertion asserted exactly the forgery M14 removes.
* *Coverage:* the test still exercises the full endpoint path; the
  *docstring* was extended to record that escalation is still a timeline
  event and **not** an alert status, that the dedicated endpoint is still
  "approved design / implementation pending" (F-08), and that the M14
  answer is a controlled refusal rather than a silently forged marker.

### 4.5 `tests/test_core_iam_extensions.py` — 1 assertion

* *Before:* `test_security_admin_can_list_assign_and_audit` granted
  `SECURITY_ADMIN` to the shared `user` fixture, which already carries
  `SOC_ANALYST` — a state D03 now forbids.
* *After:* the test creates a **separate** plain account (`grant_target`,
  roles `("USER",)`) as the grant target, and the assertion on the
  assignment stays `200`.
* *Why legitimate:* the *grant-success* path is still exercised; only the
  *fixture* was changed so that the grant is legal under D03. Changing the
  target rather than deleting the assertion preserves the positive path.
* *Coverage:* **strengthened** — a new test
  `test_security_admin_cannot_grant_a_second_privileged_role` was added,
  asserting that the grant to the already-privileged `user` fixture
  returns **409** with `Separation of Duties` in the detail. The old
  fixture-based grant is now the **negative** case.

### 4.6 `frontend/src/features/admin/iam.test.tsx` — 2 fixture changes + 1 new test

* *Before:* the role-grant mock returned
  `makeUser({ roles: ['USER', 'SOC_ANALYST', 'SECURITY_MANAGER'] })` — an
  account holding **two** privileged roles, which D03 forbids — and the
  user list mock returned a target with no explicit roles.
* *After:* the grant response mock returns
  `makeUser({ roles: ['USER', 'SECURITY_MANAGER'] })`, the user-list target
  is `makeUser({ roles: ['USER'] })`, and the renders use
  `makeAuthApi([...])` + `signedIn: true` so the component has a session.
* *Why legitimate:* the old mock data asserted a state the model now
  forbids; it could not be kept without contradicting D03.
* *Coverage:* **strengthened** — a new test
  *“refuses a conflicting privileged grant and says why (M14, D03)”* was
  added. It gives the target `['USER', 'SOC_ANALYST']`, opens the dialog,
  and asserts that the conflict message is shown **and that the POST is
  never made** (`called === false`).

### 4.7 Summary

| File | Assertions modified | Assertions added | Deleted | Coverage |
|---|---|---|---|---|
| `tests/test_rbac.py` | 2 | 0 | 0 | preserved (direction reversed per D01/D09) |
| `tests/test_postgres_security.py` | 1 | 1 probe | 0 | **strengthened** |
| `tests/test_postgres_policy_crud.py` | 1 | 1 | 0 | **strengthened** |
| `tests/test_detection_soc_completion.py` | 1 | 0 | 0 | preserved (direction reversed per Step E) |
| `tests/test_core_iam_extensions.py` | 1 (fixture) | 1 | 0 | **strengthened** |
| `frontend/.../iam.test.tsx` | 2 (fixture) | 1 | 0 | **strengthened** |

**Zero tests were deleted. Zero assertions were removed without a
replacement.** Every modification encodes an approved M14 decision
(D01, D03, D09 or Step E), and each is documented in the test's own
docstring.

---

## 5. Task B verdict

| # | Verification point | Result |
|---|---|---|
| 1 | Manager cannot execute ordinary SOC mutations | **PASS** |
| 2 | Manager cannot execute policy mutations | **PASS** |
| 3 | Manager can read audit logs without gaining IAM administration | **PASS** |
| 4 | SOC can read policies without gaining policy mutation rights | **PASS** |
| 5 | USER cannot gain privileged access | **PASS** |
| 6 | Internal service authentication unchanged | **PASS** |
| 7 | No route/alias/generic-handler bypass | **PASS** |
| 8 | Actor identity + timestamps from trusted server-side context | **PASS** |
| 9 | Whitespace-only timeline notes rejected | **PASS** |
| 10 | Self-service permissions remain available to privileged users | **PASS** (with the §2.10 clarification on the Manager's *final* role) |
| — | Six baseline assertions reviewed | **PASS** — 6/6 legitimate, coverage preserved or strengthened, 0 deletions |
