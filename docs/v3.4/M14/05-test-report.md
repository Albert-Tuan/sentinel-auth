# M14 — Test Report

> **Milestone:** M14 — Baseline Audit, RBAC Hardening & Separation of Duties
> **Date:** 2026-12-07
> **Environment:** Fedora Linux, Python 3.14, PostgreSQL 16 (isolated container
> `sentinel-m14-pg`, published on a non-default port), Node 22.23.1

---

## 1. How to read this report

* Every number below is an **actual** result of a command that was executed.
* Nothing is reported as passing that was not executed.
* A test that was **skipped** is reported as **NOT RUN**, never as passed.
* No assertion was weakened and no test was deleted to obtain a green run.
  Where a baseline test asserted behaviour that D01/D03/D09 intentionally
  changed, the assertion was **updated to the new expected behaviour** and
  the change is listed explicitly in §7.

---

## 2. The test environment

| Item | Value |
|---|---|
| PostgreSQL | `postgres:16-alpine` in the isolated container `sentinel-m14-pg`, mapped to a non-default host port |
| Disposable databases | `sentinel_core_test`, `sentinel_detection_test`, `sentinel_ml_test`, `sentinel_legacy_test` — every name carries the `_test` marker |
| Node | `v22.23.1` (`/usr/bin/node`) — pinned because Node 24 breaks `AbortSignal` prototype behaviour in the Vitest environment |
| Python | 3.14 with SQLAlchemy 2.x, psycopg2 and psycopg 3 |

No production or shared database was contacted. No credential value is
reproduced in this report.

---

## 3. Exact commands and results

### 3.1 The M14 backend suite — RBAC-01 … RBAC-16 (application layer)

```bash
cd /run/media/thaus/Lab/1_Project/sentinel-auth/sentinel-auth
python3 -m pytest tests/test_m14_rbac.py -q
```

```
...............................................................          [100%]
63 passed in 2.49s
```

**63 passed, 0 failed, 0 skipped.**

### 3.2 The M14 backend suite — against REAL PostgreSQL

```bash
POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55499 \
POSTGRES_DB=sentinel_core_test POSTGRES_USER=sentinel \
POSTGRES_PASSWORD=<redacted> \
python3 -m pytest tests/test_m14_separation_of_duties_postgres.py -q
```

```
............                                                             [100%]
12 passed in 2.78s
```

**12 passed, 0 failed, 0 skipped.**

This is the module that proves RBAC-06, RBAC-07 and RBAC-15 at the database
level. It was **not** run on SQLite.

### 3.3 The full backend suite — SQLite (no PostgreSQL configured)

```bash
python3 -m pytest -q
```

```
1387 passed, 59 skipped in 94.07s (0:01:34)
```

The 59 skips are the modules that require a PostgreSQL URL or the demo
databases; the skip reasons are listed in §3.6.

### 3.4 The full backend suite — PostgreSQL wired up

```bash
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55499 \
       POSTGRES_USER=sentinel POSTGRES_PASSWORD=<redacted> \
       POSTGRES_DB=sentinel_legacy_test \
       CORE_DETECTION_TEST_URL="postgresql://…@127.0.0.1:55499/sentinel_core_test" \
       DETECTION_TEST_URL="postgresql://…@127.0.0.1:55499/sentinel_detection_test" \
       ML_TEST_URL="postgresql://…@127.0.0.1:55499/sentinel_ml_test" \
       CORE_ANALYTICS_TEST_URL="postgresql://…@127.0.0.1:55499/sentinel_core_test"
python3 -m pytest -q
```

```
1691 passed, 17 skipped in 124.17s (0:02:04)
```

**1691 passed, 0 failed, 17 skipped.** This is the widest-coverage run: it
includes the live Manager integration tests, the full-system E2E tests and
the analytics contract tests that only run with the database URLs set.

### 3.5 The PostgreSQL-only modules, run on their own

```bash
POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55499 \
POSTGRES_DB=sentinel_legacy_test POSTGRES_USER=sentinel \
POSTGRES_PASSWORD=<redacted> \
python3 -m pytest -q tests/test_postgres_policy_crud.py tests/test_postgres_security.py
```

```
........................................................................ [ 68%]
.................................                                        [100%]
105 passed in 35.64s
```

> **A note on the database target.** These two modules load **all three**
> schemas into one database, because they exercise the historical
> single-database layout. Pointing them at `sentinel_core_test` would drop
> that database's schema and contaminate the bounded-context topology. They
> therefore use `sentinel_legacy_test`, exactly as
> `scripts/ci_bootstrap_postgres.sh` documents. This is the pre-existing
> convention, not an M14 change.

### 3.6 The 17 remaining skips

Every skip is an **absent capability**, not a failure:

| Skip reason | Modules |
|---|---|
| the demo databases are not provisioned | `tests/test_demo_fixtures.py` (15 checks), `tests/test_e2e_fixture_guards.py` (2 checks) |

The demo stack (`scripts/demo_stack.sh`) was not started for this milestone.
Every other module — including all the live PostgreSQL ones — ran.

The 59 skips of the SQLite-only run (§3.3) were the same demo checks plus
the modules that require `CORE_DETECTION_TEST_URL` / `DETECTION_TEST_URL` /
`ML_TEST_URL` / `CORE_ANALYTICS_TEST_URL`. All of those ran in §3.4.

### 3.7 The frontend suite

```bash
cd frontend
PATH=/usr/bin:$PATH npx vitest run
```

```
 ✓ src/features/alerts/alertQueue.test.tsx (23 tests) 2740ms
 ✓ src/features/policies/policyEditorHotfix.test.tsx (16 tests) 3163ms
 ✓ src/app/router/homeRedirect.test.tsx (12 tests) 3203ms
 ✓ src/app/router/policy.test.ts (36 tests) 20ms
 ✓ src/features/devices/devices.test.tsx (14 tests) 7947ms
 …
 Test Files  20 passed (20)
      Tests  295 passed (295)
   Duration  23.93s
```

**295 passed, 0 failed.**

### 3.8 Type checking, lint and production build

```bash
cd frontend && PATH=/usr/bin:$PATH npm run typecheck
```
```
> tsc -b --noEmit
(no output — clean)
```

```bash
cd frontend && PATH=/usr/bin:$PATH npm run lint
```
```
> eslint .
(no output — clean)
```

```bash
cd frontend && PATH=/usr/bin:$PATH npm run build
```
```
✓ built in 2.18s
dist/assets/index-Bp07sdf3.js   422.09 kB │ gzip: 124.36 kB
```

---

## 4. The acceptance criteria, one by one

| # | Criterion | Status | Evidence |
|---|---|---|---|
| **RBAC-01** | Manager receives 403 from every forbidden operational mutation | **PASS** | `test_m14_rbac.py::TestRbac01ManagerForbiddenMutations` — 8 tests (acknowledge, resolve, assign, protective action, timeline note, policy create/edit/activate, user management) |
| **RBAC-02** | Manager can read alerts, evidence, timeline, policies, login history, analytics and audit logs | **PASS** | `test_m14_rbac.py::TestRbac02ManagerReads` — 9 tests |
| **RBAC-03** | SOC can read policies but cannot create, edit or activate them | **PASS** | `test_m14_rbac.py::TestRbac03SocPolicyAccess` — 7 tests |
| **RBAC-04** | USER cannot access privileged endpoints | **PASS** | `test_m14_rbac.py::TestRbac04UserIsUnprivileged` — 8 parametrized tests |
| **RBAC-05** | Admin cannot grant a second privileged role to an existing privileged account | **PASS** | `test_m14_rbac.py::TestRbac05SeparationOfDuties` — 3 tests |
| **RBAC-06** | Concurrent privileged-role assignments cannot violate mutual exclusivity | **PASS** | `test_m14_separation_of_duties_postgres.py::TestRbac06Concurrency` — 1 test, **real PostgreSQL**, two connections, two transactions, asserts exactly one `23505` and exactly one privileged role |
| **RBAC-07** | Direct database insertion of conflicting privileged roles violates the PostgreSQL constraint | **PASS** | `test_m14_separation_of_duties_postgres.py::TestRbac07DatabaseConstraint` — 4 tests, **real PostgreSQL**, asserts SQLSTATE `23505` on a direct `INSERT` |
| **RBAC-08** | Admin cannot grant a privileged role to themselves | **PASS** | `test_m14_rbac.py::TestRbac08NoSelfGrant` — 2 tests |
| **RBAC-09** | Existing sessions are revoked on actual role changes | **PASS** | `test_m14_rbac.py::TestRbac09SessionRevocation` — 4 tests (a real change revokes; a no-op does not, creates no duplicate row and writes no audit entry) |
| **RBAC-10** | USER base-role removal is rejected | **PASS** | `test_m14_rbac.py::TestRbac10BaseRoleIsRetained` — 2 tests |
| **RBAC-11** | Last-active-Admin protection remains intact | **PASS** | `test_m14_rbac.py::TestRbac11LastActiveAdmin` — 3 tests |
| **RBAC-12** | Client-generated server-owned timeline events are rejected | **PASS** | `test_m14_rbac.py::TestRbac12TimelineIntegrity` — 5 tests (one of them parametrized over **all eight** server-owned event types) |
| **RBAC-13** | Frontend Manager pages expose no forbidden mutation controls | **PASS** | `frontend/src/features/alerts/alertMutations.test.tsx`, `frontend/src/features/alerts/alertDetail.test.tsx` — the Manager render asserts the absence of every mutation control |
| **RBAC-14** | Manager audit-log access does not expose user-management routes | **PASS** | `frontend/src/app/router/policy.test.ts` (36 tests) and `frontend/src/app/router/guards.test.tsx` — the Manager reaches `/admin/audit-logs` and is refused `/admin/users` |
| **RBAC-15** | Legacy conflicting role records are detected without destructive modification | **PASS** | `test_m14_rbac.py::TestRbac15LegacyConflictsAreDetected` (2 tests) **and** `test_m14_separation_of_duties_postgres.py::TestRbac15LegacyDetection` (2 tests, real PostgreSQL) — the migration refuses and the account, its roles and its audit history survive unchanged |
| **RBAC-16** | Existing bounded-context and internal-auth boundaries remain intact | **PASS** | `test_m14_rbac.py::TestRbac16Boundaries` (3 tests) **and** the whole `tests/test_bounded_context_isolation.py` / `tests/test_postgres_topology.py` / `tests/test_postgres_auth.py` suites, which ran green in §3.4 |

**16 of 16 PASS.**

---

## 5. The M14 test modules in detail

### 5.1 `tests/test_m14_rbac.py` — 63 tests

| Class | Tests | Covers |
|---|---|---|
| `TestRbac01ManagerForbiddenMutations` | 8 | RBAC-01 |
| `TestRbac02ManagerReads` | 9 | RBAC-02 |
| `TestRbac03SocPolicyAccess` | 7 | RBAC-03 |
| `TestRbac04UserIsUnprivileged` | 8 | RBAC-04 |
| `TestRbac05SeparationOfDuties` | 3 | RBAC-05 |
| `TestRbac08NoSelfGrant` | 2 | RBAC-08 |
| `TestRbac09SessionRevocation` | 4 | RBAC-09 |
| `TestRbac10BaseRoleIsRetained` | 2 | RBAC-10 |
| `TestRbac11LastActiveAdmin` | 3 | RBAC-11 |
| `TestRbac12TimelineIntegrity` | 5 | RBAC-12 |
| `TestRbac15LegacyConflictsAreDetected` | 2 | RBAC-15 |
| `TestRbac16Boundaries` | 3 | RBAC-16 |

The module runs on SQLite (it needs no PostgreSQL-specific behaviour) and
is imported by the standard suite.

### 5.2 `tests/test_m14_separation_of_duties_postgres.py` — 12 tests

| Class | Tests | Covers |
|---|---|---|
| `TestMigration` | 5 | the migration creates the index, is idempotent, aborts on a conflicting account, aborts on a missing base role, and the rollback removes only the index |
| `TestRbac07DatabaseConstraint` | 4 | the index is partial and unique; a direct conflicting insert is rejected with `23505`; the base role is unaffected; one privileged role per account is allowed |
| `TestRbac06Concurrency` | 1 | two concurrent grants → exactly one `23505` → exactly one privileged role |
| `TestRbac15LegacyDetection` | 2 | the pre-flight finds a conflicting account and a missing base role, and changes nothing |

Every test rebuilds the schema from **`schema-core-v3.3.sql`** first, so the
"upgrade from a v3.3 database" premise is real, not simulated.

The module refuses to run against a protected database name
(`tests/postgres_env.py::assert_disposable_database`).

---

## 6. The migration's own test evidence

| Property | Test | Result |
|---|---|---|
| The migration succeeds on v3.3 data | `TestMigration::test_the_migration_creates_the_index` | PASS |
| The migration is idempotent | `TestMigration::test_the_migration_is_idempotent` | PASS |
| The migration aborts on a conflicting account | `TestMigration::test_the_migration_aborts_on_a_conflicting_account` | PASS — the assertion also proves the account and its roles are **byte-for-byte unchanged** |
| The migration aborts on a missing base role | `TestMigration::test_the_migration_aborts_on_a_missing_base_role` | PASS |
| The rollback removes only the index | `TestMigration::test_the_rollback_removes_only_the_index` | PASS — the role rows survive the rollback |
| The index is partial | `TestRbac07DatabaseConstraint::test_the_index_is_partial_and_unique` | PASS |

---

## 7. Baseline tests whose assertions changed

Six baseline assertions encoded behaviour that D01, D03 and D09 intentionally
changed. Each was **updated to the new expected behaviour** — none was
deleted, and none was weakened.

| File | Test | Before | After | Decision |
|---|---|---|---|---|
| `tests/test_rbac.py` | `test_acknowledge_security_manager_allowed` | 200 | **403** | D01 |
| `tests/test_rbac.py` | `test_get_policies_soc_analyst_forbidden` | 403 | **200** | D09 |
| `tests/test_postgres_security.py` | `test_a_soc_analyst_cannot_activate_a_policy` | asserted a 403 on a **read** | asserts a **200 on the read** and a **403 on the activation** — strictly stronger | D09 |
| `tests/test_postgres_policy_crud.py` | `test_a_soc_analyst_cannot_read_the_detail` | 403 | **200**, and a **new** test `test_a_soc_analyst_cannot_edit_the_detail` was **added** | D09 |
| `tests/test_detection_soc_completion.py` | `test_timeline_accepts_the_escalation_marker` | 200 | **400** | Step E |
| `tests/test_core_iam_extensions.py` | `test_security_admin_can_list_assign_and_audit` | granted `SECURITY_ADMIN` to the shared `user` fixture (which holds `SOC_ANALYST`) | grants it to a **plain** account instead, and a **new** test `test_security_admin_cannot_grant_a_second_privileged_role` was **added** | D03 |

Two notes on the changes:

* `test_a_soc_analyst_cannot_activate_a_policy` was previously asserting a
  403 on `GET /api/v1/policies`. That assertion was **wrong under D09** — the
  SOC may now read the list. The replacement is **stronger**: it proves the
  read is allowed *and* that the write is refused, so both halves of RBAC-03
  are covered.
* The escalation-marker test now documents *why* the 400 is the right
  answer: the escalation endpoint is still "approved design / implementation
  pending", so M14's answer is a controlled refusal rather than a silently
  forged marker. This is recorded in `07-open-findings-and-decisions.md`.

---

## 8. What was NOT run

| Item | Status | Reason |
|---|---|---|
| The Playwright end-to-end browser suite | **NOT RUN** | it needs a running stack (backend + frontend + PostgreSQL + the seeded demo databases); the demo stack was not started for M14 |
| The demo-fixture checks (`test_demo_fixtures.py`, `test_e2e_fixture_guards.py`) | **NOT RUN** — 17 skips | the demo databases are not provisioned; `scripts/demo_stack.sh start` was not executed |
| A migration against a **production** database | **NOT RUN, and not permitted** | the task forbids executing migrations against production or shared databases |
| A migration against a **shared** database | **NOT RUN, and not permitted** | same |
| The ML model retraining / scoring checks | **NOT APPLICABLE** | M14 does not touch the ML models, the six-feature contract or the scoring formulas; the existing analytics suites ran green (§3.4) |

---

## 9. Regression summary

| Suite | Before M14 | After M14 |
|---|---|---|
| The full backend suite (PostgreSQL wired) | — | **1691 passed, 17 skipped, 0 failed** |
| The frontend suite | — | **295 passed, 0 failed** |
| Type checking | — | **clean** |
| Lint | — | **clean** |
| Production build | — | **succeeded** |

**No test was removed and no assertion was weakened to obtain these results.**

---

## 10. Test-environment fixes made during M14

These were test-harness defects, not product defects, and they are recorded
for transparency.

| Defect | Symptom | Fix |
|---|---|---|
| The M14 PostgreSQL module applied the migration through a session that already had an open transaction | `InvalidRequestError: This connection has already initialized a SQLAlchemy Transaction()` | the migration is applied through a **psycopg3** connection in AUTOCOMMIT mode — the transaction belongs to the script, exactly as `psql -f` runs it |
| The SQLSTATE was read from the wrong attribute | `AssertionError: None == '23505'` | a `_sqlstate()` helper reads `pgcode` first, then `diag.sqlstate`, then falls back to the index name |
| A rollback test passed a **username** where a **UUID** was expected | `invalid input syntax for type uuid: "rollback_user"` | the test now keeps the returned UUID |
| The base-role test asserted the failure **outside** the `pytest.raises` block | the `IntegrityError` escaped as an error instead of being caught | the insert and the commit are now both inside the `pytest.raises` block |
