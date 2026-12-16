# M15 — 07 — Test Report

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Branch:** `feature/v3.4-m15-policy-governance` (base `dev` @ `22546b1`)
> **Date:** 2026-12-15
> **Scope of this report:** the tests that were run for this milestone, the
> commands that were run, their real outcome, and the failures that were
> already present on the base branch.

---

## 1. Summary

| Layer | Command | Result |
|---|---|---|
| Backend (pytest, default backend) | `pytest -q` | **1566 passed, 60 skipped** (1 transient teardown error, see §4) |
| Backend M15 / concurrency selection | `pytest -q -k "concurrency or lock or governance"` | **172 passed, 4 skipped** |
| Frontend policy feature | `npx vitest run src/features/policies` | **54 passed** (3 files) |
| Frontend full suite | `npx vitest run` | 297 passed, **17 failed** — all pre-existing on `dev` (§3) |
| Frontend typecheck / lint | `npx tsc --noEmit`, `npx eslint src` | clean |
| Browser E2E (Playwright, real stack) | full suite | **27 passed** |
| HTTP smoke (real API, real roles) | governance flow script | **20/20 checks passed** |
| Schema parity (fresh install vs migration) | M15 governance database tests | passed (§2) |

---

## 2. What the M15 tests prove

The acceptance, invariant and concurrency coverage lives in:

- `tests/test_m15_policy_governance.py` — the API acceptance path:
  submit → review (approve / request changes) → activation, the RBAC of
  each route, the separation-of-duties refusals, the exact-revision
  requirement, the server-owned fields, and the 400/403/404/409/422 map.
- `tests/test_m15_governance_database.py` — the schema parity: the same
  catalogue is produced by a fresh install from
  `infra/postgres/schema-detection-v3.4.sql` and by a migrated v3.3 database
  through `infra/postgres/migrations/v3.4/002-policy-governance.sql`;
  the CHECK constraints, the single-active partial index, the legacy
  classification (`legacy_active`, `bootstrap`) and the absence of
  fabricated approvals.
- `tests/test_postgres_policy_governance.py` — the concurrency scenarios
  T1…T20 against a disposable PostgreSQL database, including the L0
  advisory lock on activation, the supersede-then-activate pair and the
  atomic governance events sharing one `correlation_id`.
- `tests/test_postgres_policy_crud.py`, `tests/test_postgres_bootstrap.py`
  — the reconciled legacy suites: the direct activation calls now go
  through the governance flow, the table counts include the three new
  tables (27 in `public`), and the raw inserts keep `status` and
  `is_active` in agreement.

The browser E2E (`frontend/e2e/e2e-05-policy.spec.ts`,
`e2e-11-policy-editor.spec.ts`) now activate through the real governed
flow with real Admin and Manager tokens, and still prove the frozen
editor, the 409 stale write and the Detection Engine scoring a real login
with the activated policy.

The HTTP smoke ran the same flow against a live uvicorn with the demo
accounts: draft creation, submit (Admin only), approve (Manager only),
stale-revision refusal, activation, supersede, and the review/revision
history.

---

## 3. The 17 frontend unit failures are pre-existing

They are **not** caused by M15. The base branch `dev` @ `22546b1` fails the
same tests with the same error, checked out clean:

| File | Failing |
|---|---|
| `src/app/router/homeRedirect.test.tsx` | 11 |
| `src/features/auth/pages/authPages.test.tsx` | 5 |
| `src/features/alerts/alertQueue.test.tsx` | 1 |

The error is
`TypeError: RequestInit: Expected signal ("AbortSignal {}") to be an instance of AbortSignal`,
which is the local Node **v24.22.1** runtime disagreeing with the
`AbortSignal` that jsdom's `fetch` receives. It is an environment defect,
not an M15 regression; the M15 policy suite passes on the same runtime.

---

## 4. The one transient backend error

`pytest -q` reported
`1 error` after `1566 passed, 60 skipped`, in
`tests/test_m14r1_concurrency_migration_postgres.py::TestMigE07PreflightRoleIdentifiers`
with
`InsufficientPrivilege: Only roles with privileges of the "pg_signal_autovacuum_worker" role may terminate autovacuum workers`.

Re-running that file alone gives **30 passed** in 3.8 s. The failure is
the test's teardown trying to terminate an autovacuum worker owned by the
database superuser, i.e. a privilege condition of the local PostgreSQL
instance under a full-suite load. It is not an M15 test and it does not
reproduce in isolation.

---

## 5. CI

The PR's CI (run after the last commit) is green on all five jobs:

| Job | Result |
|---|---|
| Test & Smoke (py3.11) | pass |
| Test & Smoke (py3.12) | pass |
| Browser E2E (real Chromium) | pass |
| Frontend (real HTTP integration) | pass |
| Frontend (unit & build) | pass |

The first CI runs on this branch were **red**, and they caught what a
local run could not: the local test databases had been created from the
pre-M15 schema, so the new CHECK constraint was never exercised. Three
fixes followed, each committed:

1. the raw writers of `is_active` (the analytics seed, the full-system E2E
   policy setup, the auth/MFA resets and the pre-token probe) now write
   `status` too;
2. the analytics module restores the bootstrap policy after recreating the
   schema;
3. the activation-race cleanup no longer deletes the bootstrap policy.

## 6. What was NOT run

- No deployment, no merge into `dev` or `main`.
- M16 was not started.

---

## 7. Reproduction

```bash
# backend
pytest -q

# frontend
cd frontend && npx tsc --noEmit && npx eslint src && npx vitest run

# browser E2E, against a running demo stack
export DEMO_ENV_FILE=$PWD/.env.demo E2E_BASE_URL=http://localhost:55173 E2E_API_URL=http://localhost:8000
export E2E_ALLOW_WRITE_TO="sentinel_core_demo sentinel_detection_demo sentinel_ml_demo"
npx --prefix frontend playwright test --config frontend/playwright.config.ts
```
