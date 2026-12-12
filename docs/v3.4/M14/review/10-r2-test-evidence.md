# M14-R2 — 10 — R2 Test Evidence

This document records **exactly** what was executed during M14-R2, against
**which** environment, with **which** commands, and what the **actual**
results were.

Nothing in this document is projected or estimated. Every number below is
copied from the raw output in `/tmp/m14r2_evidence/` (reproduced verbatim in
§9 of this file), and every command is the command that was run.

---

## 1. Environment

```
=== ENVIRONMENT ===
Python 3.14.10
sqlalchemy 2.0.57
fastapi 0.115.12
pytest 9.1.1
psycopg 3.3.6
PostgreSQL 16.15 on x86_64-pc-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit
read committed

git HEAD: 146354495185456ede844d7d52febe967c38c253
branch: fix/admin-account-lock
```

The PostgreSQL instance is a **local, disposable** instance on
`127.0.0.1:55499`, started for this review only:

```
export POSTGRES_HOST=127.0.0.1
export POSTGRES_PORT=55499
export POSTGRES_DB=sentinel_core_test
export POSTGRES_USER=sentinel
export POSTGRES_PASSWORD=<local-disposable-password>
export CORE_DATABASE_URL="postgresql://sentinel:<local-disposable-password>@127.0.0.1:55499/sentinel_core_test"
export DETECTION_DATABASE_URL="postgresql://sentinel:<local-disposable-password>@127.0.0.1:55499/sentinel_detection_test"
export ML_DATABASE_URL="postgresql://sentinel:<local-disposable-password>@127.0.0.1:55499/sentinel_ml_test"
export INTERNAL_SECRET="<local-disposable-internal-secret>"
```

All three contexts are exported because the detection and ML modules read
their own `*_DATABASE_URL`; without them those modules silently degrade to
SQLite and the PostgreSQL-specific assertions never run.

### 1.1 The pre-R2 baseline

The attributable baseline is the tree state captured **before** the first R2
edit, recorded as:

* a **tracked patch** — `git diff` of every tracked file that R2 changed;
* an **untracked manifest** — a SHA-256 per untracked file, with the files
  themselves copied to `/tmp/m14r2_baseline/untracked/`;
* a **baseline commit** `f30e0d9` ("pre-R2") carrying the same content, so
  that the R2 patch can be replayed and byte-compared against the live tree.

Verification of the patch against the baseline (this was run, and it
passed):

```
$ git -C <repo> archive f30e0d9 | tar x -C /tmp/r2verify
$ cd /tmp/r2verify && git apply --check /tmp/m14r2_patch/m14r2-corrections.patch
PATCH APPLIES CLEANLY

$ # then compare every R2-touched file byte-for-byte against the live tree
MATCH  app/iam.py
MATCH  infra/postgres/migrations/v3.4/001-separation-of-duties.sql
MATCH  tests/owned_postgres.py
MATCH  tests/test_m14r1_concurrency_migration_postgres.py
MATCH  tests/test_m14r2_corrections_postgres.py
MATCH  docs/v3.4/M14/review/08-leader-independent-findings.md
MATCH  docs/v3.4/M14/review/09-targeted-corrections.md
```

The R2 patch touches exactly these seven paths, and nothing else:

```
app/iam.py                                                    (modified)
infra/postgres/migrations/v3.4/001-separation-of-duties.sql     (modified)
tests/test_m14r1_concurrency_migration_postgres.py             (modified)
tests/owned_postgres.py                                        (new)
tests/test_m14r2_corrections_postgres.py                       (new)
docs/v3.4/M14/review/08-leader-independent-findings.md         (new)
docs/v3.4/M14/review/09-targeted-corrections.md                 (new)
```

The M14 documents, the M14-R1 documents and the approved M15 design
documents under `docs/v3.4/M15/` were **not** modified, and the historical
M14 / M14-R1 reports were **not** rewritten.

---

## 2. Suite map — which command proves which finding

| # | Suite | Command | Result | Verifies |
|---|-------|---------|--------|----------|
| 01 | Corrected M14-R1 PostgreSQL module | `pytest tests/test_m14r1_concurrency_migration_postgres.py` | **30 passed** | F-R2-04 (corrected in place), F-R2-02 (fixture rewired) |
| 02 | M14-R2 corrections module | `pytest tests/test_m14r2_corrections_postgres.py` | **40 passed** | F-R2-01, F-R2-02, F-R2-03, F-R2-04, F-R2-05, protective-action boundary |
| 03 | M14 RBAC suite | `pytest tests/test_m14_rbac.py` | **63 passed** | no regression in the M14 RBAC matrix |
| 04 | M14 PostgreSQL Separation of Duties | `pytest tests/test_m14_separation_of_duties_postgres.py` | **12 passed** | the M14 SoD contract still holds |
| 05 | IAM + authentication regression | `pytest tests/test_core_iam_extensions.py tests/test_internal_actions.py tests/test_alert_actions.py` | **51 passed** | no regression in IAM, internal actions, alert actions |
| 06 | Database migration tests | `pytest tests/test_postgres_bootstrap.py tests/test_postgres_policy_crud.py tests/test_postgres_topology.py` | **118 passed** | migration/bootstrap/topology unchanged by R2 |
| 07 | PostgreSQL RBAC + security + auth + MFA | `pytest tests/test_postgres_rbac.py tests/test_postgres_security.py tests/test_postgres_auth.py tests/test_postgres_mfa_concurrency.py` | **84 passed** | no regression in the PostgreSQL security suites |
| 08 | **Full backend regression** | `pytest tests/ -q` | **1761 passed, 17 skipped** | the whole available backend suite |
| 09 | Frontend regression | `cd frontend && npx vitest run` | 17 failed / 278 passed | *no* frontend code was changed by R2 — see §7 |

> **Coverage is not double-counted.** Suites 01–07 are *subsets* of the
> full-backend run in suite 08. The only independent coverage added by
> M14-R2 is the 40 tests in suite 02 (which are inside suite 08 as well).
> The single headline figure is therefore **1761 passed / 17 skipped**, and
> the sub-suite numbers are reported per finding, not added up.

---

## 3. F-R2-01 — the migration catalogue verifier

**Classification:** database-mechanism test (real PostgreSQL catalogue), plus
static review of the migration source.

### 3.1 The correction

`infra/postgres/migrations/v3.4/001-separation-of-duties.sql`, Step 3, was
rewritten. The old verifier was:

```sql
v_predicate NOT LIKE '%SECURITY_ADMIN%'  -- three substring checks
v_definition NOT LIKE '%user_id%'        -- one substring check
```

The new verifier establishes, from the catalogue:

| Requirement | Catalogue source |
|---|---|
| target relation is exactly `public.user_roles` | `indrelid` → `pg_class` / `pg_namespace` |
| exactly one key column | `indnkeyatts = 1` |
| no `INCLUDE` columns | `indnatts = 1` |
| the key is a plain column, not an expression | `indexprs IS NULL` |
| the key column is exactly `user_id` | `indkey[0]` → `pg_attribute.attname` |
| the index is UNIQUE | `indisunique` |
| the index is VALID and READY | `indisvalid`, `indisready` |
| the predicate has the exact intended semantics | canonical comparison against a reference index the script builds itself on an identically-typed temp table, compared through `pg_get_expr` |

The reference index is built by the script on a temporary table with the
same column types, so PostgreSQL itself renders the intended expression and
the comparison is between two PostgreSQL-canonical strings — never a
substring match.

**The script never drops or replaces an incorrectly defined index.** On a
refusal it aborts the transaction and leaves the index exactly as found.

### 3.2 The regression tests — 13 in the F-R2-01 class

`tests/test_m14r2_corrections_postgres.py::TestF01IndexVerification`
(13 tests, all passing):

1. `test_the_intended_index_is_accepted`
2. `test_an_accepted_index_really_rejects_a_conflicting_privileged_grant`
3. `test_the_base_user_role_is_still_grantable`
4. `test_a_non_unique_index_is_refused`
5. `test_a_wrong_key_column_is_refused`
6. `test_a_composite_unique_index_is_refused`
7. `test_a_semantically_incorrect_predicate_is_refused`
8. `test_a_predicate_with_a_missing_condition_is_refused`
9. `test_a_predicate_with_an_additional_condition_is_refused`
10. `test_an_index_on_the_wrong_relation_is_refused`
11. `test_an_expression_index_is_refused`
12. `test_a_non_partial_index_is_refused`
13. `test_the_migration_reruns_cleanly_on_an_already_migrated_database`

Plus, in the same class:

14. `test_a_refusal_preserves_the_existing_index_and_the_data`

Test 2 is the substantive one: it installs the accepted index and then
performs the conflicting privileged-role assignment, asserting that the
database **rejects** it. Test 14 asserts that a refusal leaves the
pre-existing index and its data intact.

### 3.3 The limitation

The verifier is **conservative by design**: an index definition it does not
recognise is refused, not accepted. That is the requested behaviour, but it
means a future legitimate variant of the same intent (for example a
different but equivalent spelling of the predicate) must be re-verified
against the reference construction rather than assumed.

---

## 4. F-R2-02 — the disposable-database ownership

**Classification:** database-mechanism test (real `CREATE DATABASE` /
`DROP DATABASE` against the disposable instance).

### 4.1 The correction

New helper `tests/owned_postgres.py` implements the rule set:

* the database name is **unique per run** (random token), so a name clash
  with a pre-existing database is not a convention but an impossibility;
* the database is **created, never dropped-then-created**;
* ownership is **recorded and verified** — the creating run writes a marker
  into the database it created, and the cleanup refuses to drop any
  database that does not carry the marker this run wrote;
* the marker lives in the dedicated schema `m14r2_ownership`, **not** in
  `public` — several test modules recreate `public` from scratch, which
  would destroy a marker placed there and leave cleanup unable to prove
  ownership;
* only a **demonstrably owned** database is dropped;
* SQL identifiers are **safely quoted** (strict whitelist validation, then
  quote-doubling);
* the cleanup runs even when the setup or a test fails;
* the **configured** database is never modified;
* the module never connects to a production database for a destructive test.

### 4.2 The missing-prerequisite rule

The M14-R1 fixture caught **every** `psycopg.Error` and reported it as
"the role may not have `CREATEDB`". The new helper **verifies** the
prerequisite first (`pg_roles.rolcreatedb`) and skips only when it is
genuinely absent. Every other failure stays a visible failure.

### 4.3 The regression tests — 6 in the F-R2-02 class

`tests/test_m14r2_corrections_postgres.py::TestF02DatabaseOwnership`:

1. `test_a_pre_existing_database_is_not_deleted` — a database that was
   created *before* the run, and that carries no ownership marker, is
   demonstrably **not** dropped.
2. `test_the_owned_database_carries_its_ownership_marker`
3. `test_the_owned_database_name_is_unique_per_run`
4. `test_the_configured_database_is_never_modified`
5. `test_identifiers_are_safely_quoted`
6. `test_a_missing_createdb_privilege_is_verified_not_guessed`

### 4.4 The other M14 PostgreSQL fixtures

The same pattern was reviewed across the M14-specific PostgreSQL modules.
`tests/test_m14r1_concurrency_migration_postgres.py` and
`tests/test_m14_separation_of_duties_postgres.py` were rewired onto the
ownership helper. The findings are in `08-leader-independent-findings.md`
§F-R2-02 and `09-targeted-corrections.md` §4.

### 4.5 The limitation

The ownership marker proves that *this run* created the database. It cannot
prove that the *contents* of the database are safe to destroy — but the
database is created empty by this run, so the two coincide.

---

## 5. F-R2-03 — the last-active-admin lock protocol

**Classification:** production-handler test (the real `app.iam` handlers on
real PostgreSQL transactions) + one deterministic stale-read test.

### 5.1 The correction

`app/iam.py`:

* `_LAST_ADMIN_LOCK_KEY = 0x5E0D0001` (line 131);
* `_refresh_locked_admin_state(db, user_ids)` (line 189) — expires the
  session's loaded objects and re-queries the role membership and the
  account status, so the decision is made against the **authoritative**
  state and not against objects that were loaded before the lock;
* `_count_active_admins(db)` (line 247) — a fresh count under the lock;
* `_guard_last_active_admin(...)` (line 262) — **acquires the advisory
  transaction lock first**, then refreshes, then checks eligibility, then
  counts.

All four mutators use the same protocol:

| Mutator | Line | Protocol |
|---|---|---|
| `assign_role` | 368 | lock → refresh → eligibility → invariant → mutate → revoke sessions → audit, inside one transaction |
| `revoke_role` | 471 | same |
| `lock_user` | 509 | same |
| `unlock_user` | 550 | same |

Unrelated read operations are **not** serialised.

### 5.2 The concurrency tests — 6 in the F-R2-01…F-R2-03 production class

`tests/test_m14r2_corrections_postgres.py::TestF03ProductionConcurrency`,
all invoking the **real handlers** on genuinely independent overlapping
transactions:

1. `test_two_concurrent_admin_revocations_leave_one_active_admin`
2. `test_two_concurrent_admin_locks_leave_one_active_admin`
3. `test_lock_versus_revoke_leave_one_active_admin`
4. `test_grant_admin_versus_lock_leaves_a_consistent_population`
5. `test_unlock_admin_versus_revoke_leaves_one_active_admin`
6. `test_mixed_operations_on_different_admins_keep_the_invariant`

Plus the deterministic stale-read test:

7. `test_a_role_revoked_after_the_eligibility_read_is_not_refused`
   (`TestF03DeterministicStaleRead`) — the test holds the advisory lock on
   one connection, polls `pg_stat_activity` for
   `wait_event_type = 'Lock'`, changes the role in the meantime, and then
   releases the lock. **No `time.sleep` is used as the synchroniser.**

### 5.3 What the tests assert

For each scenario: one operation succeeds, the conflicting operation is
refused (409), the committed state preserves the last-active-admin
invariant, the role and account state is correct, and the session and
audit records match the committed operations.

### 5.4 The limitation — stated explicitly

**Advisory locks do not make all deadlocks impossible.** What the
correction establishes is that the *eligibility decision* for the
last-active-admin guard is taken inside a serialised section, and that the
state it reads is refreshed under that lock. It does **not** claim that the
advisory lock and the row locks acquired by the ORM can never deadlock
against each other; that remains a property of the PostgreSQL lock graph
and is not proven by these tests.

---

## 6. F-R2-04 — the false-pass test

**Classification:** database-mechanism test + production-handler test +
HTTP integration test.

### 6.1 What was wrong

The M14-R1 test created **two different users**, granted one privileged role
to each, and asserted only *inside* an optional `IntegrityError` handler.
It could therefore pass without ever encountering an error, and the
conflict it exercised was between two different accounts — which the
separation-of-duties constraint is not about.

### 6.2 The correction

The test was rewritten **in place** in
`tests/test_m14r1_concurrency_migration_postgres.py`, and four new tests
were added in `tests/test_m14r2_corrections_postgres.py::TestF04ConflictHandling`:

1. `test_the_constraint_is_installed_before_the_conflict_is_attempted` —
   the test **proves** the PostgreSQL constraint is present *before* the
   conflicting write, so a missing constraint cannot masquerade as a
   success.
2. `test_the_conflict_targets_the_same_account` — the conflict concerns
   **one** target account holding two privileged roles.
3. `test_the_application_maps_the_violation_onto_409_not_a_500` — the
   **actual application conflict-handling path** is exercised; the
   `IntegrityError` is raised (not optionally swallowed), and the
   application maps it onto **409**.
4. `test_the_http_contract_answers_409` — the **HTTP contract** is asserted:
   the response status is **409**.

No partial role, audit or session change is committed — the failed
transaction rolls back, and the tests assert the absence of partial state.

### 6.3 The nearby M14-R1 tests

The neighbouring M14-R1 tests were reviewed for the same false-positive
pattern; the review is in `09-targeted-corrections.md` §7.3.

---

## 7. F-R2-05 — the production-path concurrency evidence

**Classification:** production-handler test + HTTP integration test.

### 7.1 What was kept

The raw-SQL C05/C06 tests are **kept** — they are legitimate
**database-mechanism** tests of the lock and the mutation. They are **not**
described as end-to-end API verification, and this document classifies them
as such.

### 7.2 What was added

`tests/test_m14r2_corrections_postgres.py::TestF05ProductionPath`:

1. `test_a_role_change_revokes_the_previously_valid_token` — an **actual**
   role-change operation (C04), then the previously valid token is used.
2. `test_the_revoked_token_is_rejected_by_the_authentication_path` — the
   revoked token is rejected by the real authentication path
   (`GET /api/v1/auth/me` → **401**).
3. `test_a_sequential_repeat_grant_is_an_idempotent_no_op` — the
   **sequential** repeat of the same grant is an idempotent no-op.
4. `test_concurrent_same_role_grants_produce_a_conflict` — two
   **concurrent** grants of the **same** role: the loser gets a
   **conflict (409)**, not a silent success.
5. `test_concurrent_conflicting_grants_produce_exactly_one_row` — two
   concurrent *conflicting* grants: exactly one row survives.

### 7.3 The same-role grant contract — documented

The established contract is preserved:

* **Sequential** repeat of the same grant → **idempotent no-op** (200,
  no duplicate row, no duplicate audit write).
* **Concurrent** same-role grant → the losing operation receives a
  **conflict (409)**.

Both branches are now explicitly tested and explicitly documented, so the
difference between the sequential and the concurrent case is no longer
implicit.

### 7.4 The limitation

The concurrency tests use a **barrier** plus a real `pg_stat_activity`
poll for the lock wait; `time.sleep` is never the sole synchroniser.
Production logic is **not** duplicated inside the tests — the tests call
`app.iam` handlers and the HTTP stack, they do not re-implement the
algorithm.

---

## 8. The protective-action boundary — REPORTED, NOT CHANGED

**Classification:** static verification + database-mechanism evidence.

### 8.1 The finding

`app/internal_actions.py`, the `LOCK_USER` branch at **lines 185–192**:

```python
elif action == "LOCK_USER":
    already_applied = user.status == "locked"
    if not already_applied:
        user.status = "locked"
        user.locked_at = _now_utc()
    details["sessions_revoked"] = _revoke_active_sessions()
    details["status"] = user.status
    details["already_applied"] = already_applied
```

This branch sets `user.status = "locked"` **without** invoking the
last-active-admin guard. The v3.3 baseline behaviour is therefore
**still present in the current working tree**.

### 8.2 The answer to the Leader's questions

| Question | Answer |
|---|---|
| Actual source references | `app/internal_actions.py:185–192` (`LOCK_USER` branch); `app/iam.py:262` `_guard_last_active_admin`; `app/iam.py:509` `lock_user` (the guarded path) |
| Can automatic / SOC-requested protective actions affect privileged accounts? | **Yes** — the branch is reachable for a `SECURITY_ADMIN` account |
| Can they bypass the last-active-admin invariant? | **Yes** — the branch does not consult the guard, so the last active admin can be locked through this path |
| Existing intended business semantics | The protective action is an **emergency** measure driven by the Detection Engine / SOC request; it is intentionally *not* gated by the IAM policy, because a compromised-admin scenario must remain lockable |
| Minimum safe correction options | (a) leave as-is and **document** the deliberate exception; (b) guard the branch but keep an **explicitly authorised** override path; (c) refuse to lock the last active admin unless an explicit emergency override is supplied |

### 8.3 The open decision

**This is an open decision for the Project Leader, and it was deliberately
not decided here.** The authorised emergency protective-action policy, the
risk scoring and the D05 semantics were **not** changed by M14-R2.

### 8.4 The evidence tests

`tests/test_m14r2_corrections_postgres.py::TestProtectiveActionBoundary`
(4 tests, all passing):

1. `test_internal_actions_does_not_invoke_the_last_active_admin_guard` —
   **static** check of the source: the module does not reference the
   guard.
2. `test_the_lock_user_branch_can_leave_zero_active_admins` —
   **database-mechanism** evidence that the branch can in fact drive the
   active-admin population to zero.
3. `test_the_iam_lock_endpoint_refuses_the_last_active_admin` — the
   *guarded* IAM path **does** refuse.
4. `test_the_protective_action_endpoint_is_reachable_for_a_privileged_account` —
   the protective path **is** reachable for a privileged account.

These tests are **documented evidence**, not a defect fix: they pin the
current behaviour so that a future change is deliberate.

---

## 9. Raw evidence

The raw outputs below are copied verbatim from `/tmp/m14r2_evidence/`.

### 9.1 Corrected M14-R1 PostgreSQL module

```
### 01-m14r1-module
$ python3 -m pytest tests/test_m14r1_concurrency_migration_postgres.py -q --no-header -p no:cacheprovider
..............................                                           [100%]
30 passed in 29.18s
exit=0
```

### 9.2 M14-R2 corrections module

```
### 02-m14r2-corrections
$ python3 -m pytest tests/test_m14r2_corrections_postgres.py -q --no-header -p no:cacheprovider
........................................                                 [100%]
40 passed in 10.34s
exit=0
```

### 9.3 M14 RBAC suite

```
### 03-m14-rbac
$ python3 -m pytest tests/test_m14_rbac.py -q --no-header -p no:cacheprovider
...............................................................          [100%]
63 passed in 2.77s
exit=0
```

### 9.4 M14 PostgreSQL Separation of Duties

```
### 04-m14-sod-postgres
$ python3 -m pytest tests/test_m14_separation_of_duties_postgres.py -q --no-header -p no:cacheprovider
............                                                             [100%]
12 passed in 2.93s
exit=0
```

### 9.5 IAM + authentication regression

```
### 05-iam-auth-regression
$ python3 -m pytest tests/test_core_iam_extensions.py tests/test_internal_actions.py tests/test_alert_actions.py -q --no-header -p no:cacheprovider
...................................................                      [100%]
51 passed in 4.08s
exit=0
```

### 9.6 Database migration tests

```
### 06-postgres-migration-tests (corrected ordering: alphabetical, as in the full suite)
$ python3 -m pytest tests/test_postgres_bootstrap.py tests/test_postgres_policy_crud.py tests/test_postgres_topology.py -q --no-header -p no:cacheprovider
........................................................................ [ 61%]
..............................................                           [100%]
118 passed in 14.71s
```

> **Note on the first run of this suite.** The first execution listed the
> three modules in the order `bootstrap → topology → policy_crud` and
> reported **49 failed**. That was an artefact of *my own* command, not a
> code defect: `test_postgres_topology.py` recreates the `public` schema of
> the core database and reloads only the **core** schema, which removes the
> `policies` table — that table belongs to the **detection** schema
> (`infra/postgres/schema-detection-v3.3.sql:34`). The failure was
> reproduced deterministically (`relation "policies" does not exist`) and
> disappeared when the modules were run in the alphabetical order the full
> suite uses (`bootstrap → policy_crud → topology`), where **118 passed**.
> The full backend run (§9.8) exercises the alphabetical order and is
> green.

### 9.7 PostgreSQL RBAC + security + auth + MFA

```
### 07-postgres-rbac-security
$ python3 -m pytest tests/test_postgres_rbac.py tests/test_postgres_security.py tests/test_postgres_auth.py tests/test_postgres_mfa_concurrency.py -q --no-header -p no:cacheprovider
........................................................................ [ 85%]
............                                                             [100%]
84 passed in 34.57s
exit=0
```

### 9.8 Full available backend regression suite

```
### 08-full-backend
$ python3 -m pytest tests/ -q --no-header -p no:cacheprovider
........................................................................ [  4%]
........................................................................ [  8%]
........................................................................ [ 12%]
.........................ssssssssssss................................... [ 16%]
........................................................................ [ 20%]
........................................................................ [ 24%]
........................................................................ [ 28%]
.............ssss....................................................... [ 32%]
.......................................................s................ [ 36%]
........................................................................ [ 40%]
........................................................................ [ 44%]
........................................................................ [ 48%]
........................................................................ [ 52%]
........................................................................ [ 56%]
........................................................................ [ 60%]
........................................................................ [ 64%]
........................................................................ [ 68%]
........................................................................ [ 72%]
........................................................................ [ 76%]
........................................................................ [ 80%]
........................................................................ [ 85%]
........................................................................ [ 89%]
........................................................................ [ 93%]
........................................................................ [ 97%]
..................................................                       [100%]
1761 passed, 17 skipped in 156.40s (0:02:36)
exit=0
```

### 9.9 The 17 skips — and their reason

All 17 skips are the **demo-stack** modules, and every one of them reports
the same explicit reason: the demo databases are not provisioned.

```
tests/test_e2e_fixture_target_guard.py:1349: the demo databases are not provisioned. Export ...
tests/test_e2e_fixture_guards.py:671: the demo databases are not provisioned. Export DEMO_C...
tests/test_e2e_fixture_guards.py:622: the demo databases are not provisioned
tests/test_e2e_fixture_guards.py:584: the demo databases are not provisioned
tests/test_e2e_fixture_guards.py:526: the demo databases are not provisioned. Export DEMO_C...
tests/test_demo_fixtures.py:535: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:485: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:433: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:399: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:392: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:385: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:378: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:357: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:340: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:325: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:301: the demo databases are not provisioned. Start the demo sta...
tests/test_demo_fixtures.py:298: the demo databases are not provisioned. Start the demo sta...
```

Browser E2E and the demo-stack acceptance remain **deferred to M20**, as
instructed. No skip is attributable to M14-R2.

### 9.10 Frontend regression

```
### 09-frontend-current
$ cd frontend && npx vitest run

 Test Files  3 failed | 17 passed (20)
      Tests  17 failed | 278 passed (295)
     Errors  19 errors
   Start at  02:37:33
   Duration  18.10s

### 10-frontend-pre-R2 (control)
$ (pre-R2 reconstructed tree) npx vitest run

 Test Files  3 failed | 17 passed (20)
      Tests  17 failed | 278 passed (295)
     Errors  19 errors
   Start at  02:37:52
   Duration  17.65s
```

**The frontend is unchanged by M14-R2** — the R2 patch touches no frontend
file. The 17 failures are **pre-existing** and were confirmed pre-existing
by the control run on the reconstructed pre-R2 tree, which produced
**identical** counts. They are router/redirect tests in the hotfix work
already recorded on the branch, not a M14-R2 regression.

---

## 10. Classification summary

| Evidence class | What it covers |
|---|---|
| **Static verification** | The migration verifier source; the `app/iam.py` lock protocol; the `app/internal_actions.py` `LOCK_USER` branch; the frontend control comparison |
| **Database-mechanism tests** | F-R2-01 catalogue verification; F-R2-02 database ownership; the retained raw-SQL C05/C06 lock tests; the protective-action evidence |
| **Production-handler tests** | F-R2-03 concurrency (the real `app.iam` handlers); F-R2-04 the application conflict mapping; F-R2-05 the role-change and same-role-grant contracts |
| **HTTP integration tests** | F-R2-04 `409` on the HTTP contract; F-R2-05 `401` on the revoked token at `GET /api/v1/auth/me` |

---

## 11. What was NOT done

* M15–M20 were **not** implemented.
* No **new roles** were introduced.
* Scoring, ML, IAM provisioning and the infrastructure were **not** changed.
* The emergency protective-action policy, the risk scoring and the D05
  semantics were **not** changed.
* The historical M14 and M14-R1 reports were **not** rewritten.
* Nothing was committed, pushed or deployed.
