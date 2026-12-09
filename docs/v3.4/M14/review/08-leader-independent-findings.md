# M14-R2 — 08 — Leader's Independent Findings, Reproduced and Assessed

> **Milestone:** M14-R2 — Independent Review Corrections
> **Date:** 2026-12-08
> **Prepared for:** the Project Leader's final M14 acceptance decision
> **Status of M14 after this review:** **not accepted yet** — five targeted
> findings were corrected and re-verified; one boundary conflict remains an
> **explicit open business decision** (see §7).
> **M15 was NOT started.**

---

## 1. What this document is

This document reproduces the Leader's independent findings F-R2-01 … F-R2-05
in the Leader's own terms, records whether each one was **confirmed** on the
actual working tree, states the correction that was applied, and points at
the source and the evidence.

Nothing here rewrites the historical M14 or M14-R1 reports. Those remain in
place, including the statements that this review found to be inaccurate.

---

## 2. Attributable pre-R2 baseline

The Leader required an attributable pre-R2 baseline **before** any edit.

| Item | Value |
|---|---|
| Baseline captured | **before** the first source edit of M14-R2 |
| Tracked patch | `/tmp/m14r2_baseline/tracked.patch` — 114,702 bytes |
| Staged patch | `/tmp/m14r2_baseline/staged.patch` — 0 bytes (nothing staged) |
| Untracked files captured | **37** |
| Untracked manifest | `/tmp/m14r2_baseline/untracked-manifest.sha256` — 37 SHA-256 lines |
| HEAD at capture | `146354495185456ede844d7d52febe967c38c253` |
| Branch at capture | `fix/admin-account-lock` |

The 37 untracked files are the M14/M14-R1 additions (the `infra/postgres/migrations/`
tree, the `docs/v3.4/` tree, the `tests/test_m14*.py` modules) plus the nine
approved M15 design documents under `docs/v3.4/M15/`, which were captured but
**not modified** by M14-R2.

---

## 3. F-R2-01 — Incorrect migration catalogue verification

### 3.1 The finding, as stated

> The existing Step 3 verifier checks the predicate using LIKE substrings and
> checks the index definition using LIKE `'%user_id%'`. This is insufficient.
> A unique index on `(user_id, role_id)` with the correct privileged-role
> predicate passes those checks but does not enforce mutual exclusivity. A
> predicate with incorrect semantics may also contain all three required role
> strings.

### 3.2 Confirmed on the working tree

**Confirmed.** The pre-R2 Step 3 of
`infra/postgres/migrations/v3.4/001-separation-of-duties.sql` contained:

- three substring checks — `v_predicate NOT LIKE '%SECURITY_ADMIN%'`,
  `'%SOC_ANALYST%'`, `'%SECURITY_MANAGER%'`;
- one substring check — `v_definition NOT LIKE '%user_id%'`.

Neither check established the **number** of key columns, the **identity** of
the key column, the **target relation**, or the **semantics** of the
predicate.

The two escapes were confirmed empirically before the correction was written:

| Candidate index | M14-R1 verifier | Reality |
|---|---|---|
| `UNIQUE (user_id, role_id) WHERE role_id IN (three roles)` | **PASSES** | enforces **nothing** — the pair is unique, so one account may still hold two privileged roles |
| `UNIQUE (user_id) WHERE role_id IN (three) OR role_id = 'USER'` | **PASSES** | admits the base role into the privileged set |

### 3.3 The correction

The Step 3 verifier was rewritten to establish, from PostgreSQL **catalogue
metadata only**:

1. **Exact target relation** — `indrelid` must equal `to_regclass('public.user_roles')`.
2. **Exactly one key column** — `indnkeyatts = 1` **and** `indnatts = 1`
   (no `INCLUDE` columns).
3. **No expression key** — `indexprs IS NULL`.
4. **The key column is exactly `user_id`** — `indkey[0]` resolved through
   `pg_attribute.attname`.
5. **Unique, valid and ready** — `indisunique`, `indisvalid`, `indisready`.
6. **Partial** — `indpred IS NOT NULL`.
7. **Exact predicate semantics** — compared against a **reference index that
   the script itself builds** on a temporary table that is an exact copy of
   `public.user_roles`. PostgreSQL renders the intended expression in its own
   canonical form (`role_id = ANY (ARRAY[...])`), and the actual predicate is
   compared with it after both are parsed into the canonical shape
   `(role_id = ANY (ARRAY[ ... ]))` and their literal sets are compared
   order-insensitively.

A definition that is not recognised is **refused**. The script **never drops
or replaces** an incorrectly defined index — it aborts the transaction and
leaves the index exactly as it found it.

### 3.4 Source reference

| Item | Location |
|---|---|
| Corrected verifier | `infra/postgres/migrations/v3.4/001-separation-of-duties.sql`, Step 3 |
| Step 2 header (updated) | same file, Step 2 comment block |
| Regression tests | `tests/test_m14r2_corrections_postgres.py::TestF01IndexVerification` (13 tests) |

### 3.5 Evidence

`/tmp/m14r2_evidence/02-m14r2-corrections.txt` — **40 passed**.

The nine adversarial variants (non-unique, wrong key column, composite,
wrong semantics, missing condition, additional condition, wrong relation,
expression index, non-partial) were each **refused** with a specific
message, and the canonical index was **accepted**. The accepted index was
then shown to genuinely reject a second privileged role on the same account
(SQLSTATE 23505), while the base `USER` role remained grantable.

---

## 4. F-R2-02 — Unsafe test database ownership

### 4.1 The finding, as stated

> The fixture executes `DROP DATABASE IF EXISTS` before creating a database
> whose name is derived from `POSTGRES_DB` plus a suffix. A suffix and
> disposable-name validation do not establish ownership by the current test
> run.

### 4.2 Confirmed on the working tree

**Confirmed.** The pre-R2 fixture in
`tests/test_m14r1_concurrency_migration_postgres.py` did:

```python
cur.execute(f'DROP DATABASE IF EXISTS "{name}"')   # name = POSTGRES_DB + "_m14r1"
cur.execute(f'CREATE DATABASE "{name}"')
```

and the teardown did the same `DROP DATABASE IF EXISTS` again, with no
ownership proof of any kind.

A second, related defect was also confirmed: the fixture caught **every**
`psycopg.Error` from the `CREATE DATABASE` and reported it as "the role may
not have `CREATEDB`" — misclassifying connection failures, permission
errors and disk errors as an absent capability.

### 4.3 The correction

A new module `tests/owned_postgres.py` implements the ownership rules:

- the database name carries a **random per-run token**
  (`{POSTGRES_DB}_m14r2_{12 hex chars}`), so a collision with a
  pre-existing database is a cryptographic impossibility rather than a
  convention;
- the database is **created** — never dropped-then-created;
- ownership is **recorded** in a marker table inside a dedicated
  `m14r2_ownership` schema and then **verified**;
- the marker lives outside `public` **because several test modules recreate
  the `public` schema from scratch**, which would destroy a marker placed
  there;
- cleanup drops **only** a database that carries this run's marker; a
  database without it is left untouched and the refusal is reported;
- identifiers are **safely quoted** through `quote_identifier()`, which
  rejects anything outside `[A-Za-z0-9_]`;
- the cleanup runs from a `finally` block, so it happens on setup **and**
  test failures;
- the configured database is **never** modified, and the module refuses to
  run when `POSTGRES_DB` names a protected production database;
- the `CREATEDB` prerequisite is **verified** by querying
  `pg_roles.rolcreatedb`; only that verified absence produces a skip, and
  every other failure stays a failure.

### 4.4 Source reference

| Item | Location |
|---|---|
| Ownership helper | `tests/owned_postgres.py` (new) |
| Rewired fixture | `tests/test_m14r1_concurrency_migration_postgres.py` — `owned_db`, `pg_url`, `engine` fixtures |
| Regression tests | `tests/test_m14r2_corrections_postgres.py::TestF02DatabaseOwnership` (6 tests) |

### 4.5 Review of the other M14-specific fixtures

The Leader asked for the other M14 fixtures to be reviewed for the same
pattern. The audit covered every module that touches PostgreSQL:

| Module | `DROP DATABASE` | Pattern found |
|---|---|---|
| `tests/test_m14r1_concurrency_migration_postgres.py` | **2 occurrences** | **the finding — corrected** |
| `tests/test_m14_separation_of_duties_postgres.py` | 0 | `DROP SCHEMA IF EXISTS public CASCADE` on the **configured** database, guarded by `assert_disposable_database` |
| `tests/test_postgres_auth.py` | 0 | same schema-level pattern, guarded |
| `tests/test_postgres_bootstrap.py` | 0 | same schema-level pattern, guarded |
| `tests/test_postgres_mfa_concurrency.py` | 0 | same schema-level pattern, guarded |
| `tests/test_postgres_rbac.py` | 0 | table truncation on the configured database, guarded |
| `tests/test_postgres_security.py` | 0 | guarded |
| `tests/test_postgres_policy_crud.py` | 0 | guarded |
| `tests/test_full_system_e2e.py` | 0 | schema-level, three-database fixtures with their own disposable guard |
| `tests/test_manager_live_integration.py` | 0 | schema-level, three-database fixtures with their own disposable guard |

**No other module drops a database.** The remaining modules recreate a
**schema** inside the **configured, explicitly disposable** database, which
is a materially different operation: it does not remove a database, and the
name under test is asserted to be disposable before it is touched.

### 4.6 Evidence

`/tmp/m14r2_evidence/02-m14r2-corrections.txt` — the pre-existing-database
test creates a database **without** a marker, calls the cleanup, and asserts
that the cleanup returned `NOT DROPPED`, that the database still exists and
that its row is still there.

---

## 5. F-R2-03 — Last Active Admin guard concurrency

### 5.1 The finding, as stated

> The current `_guard_last_active_admin` checks target role membership and
> `target.status` before acquiring the advisory lock. This leaves potentially
> stale eligibility decisions outside the serialized section.

### 5.2 Confirmed on the working tree

**Confirmed.** The pre-R2 guard read `_user_has_role(db, target.id, ...)`
and `target.status` — both from state loaded **before** `_lock_last_admin_guard(db)`
— and only then took the lock and counted.

The count was already serialised by the lock, so the *count* was sound. The
**eligibility decision** was not: it was made from a snapshot that a
concurrent transaction could already have changed.

### 5.3 The correction

One consistent lock protocol now applies to every operation that can change
the active-admin population:

| Operation | Lock | State refresh | Guard |
|---|---|---|---|
| Grant `SECURITY_ADMIN` | taken **first** | under the lock | not needed (the population only grows) |
| Revoke `SECURITY_ADMIN` | taken by the guard **first** | under the lock | yes |
| Lock account | taken **first** | under the lock | yes |
| Unlock account | taken **first** | under the lock | not needed (the population only grows) |
| Disable/suspend account | **not implemented** in this codebase | — | — |

The corrected order is:

1. take the advisory lock (`pg_advisory_xact_lock(0x5E0D0001)`);
2. refresh the authoritative role/status state **under** the lock
   (`db.expire_all()` plus a fresh read of `user_roles` and `users.status`);
3. make the eligibility decision from that fresh state;
4. count the active admins under the same lock;
5. perform the mutation, the session revocation and the audit **inside the
   same transaction**.

The invariant check, the mutation, the session revocation and the audit all
remain inside one transaction, so the whole operation is atomic with respect
to every other guarded operation.

Ordinary `USER` accounts can still be locked — the guard only speaks when
the target really holds `SECURITY_ADMIN` **and** is really active, and both
facts are now read under the lock.

Unrelated **read** operations were **not** serialised.

### 5.4 Source reference

| Item | Location |
|---|---|
| `_refresh_locked_admin_state()` | `app/iam.py` |
| `_count_active_admins()` | `app/iam.py` |
| `_guard_last_active_admin()` | `app/iam.py` |
| `assign_role` | `app/iam.py` |
| `revoke_role` | `app/iam.py` |
| `lock_user` | `app/iam.py` |
| `unlock_user` | `app/iam.py` |

### 5.5 A note on what the advisory lock does and does not guarantee

The lock serialises the guard against **other guarded operations**. It does
**not** make all deadlocks impossible: PostgreSQL's own lock manager can
still detect and abort a genuine deadlock between unrelated resources, and
the advisory lock is one participant in a lock-ordering graph that other
transactions also occupy. What the lock **does** guarantee is that the
read-then-write sequence of the last-active-admin guard is atomic with
respect to every other instance of itself.

### 5.6 Evidence

`/tmp/m14r2_evidence/02-m14r2-corrections.txt` — six production-handler
concurrency scenarios (two concurrent revocations, two concurrent locks, lock
versus revoke, grant versus lock, unlock versus revoke, mixed operations on
different administrators), all driven through the **real `app.iam`
handlers** on **independent connections with overlapping transactions**.

A seventh test, `TestF03DeterministicStaleRead`, targets the F-R2-03 defect
**deterministically** rather than by luck: the test arranges the
interleaving by holding the advisory lock, observing in `pg_stat_activity`
that the worker is blocked on it, changing the account's status, and only
then releasing the lock.

**This test was validated to discriminate**: with the pre-R2 guard
restored, it **fails** with
`409: Cannot remove or lock the last active SECURITY_ADMIN`; with the
correction it **passes**. `time.sleep` is not used as the synchroniser.

---

## 6. F-R2-04 — False-pass test

### 6.1 The finding, as stated

> The existing test creates two different users, grants one privileged role
> to each, and only asserts inside an optional `IntegrityError` handler. It
> can pass without encountering an error.

### 6.2 Confirmed on the working tree

**Confirmed.** The pre-R2
`test_the_application_converts_the_violation_into_a_409_not_a_500` granted
`SOC_ANALYST` to one user and `SECURITY_MANAGER` to a **different** user.
The partial unique index is scoped to `user_id`, so it never fired; no
exception was raised; the `except IntegrityError` block never ran; and the
test passed with **no assertion executed**.

### 6.3 The correction

The test was rewritten in place in
`tests/test_m14r1_concurrency_migration_postgres.py` and its behaviour is
also covered by four new tests in
`tests/test_m14r2_corrections_postgres.py::TestF04ConflictHandling`:

- the constraint is **proved to be installed** first (`indisunique`,
  `indisvalid`, `indisready` read from `pg_index`);
- **both** privileged roles go to the **same** account, so the conflict is
  guaranteed;
- the rejection is asserted with `pytest.raises`, so the test **fails if the
  expected rejection does not occur**;
- the exception is proved to be SQLSTATE `23505` and to be mapped by
  `app.iam._is_unique_violation`;
- the application path is exercised: the real `assign_role` handler answers
  **409** with the Separation-of-Duties detail;
- the **HTTP contract** is exercised separately through the real FastAPI
  route over the real PostgreSQL engine — **HTTP 409** is asserted;
- **no partial role, audit or session change** is committed: the roles, the
  audit-row count and the session state are all asserted unchanged.

The misleading name was removed — the rewritten test keeps the original
name but its docstring now states precisely what it proves, and the new
tests carry names that describe their actual assertions.

### 6.4 Review of the nearby M14-R1 tests for the same false-positive pattern

Every test in the M14-R1 module was reviewed for the pattern *“assertion
inside an optional exception handler”* and for *“two different accounts
where one was intended”*:

| Test | Pattern | Disposition |
|---|---|---|
| `test_the_application_converts_the_violation_into_a_409_not_a_500` | **both** | **corrected** |
| `test_a_failed_grant_writes_no_role_no_session_change_no_audit` | none — uses `pytest.raises` and asserts the state afterwards | sound |
| `TestC01` / `TestC02` | none — both assert the number of winners and losers explicitly | sound |
| `TestC05` / `TestC06` | none — the number of errors is asserted explicitly | sound |
| `TestMig01` … `TestMig11` | none — each asserts a specific migration outcome | sound |

**No other false-positive was found.**

---

## 7. F-R2-05 — Production-path concurrency evidence

### 7.1 The finding, as stated

> Existing C05/C06 tests manually reproduce the locking and mutation algorithm
> using raw SQL. Keep these database-mechanism tests, but do not describe them
> as end-to-end API verification. Add tests invoking the actual application
> handlers or HTTP service paths using genuinely independent overlapping
> PostgreSQL transactions.

### 7.2 Confirmed on the working tree

**Confirmed.** The M14-R1 `TestC05LastActiveAdmin` and
`TestC06ConcurrentLock` issued `SELECT pg_advisory_xact_lock(...)` and
`DELETE FROM user_roles ...` **by hand**. A defect in the shipped handler
would not have been detected by them, because the test contained its own
copy of the algorithm.

### 7.3 The correction

The C05/C06 database-mechanism tests are **kept unchanged** — they are
legitimate evidence about the PostgreSQL mechanisms. They are simply no
longer the only evidence, and they are not described as end-to-end API
verification anywhere in the M14-R2 documents.

A new module `tests/test_m14r2_corrections_postgres.py` adds
**production-handler** and **HTTP integration** evidence:

| Scenario | Evidence class | What it proves |
|---|---|---|
| Two concurrent admin revocations | production-handler | one succeeds, one gets 409, one active admin survives |
| Two concurrent admin locks | production-handler | one succeeds, one gets 409, one active admin survives |
| Lock versus revoke | production-handler | one succeeds, one gets 409 |
| Grant admin versus lock | production-handler | both legitimate; the invariant holds |
| Unlock admin versus revoke | production-handler | the invariant holds |
| Mixed operations on different administrators | production-handler | the invariant holds whatever the interleaving |
| Deterministic stale read | production-handler | the eligibility decision is made **under** the lock |
| C04: role change then use of the old token | production-handler | the real handler revokes the previously valid token |
| C04 over HTTP | HTTP integration | the revoked token is refused with **401** by `/api/v1/auth/me` |
| The same account, two privileged roles | database-mechanism + HTTP | SQLSTATE 23505, then HTTP **409** |

The harness invokes the **real `app.iam` handlers** — `assign_role`,
`revoke_role`, `lock_user`, `unlock_user` — each on its **own connection
and its own transaction**, with the transaction opened **before** the
barrier is released so the transactions genuinely overlap. The production
logic is **not** duplicated inside the tests.

### 7.4 The concurrent same-role grant contract — documented and tested

The Leader asked explicitly to document and test whether the losing
operation of two concurrent **same-role** grants returns a conflict or an
idempotent no-op, and to preserve the established contract unless a
correction is required.

**The established contract is a CONFLICT (HTTP 409), and it was preserved.**
The reasoning, now asserted by two tests:

- The **sequential** repeat is an idempotent no-op (RBAC-09): the handler
  sees the role already held and returns early — no duplicate row, no
  session revocation, **no audit record**
  (`test_a_sequential_repeat_grant_is_an_idempotent_no_op`).
- The **concurrent** case is different: both handlers read the account's
  roles before either has committed, so both see an account that does not
  yet hold the role, and both proceed to the `INSERT`. The pre-existing
  `uq_user_role (user_id, role_id)` uniqueness constraint rejects the
  loser with SQLSTATE `23505`, and `app.iam._is_unique_violation` maps that
  onto the same controlled **409** the Separation-of-Duties conflict
  produces — a business conflict, never a 500
  (`test_concurrent_same_role_grants_produce_a_conflict`).

The resulting **state** is identical to the sequential no-op — exactly one
row — but the loser is **told** so. That is the safer contract for a client
that cannot distinguish “already granted” from “granted by the other
administrator”, and it required no correction.

---

## 8. The protective-action boundary — reported separately

The Leader asked for a **report**, not a policy change. The full report is
in `09-targeted-corrections.md` §6; the summary is:

| Question | Answer |
|---|---|
| Does the working tree still have the v3.3 `LOCK_USER` behaviour? | **Yes.** `app/internal_actions.py` is byte-identical to the v3.3 baseline — M14 did not touch it. |
| Can automatic or SOC-requested protective actions affect privileged accounts? | **Yes.** The endpoint resolves the target by id and never inspects the target's roles. |
| Can they bypass the IAM last-active-admin invariant? | **Yes.** Empirically confirmed: locking the last active `SECURITY_ADMIN` leaves **zero** active admins. |
| What are the intended business semantics? | Detection owns the alert; Core owns enforcement. The `RISK_ACTION_MAP` maps only `high` → `REQUIRE_MFA` and `critical` → `REVOKE_SESSIONS` — **never** `LOCK_USER`. `LOCK_USER` is reachable only through an explicit SOC request on an alert. |
| What are the minimum safe correction options? | Three options are presented in `09-targeted-corrections.md` §6.4. **None was applied.** |
| Is a business decision required? | **Yes — this is an OPEN DECISION** for the Leader. |

---

## 9. Summary table

| Finding | Confirmed | Corrected | Verdict | Evidence |
|---|---|---|---|---|
| F-R2-01 | yes | yes | **PASS** | 13 tests |
| F-R2-02 | yes | yes | **PASS** | 6 tests |
| F-R2-03 | yes | yes | **PASS** | 7 tests (one validated to discriminate) |
| F-R2-04 | yes | yes | **PASS** | 5 tests (1 rewritten in place + 4 new) |
| F-R2-05 | yes | yes | **PASS** | 10 tests |
| Protective-action boundary | yes | **no — report only** | **BLOCKED on a business decision** | 4 tests documenting current behaviour |

---

## 10. What was NOT done

- M15 was **not** started; the M15 implementation gate remains **CLOSED**.
- M15–M20 were **not** implemented.
- No new roles were introduced; no scoring, ML or risk model was changed.
- IAM provisioning was **not** redesigned.
- No new infrastructure was introduced.
- Nothing was committed, pushed or deployed.
- The emergency protective-action policy, the risk scoring and the D05
  semantics were **not** changed.
- The historical M14 and M14-R1 reports were **not** rewritten.
