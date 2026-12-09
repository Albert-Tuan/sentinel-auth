# M14 — Implementation Handoff

> **Milestone:** M14 — Baseline Audit, RBAC Hardening & Separation of Duties
> **Branch:** `fix/admin-account-lock` (development branch)
> **Base commit:** `146354495185456ede844d7d52febe967c38c253`
> **Date:** 2026-12-07
> **Deployment status:** **NOT DEPLOYED** — see §8.

---

## 1. What M14 delivers

M14 delivers four things and nothing else:

1. **A baseline audit** of the repository as it stood, recorded in
   `00-baseline-audit.md`.
2. **An RBAC hardening** that makes `SECURITY_MANAGER` a read-only governance
   role, gives `SOC_ANALYST` read access to the policies, and gives
   `SECURITY_MANAGER` read access to the administrative audit logs.
3. **A Separation-of-Duties rule** — at most one privileged role per account —
   enforced in the application **and** in the database, with a safe migration.
4. **A timeline-integrity rule** — a client may only write ordinary notes;
   the server owns the lifecycle events.

---

## 2. The repository state after M14

```
Branch:  fix/admin-account-lock
HEAD:    146354495185456ede844d7d52febe967c38c253   (unchanged — M14 was not committed)
Working tree: MODIFIED (see the file list in §4)
```

**No commit was made, nothing was pushed, and nothing was deployed.** The
changes are in the working tree, awaiting the Project Leader's review.

The pre-existing working-tree modifications that were present when M14 started
were preserved in full; none was reverted or overwritten. See
`00-baseline-audit.md` §1.1 for the complete list.

---

## 3. The architecture M14 preserved

| Constraint | How it was honoured |
|---|---|
| The FastAPI modular monolith | no new module, no new service, no new framework |
| The three bounded contexts | Core, Detection and ML kept their boundaries; the ML service was not touched at all |
| The PostgreSQL separation | the three databases keep their own schemas; the change is confined to `sentinel_core` |
| The internal API trust boundaries | `/api/v1/internal/*` still authenticates with `X-Internal-Secret`; not one line changed |
| The stateful opaque-token authentication | untouched — `app/authz.py::get_current_auth_context` still resolves the session and the roles from the database in real time |
| The React + TypeScript frontend | untouched — the existing centralized route table was extended, not replaced |
| The ML artifacts and the inference behaviour | untouched |
| The risk-scoring formulas and the feature semantics | untouched |

M14 introduced **no** new authorization framework, **no** permission-management
UI, **no** additional service, **no** external dependency and **no**
infrastructure change.

---

## 4. The complete file list

### 4.1 New files

| File | Purpose |
|---|---|
| `infra/postgres/schema-core-v3.4.sql` | the fresh-install Core schema for v3.4 |
| `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` | the upgrade migration with the pre-flight |
| `tests/test_m14_rbac.py` | 63 tests, RBAC-01 … RBAC-16 |
| `tests/test_m14_separation_of_duties_postgres.py` | 12 tests against real PostgreSQL |
| `frontend/src/test/SignedInHarness.tsx` | the authenticated render harness |
| `docs/v3.4/M14/00-baseline-audit.md` | the baseline audit |
| `docs/v3.4/M14/01-rbac-matrix-before-after.md` | the RBAC matrix |
| `docs/v3.4/M14/02-separation-of-duties-design.md` | the SoD design |
| `docs/v3.4/M14/03-database-migration.md` | the migration runbook |
| `docs/v3.4/M14/04-api-and-frontend-impact.md` | the API and frontend impact |
| `docs/v3.4/M14/05-test-report.md` | the test report |
| `docs/v3.4/M14/06-implementation-handoff.md` | this document |
| `docs/v3.4/M14/07-open-findings-and-decisions.md` | the open findings |

### 4.2 Modified — product code

| File | Change |
|---|---|
| `app/authz.py` | the role vocabulary, the SoD helpers, the 409 constant and message |
| `app/iam.py` | the SoD enforcement, the self-grant refusal, the unique-violation conversion, the base-role guard, the Manager read access to the audit logs |
| `app/alerts.py` | the write routes restricted to the SOC, the timeline vocabulary, the note validation |
| `app/detection.py` | the SOC added to the two policy read routes |
| `frontend/src/app/router/policy.ts` | the section split, the SOC on the policies, the capability helpers, the SoD conflict helper |
| `frontend/src/features/alerts/components/AlertActionPanel.tsx` | the read-only Manager panel |
| `frontend/src/features/policies/pages/PolicyListPage.tsx` | the read-only policy cards |
| `frontend/src/features/policies/pages/PolicyDetailPage.tsx` | the read-only policy detail |
| `frontend/src/features/policies/components/PolicyEditor.tsx` | the `readOnlyNote` prop |
| `frontend/src/features/admin/pages/UserManagementPage.tsx` | the role-grant validation |
| `frontend/src/test/fixtures.ts` | the `makeAuthApi` helper |
| `frontend/src/test/renderApp.tsx` | the `signedIn` render option |

### 4.3 Modified — infrastructure

| File | Change |
|---|---|
| `scripts/ci_bootstrap_postgres.sh` | loads the v3.4 Core schema |
| `infra/postgres/init/00-init-databases.sh` | the same, for the container init path |

### 4.4 Modified — tests

| File | Change |
|---|---|
| `tests/test_rbac.py` | two assertions updated to D01 / D09 |
| `tests/test_core_iam_extensions.py` | the grant target changed; a new D03 test added |
| `tests/test_detection_soc_completion.py` | the escalation-marker test now asserts the 400 |
| `tests/test_postgres_policy_crud.py` | the SOC policy-read test updated; a SOC write-refusal test added |
| `tests/test_postgres_security.py` | the SOC policy-activation test now proves read-allowed + write-refused |
| `frontend/src/app/router/guards.test.tsx`, `policy.test.ts` | the new section split |
| `frontend/src/features/admin/iam.test.tsx` | the SoD conflict cases |
| `frontend/src/features/alerts/alertDetail.test.tsx`, `alertMutations.test.tsx` | the Manager read-only panel |
| `frontend/src/features/policies/policies.test.tsx`, `policyEditorHotfix.test.tsx` | the read-only policy screens |

### 4.5 Inspected but **not** changed

`app/login_history.py`, `app/manager.py`, `app/internal_actions.py`,
`app/models.py`, `app/schemas.py`, `app/detection_analytics.py`,
`infra/postgres/schema-core-v3.3.sql`,
`infra/postgres/schema-detection-v3.3.sql`,
`infra/postgres/schema-ml-service-v3.3.sql`.

---

## 5. How to review this change

### 5.1 The review path

1. **The rule** — `app/authz.py:41-70` (the vocabulary) and
   `app/authz.py:206-253` (the 409).
2. **The enforcement** — `app/iam.py:218-308` (`assign_role`).
3. **The race handling** — `app/iam.py:120-149` (`_is_unique_violation`).
4. **The database backstop** — `infra/postgres/migrations/v3.4/001-separation-of-duties.sql`.
5. **The timeline rule** — `app/alerts.py:79-124` and `app/alerts.py:867-937`.
6. **The frontend table** — `frontend/src/app/router/policy.ts`.
7. **The proof** — `tests/test_m14_rbac.py` and
   `tests/test_m14_separation_of_duties_postgres.py`.

### 5.2 Reproducing the test evidence

```bash
# 1. the M14 application-layer suite (no database needed)
python3 -m pytest tests/test_m14_rbac.py -q
# → 63 passed

# 2. the M14 database suite (needs a disposable PostgreSQL)
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=<port> \
       POSTGRES_DB=sentinel_core_test POSTGRES_USER=sentinel \
       POSTGRES_PASSWORD=<password>
python3 -m pytest tests/test_m14_separation_of_duties_postgres.py -q
# → 12 passed

# 3. the whole backend suite
python3 -m pytest -q
# → 1691 passed, 17 skipped (with the database URLs exported)

# 4. the frontend
cd frontend && PATH=/usr/bin:$PATH npx vitest run   # → 295 passed
cd frontend && PATH=/usr/bin:$PATH npm run typecheck  # → clean
cd frontend && PATH=/usr/bin:$PATH npm run lint       # → clean
cd frontend && PATH=/usr/bin:$PATH npm run build      # → built
```

### 5.3 Applying the migration to a v3.3 database

```bash
# inspect first — both counts must be 0
psql -d "$CORE_DB" -c "SELECT count(*) FROM (
    SELECT user_id FROM user_roles
    WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')
    GROUP BY user_id HAVING count(*) > 1) t;"
psql -d "$CORE_DB" -c "SELECT count(*) FROM users u WHERE NOT EXISTS (
    SELECT 1 FROM user_roles ur WHERE ur.user_id = u.id AND ur.role_id = 'USER');"

# then apply
psql -v ON_ERROR_STOP=1 --dbname "$CORE_DB" \
     -f infra/postgres/migrations/v3.4/001-separation-of-duties.sql
```

The full runbook, including the rollback, is in
`03-database-migration.md`.

---

## 6. The operational consequences of M14

### 6.1 For a `SECURITY_MANAGER` account

* The alert screens become **read-only**: no acknowledge, no assign, no
  resolve, no note, no protective action.
* The policy screens become **read-only**.
* The administrative audit-log screen becomes **available**.
* The user-management screen stays **closed**.

### 6.2 For a `SOC_ANALYST` account

* The policy list and detail become **available** (read-only).
* Everything operational is unchanged.

### 6.3 For a `SECURITY_ADMIN` account

* Everything administrative is unchanged.
* A second privileged role can no longer be granted — the API answers **409**.
* A privileged role can no longer be granted to one's own account — the API
  answers **403**.

### 6.4 For an integrator with an external script

> **Any script that calls the alert mutation endpoints with a
> `SECURITY_MANAGER` token will now receive HTTP 403.** This is the intended
> D01 behaviour, not a defect. The migration path for such a script is to
> use a `SOC_ANALYST` token — the same role that was already meant to perform
> the operational work.

> **Any script that assigns a role will now receive HTTP 409** when the
> target already holds a privileged role. The script must first revoke the
> existing privileged role.

### 6.5 For the deployment

The migration takes a `SHARE` lock on `user_roles` while it runs. On a Core
database with a meaningful write volume, plan a short maintenance window for
the index creation.

---

## 7. What M14 did **not** do, and what still has to be done

M14 tightened the **existing** governance paths. It did **not** build the new
ones. Two gaps are deliberate and are the very subject of the next milestones.

### 7.1 The direct Admin activation path still exists

`POST /api/v1/policies/{id}/activate` is still callable by a `SECURITY_ADMIN`
with no Manager approval. **M15** replaces it with the approval workflow
(D02: Admin creates → Manager approves → Admin activates).

### 7.2 The direct SOC closure path still exists

`POST /api/v1/alerts/{id}/resolve` is still callable by a `SOC_ANALYST` with no
Manager confirmation. **M16** replaces it with the alert-review workflow
(D04: the Manager confirms the final closure).

### 7.3 The Manager currently has no closure path at all

Until M16 lands, a Manager can neither close an alert directly (the legacy
endpoint is closed to the Manager, per D01) nor approve a closure (M16 does
not exist yet). This is an intentional, temporary state and it is the single
most important constraint on this intermediate version.

> **The M14 version must not be deployed as the governance release.** It is an
> intermediate development-branch state. The task's own instruction is
> explicit: *"Do not deploy this intermediate version. Existing direct Admin
> activation and SOC closure paths must be replaced in M15 and M16 before the
> governance release is accepted."*

---

## 8. Deployment status

| Item | Status |
|---|---|
| Committed | **NO** — the changes are in the working tree only |
| Pushed | **NO** |
| Deployed | **NO** — and it must not be, per §7.3 |
| Tagged / released | **NO** |

The task forbade committing, pushing or deploying without explicit
authorization, and no authorization was given.

---

## 9. Dependencies and preparation for M15

### 9.1 What M15 inherits

* The role vocabulary is centralized in `app/authz.py` — the approval workflow
  can reuse `PRIVILEGED_ROLES`, `BASE_ROLE` and the SoD helpers.
* The 409 conflict shape is established (`SOD_CONFLICT_DETAIL`,
  `sod_conflict_detail`) — M15's approval endpoints can answer a conflict in
  the same shape.
* The frontend policy table already separates "may read" from "may write"
  (`canWritePolicies`) — the approval control has a natural home.
* The migration convention exists (`infra/postgres/migrations/v3.4/…`) — M15's
  schema changes follow the same pre-flight-then-DDL pattern.

### 9.2 What M15 needs

1. **A policy state machine.** A policy must be able to sit in a "pending
   approval" state, and the activation path must require a Manager's
   approval that is *recorded*. The current schema has only
   `is_active` / `activated_at` / `deactivated_at` — M15 needs the new
   columns and a migration.
2. **A draft → review → approved → active flow** with the approver taken from
   the authenticated context, never from the request body (the same principle
   the M14 timeline rule uses).
3. **The Admin-activates-after-approval step**, with the approval revocable
   and every transition audited.
4. **The `SECURITY_MANAGER` write role for the approval operation only** — a
   narrow, explicit capability, not a general write role.
5. **A decision on the escalation endpoint.** The escalation marker is
   currently server-owned with no way to produce it (see
   `07-open-findings-and-decisions.md`, finding F-08).

### 9.3 What M16 needs

1. **The alert-review lifecycle** and the Manager's final-closure
   confirmation.
2. **The removal of the direct SOC closure path**, so that the Manager's
   D04 role has something to do.
3. **A replacement for the escalation marker**, if it is to remain part of the
   design.

### 9.4 Preparation the Project Owner must do before M15

| # | Preparation |
|---|---|
| 1 | Review this M14 implementation and the migration plan |
| 2 | Decide whether the intermediate M14 branch state may be merged to the development branch, or whether M15 should branch from the pre-M14 commit |
| 3 | Provision a **disposable** PostgreSQL for the M15 schema work and agree the migration convention for the new policy states |
| 4 | Confirm whether the escalation endpoint is in scope for M15 or M16 |
| 5 | Confirm the deployment plan for the governance release (M15 + M16 together) |

---

## 10. The review checklist

| # | Item | Where |
|---|---|---|
| 1 | The role vocabulary is centralized and the base role is preserved | `app/authz.py:41-70` |
| 2 | The grant flow rejects a self-grant with 403 | `app/iam.py:256-265` |
| 3 | The grant flow rejects a second privileged role with 409 | `app/iam.py:276-280` |
| 4 | A no-op grant writes nothing | `app/iam.py:269-274` |
| 5 | A lost race is converted to a 409, never a 500 | `app/iam.py:282-293` |
| 6 | The failed operation commits nothing | `app/iam.py:285-293` |
| 7 | The Manager cannot mutate anything operational | `app/alerts.py:535-871` |
| 8 | The SOC can read the policies but not write them | `app/detection.py:1347-1400` and `:1502-1580` |
| 9 | The Manager can read the audit logs but not the user directory | `app/iam.py:192-444` |
| 10 | The timeline accepts notes only | `app/alerts.py:867-937` |
| 11 | The actor comes from the context | `app/alerts.py:925` |
| 12 | The migration pre-flights and refuses | `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` |
| 13 | The rollback is non-destructive | the same file's footer |
| 14 | The frontend has one permission table | `frontend/src/app/router/policy.ts` |
| 15 | The Manager's alert panel has no mutation control | `frontend/src/features/alerts/components/AlertActionPanel.tsx` |
| 16 | The IAM screen validates the grant before sending it | `frontend/src/features/admin/pages/UserManagementPage.tsx` |
| 17 | The 16 acceptance criteria are proved | `05-test-report.md` §4 |
| 18 | M15–M20 were not implemented | `07-open-findings-and-decisions.md` §7 |
