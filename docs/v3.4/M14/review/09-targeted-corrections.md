# M14-R2 — 09 — Targeted Corrections: What Was Changed and Why

> **Milestone:** M14-R2 — Independent Review Corrections
> **Date:** 2026-12-08
> **Prepared for:** the Project Leader's final M14 acceptance decision
> **Status:** five targeted findings corrected and re-verified; one
> protective-action boundary conflict reported as an **open business
> decision** and deliberately **not** changed.
> **M15 was NOT started.**

---

## 1. Scope discipline

M14-R2 was a **correction** milestone, not an audit milestone. The Leader
said: *"Implement only the corrections specified below… Do not repeat the
entire M14 audit."*

Accordingly this document records **only** what changed, why, and where. The
audit-level material stays in the M14 and M14-R1 reports, which were **not**
rewritten.

**Preserved, unchanged:**

- every user change that predates M14;
- the whole of M14 and M14-R1;
- the nine approved M15 design documents under `docs/v3.4/M15/`;
- the historical M14/M14-R1 review reports `01`–`07`.

**Not done, deliberately:**

- M15–M20 were not implemented; the M15 gate remains **CLOSED**.
- No new roles, no scoring change, no ML change, no IAM provisioning
  redesign, no new infrastructure.
- Nothing was committed, pushed or deployed.

---

## 2. The attributable pre-R2 baseline

Captured **before** the first source edit, as required.

| Artefact | Path | Size |
|---|---|---|
| Tracked patch | `/tmp/m14r2_baseline/tracked.patch` | 114,702 bytes |
| Staged patch | `/tmp/m14r2_baseline/staged.patch` | 0 bytes |
| Untracked tree | `/tmp/m14r2_baseline/untracked/` | 37 files |
| Untracked manifest | `/tmp/m14r2_baseline/untracked-manifest.sha256` | 37 SHA-256 lines |

The baseline patch is the `git diff HEAD` against
`146354495185456ede844d7d52febe967c38c253` on branch
`fix/admin-account-lock`. The untracked manifest pins every file that was
present but uncommitted, so the M14-R2 contribution can be separated from
everything that preceded it.

---

## 3. F-R2-01 — the migration catalogue verifier

### 3.1 Why the old verifier was wrong

The old Step 3 asked two questions with substring matching:

```sql
IF v_predicate IS NULL
   OR v_predicate NOT LIKE '%SECURITY_ADMIN%'
   OR v_predicate NOT LIKE '%SOC_ANALYST%'
   OR v_predicate NOT LIKE '%SECURITY_MANAGER%' THEN ... END IF;

IF v_definition NOT LIKE '%user_id%' THEN ... END IF;
```

Neither question is the right one. The verifier needed to establish that
the index **is** the intended index, not that it *mentions* the intended
words.

### 3.2 What the new verifier establishes

| # | Property | Catalogue source |
|---|---|---|
| 1 | The relation is exactly `public.user_roles` | `indrelid` vs `to_regclass('public.user_roles')` |
| 2 | Exactly one key column | `indnkeyatts = 1` |
| 3 | No additional (INCLUDE) columns | `indnatts = 1` |
| 4 | The key is a plain column, not an expression | `indexprs IS NULL` |
| 5 | The key column is exactly `user_id` | `indkey[0]` → `pg_attribute.attname` |
| 6 | The index is unique | `indisunique` |
| 7 | The index is valid | `indisvalid` |
| 8 | The index is ready | `indisready` |
| 9 | The index is partial | `indpred IS NOT NULL` |
| 10 | The predicate has exactly the intended semantics | canonical comparison, §3.3 |

### 3.3 The canonical predicate comparison

Comparing the predicate by substring is impossible to do correctly, because
PostgreSQL renders the *same* logical expression in different textual
forms depending on how it was written:

```sql
-- written as IN:            rendered by PostgreSQL as:
role_id IN ('A','B','C')   →  (role_id = ANY (ARRAY['A'::text, 'B'::text, 'C'::text]))
```

The verifier therefore **builds the intended index itself** and compares
against PostgreSQL's own rendering of it:

```sql
EXECUTE 'DROP TABLE IF EXISTS pg_temp._m14_sod_pred_ref';
EXECUTE 'CREATE TEMP TABLE _m14_sod_pred_ref (LIKE public.user_roles) ON COMMIT DROP';
EXECUTE 'CREATE UNIQUE INDEX _m14_sod_pred_ref_idx ON _m14_sod_pred_ref (user_id) '
        'WHERE role_id IN (''SECURITY_ADMIN'',''SOC_ANALYST'',''SECURITY_MANAGER'')';
```

The reference table is an exact copy of `public.user_roles`, so PostgreSQL
renders the intended expression identically. The actual predicate and the
reference predicate are then **both parsed** with

```sql
regexp_match(pred, '^\(role_id = ANY \(ARRAY\[([^]]*)\]\)\)$')
```

which requires the **exact** expression shape. The capture group cannot
contain a `]`, so a predicate that merely *contains* the intended shape
plus an extra condition cannot match. The matched literals are then
compared as an **order-insensitive set**, and the bare role identifiers are
compared against the expected set.

The result:

| Predicate | Shape match | Set match | Outcome |
|---|---|---|---|
| `IN (three roles)` | yes | yes | **accepted** |
| `= ANY (ARRAY[...])` | yes | yes | **accepted** (identical semantics) |
| `IN (three roles) OR role_id = 'USER'` | **no** | — | **refused** |
| `IN (two roles)` | yes | **no** | **refused** |
| `IN (three) AND user_id IS NOT NULL` | **no** | — | **refused** |
| reversed literal order | yes | yes | **accepted** (identical semantics) |

### 3.4 Conservative refusal

Any definition that is not recognised is **refused** with an actionable
message. The script **never** drops or replaces an incorrectly defined
index: the transaction aborts, and the index is left exactly as it was
found. The pre-flight aborts the same way — the database is never left in
a half-migrated state.

### 3.5 Files

| File | Change |
|---|---|
| `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` | Step 3 rewritten; Step 2 header updated to describe the new guarantees |
| `tests/test_m14r2_corrections_postgres.py` | new — `TestF01IndexVerification`, 13 tests |

---

## 4. F-R2-02 — the disposable-database ownership

### 4.1 The rule set implemented

`tests/owned_postgres.py` is a small, self-contained module:

| Rule | Implementation |
|---|---|
| Verify the authorised test environment | `PROTECTED_DATABASE_NAMES` + `missing_env_vars()`; refuses a protected `POSTGRES_DB` |
| Unique per-run name | `secrets.token_hex(6)` → `{POSTGRES_DB}_m14r2_{token}` |
| Create without dropping a pre-existing database | `CREATE DATABASE` only; if the name already exists it **raises** rather than dropping |
| Record and verify ownership | marker table in the `m14r2_ownership` schema, written then re-read and verified |
| Clean up only demonstrably owned databases | `drop_owned_database()` re-checks the marker before dropping; otherwise it returns `NOT DROPPED` and leaves it alone |
| Safely quote SQL identifiers | `quote_identifier()` — character-class validation plus quote doubling |
| Clean up on setup **and** test failures | the fixture's `finally` block |
| Never modify the configured database | the owned database is always a **different** database |
| Never connect to production for destructive tests | protected-name refusal + disposable-name assertion |

### 4.2 Why the marker lives outside `public`

Several test modules — including the one that owns this fixture — recreate
the `public` schema from scratch between tests:

```python
conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
```

A marker placed in `public` would be destroyed by that statement, and the
cleanup step would then be unable to prove ownership and would leave the
database behind. The marker therefore lives in its own
`m14r2_ownership` schema, which no module touches.

### 4.3 The missing-prerequisite rule

The old fixture caught **every** `psycopg.Error` and reported it as “the
role may not have `CREATEDB`”. The new code **verifies** the prerequisite:

```python
def _has_createdb_privilege(admin_dsn: str) -> bool:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT rolcreatedb OR rolsuper FROM pg_roles "
                "WHERE rolname = current_user"
            )
            row = cur.fetchone()
    return bool(row and row[0])
```

Only a **verified** absence produces a skip. A connection refusal, a
permission error on a different object or a disk error propagates as a
**failure**, so it stays visible.

### 4.4 Files

| File | Change |
|---|---|
| `tests/owned_postgres.py` | **new** — the ownership module |
| `tests/test_m14r1_concurrency_migration_postgres.py` | the fixture rewired: `owned_db` / `pg_url` / `engine`; the `DROP DATABASE` statements are **gone** |
| `tests/test_m14r2_corrections_postgres.py` | new — `TestF02DatabaseOwnership`, 6 tests |

---

## 5. F-R2-03 — the last-active-admin lock protocol

### 5.1 The corrected order

The old guard:

```python
if role_id != "SECURITY_ADMIN": return
if not _user_has_role(db, target.id, "SECURITY_ADMIN"): return   # stale read
if target.status != "active": return                             # stale read
_lock_last_admin_guard(db)                                        # lock comes LAST
```

The new guard:

```python
if role_id != "SECURITY_ADMIN": return
_lock_last_admin_guard(db)                                        # lock comes FIRST
state = _refresh_locked_admin_state(db, [target.id]).get(target.id)
if state is None: return
if not state["is_admin"]: return                                  # fresh read
if state["status"] != "active": return                           # fresh read
if _count_active_admins(db) <= 1: raise HTTPException(409, ...)
```

### 5.2 The state refresh

```python
def _refresh_locked_admin_state(db, user_ids) -> dict:
    ids = [uid for uid in dict.fromkeys(user_ids) if uid is not None]
    if not ids:
        return {}
    # Expire the identity-map copies so the reads below are real reads
    # against the database rather than the stale cached attributes.
    for model in (User, UserRole):
        db.expire_all()
    ...
```

`db.expire_all()` is what makes the refresh real: SQLAlchemy's identity map
keeps the loaded instance and does **not** refresh it when a row lock is
taken, unless the ORM is told to. The helper then reads the roles and the
statuses fresh and returns them as a plain mapping.

### 5.3 One protocol, every mutator

| Operation | Lock taken | Refresh | Guard |
|---|---|---|---|
| `assign_role` (`SECURITY_ADMIN`) | yes, **first** | yes | — |
| `revoke_role` (`SECURITY_ADMIN`) | yes, by the guard, **first** | yes | yes |
| `lock_user` | yes, **first** | yes | yes |
| `unlock_user` | yes, **first** | yes | — |
| disable / suspend | **not implemented in this codebase** | — | — |

`lock_user` passes `lock_already_held=True` to the guard, because it has
already taken the lock itself — `pg_advisory_xact_lock` is re-entrant
within one transaction, and the state is still re-read under the lock.

The invariant check, the mutation, the session revocation and the audit all
remain inside **one** transaction.

### 5.4 What was deliberately NOT serialised

Unrelated **read** operations — `list_users`, `get_audit_logs`, the
read-only parts of `_user_item` — take no lock. The Leader said *"Do not
unnecessarily serialize unrelated read operations"*, and the corrected
guard does not.

### 5.5 A limit on the claim

The Leader said *"Do not claim that advisory locks make all deadlocks
impossible."* This milestone makes **no such claim**. The lock serialises
the guard against other guarded operations; PostgreSQL's own lock manager
can still detect and abort a genuine deadlock between unrelated resources.

### 5.6 Files

| File | Change |
|---|---|
| `app/iam.py` | `_refresh_locked_admin_state()`, `_count_active_admins()`, the rewritten guard, and the four handlers |
| `tests/test_m14r2_corrections_postgres.py` | new — `TestF03ProductionConcurrency` (6) and `TestF03DeterministicStaleRead` (1) |

---

## 6. The protective-action boundary — REPORTED, NOT CHANGED

> *"Do not independently change the authorized emergency protective-action
> policy, risk scoring, or D05 semantics. If a business decision is
> necessary, report it explicitly as an open decision."*

Nothing in this section was changed. It is a report.

### 6.1 Actual source references

| Fact | Reference |
|---|---|
| The `LOCK_USER` branch writes the status directly | `app/internal_actions.py`, lines 185–192: `elif action == "LOCK_USER": already_applied = user.status == "locked"; if not already_applied: user.status = "locked"; user.locked_at = _now_utc()` |
| The endpoint resolves the target by id only | `app/internal_actions.py`, `apply_action()`: `user = db.query(User).filter(User.id == payload.target_user_id).first()` |
| The endpoint never inspects the target's roles | `app/internal_actions.py` — no role query in the whole function |
| The endpoint never calls the guard | `app/internal_actions.py` — no reference to `_guard_last_active_admin` |
| The endpoint never takes the advisory lock | `app/internal_actions.py` — no reference to `_LAST_ADMIN_LOCK_KEY` |
| The endpoint is protected by the shared secret only | `app/internal_actions.py`: `verify_internal_secret(x_internal_secret)` |
| The file is byte-identical to the v3.3 baseline | `diff <(git show HEAD:app/internal_actions.py) app/internal_actions.py` → **identical**; M14 did not touch it |
| The SOC path | `app/alerts.py`, `request_security_action()` → `internal_client.enforce_action_in_core_detailed(action.value, ...)` |
| The automatic path | `app/detection.py`, `RISK_ACTION_MAP` = `{"high": "REQUIRE_MFA", "critical": "REVOKE_SESSIONS"}` — **`LOCK_USER` is not in it** |

### 6.2 Which writers can change an account status

| Writer | Endpoint / trigger | Guarded? | Can reach zero active admins? |
|---|---|---|---|
| `app/iam.py` `lock_user` | `POST /api/v1/admin/users/{id}/lock` | **yes** | no |
| `app/iam.py` `unlock_user` | `DELETE /api/v1/admin/users/{id}/lock` | no (population grows) | no |
| `app/internal_actions.py` `LOCK_USER` | `POST /api/v1/internal/actions` | **no** | **yes** |
| `app/auth.py` | failed-login handling | n/a — it only *reads* `user.status` | no |
| disable / suspend | **not implemented** in this codebase | — | — |

### 6.3 Can the protective actions affect privileged accounts, and bypass the invariant?

**Yes to both.** Confirmed empirically, not merely by reading the code: with
exactly one active `SECURITY_ADMIN`, the `LOCK_USER` branch's write leaves
**zero** active admins. The test
`TestProtectiveActionBoundary::test_the_lock_user_branch_can_leave_zero_active_admins`
asserts this current behaviour.

The path is reachable in two ways:

- **SOC-requested** — `app/alerts.py::request_security_action` accepts
  `SecurityAction.LOCK_USER` and forwards it to Core. A `SOC_ANALYST` may
  therefore request the lock of an account that happens to be the last
  active administrator.
- **Automatic** — the *automatic* path does **not** reach `LOCK_USER`
  (`RISK_ACTION_MAP` maps only to `REQUIRE_MFA` and `REVOKE_SESSIONS`), so
  the automatic path cannot itself lock an administrator. The
  "automatic" risk therefore comes from the *internal endpoint* being
  callable by anything holding the shared secret, and from the SOC path.

### 6.4 Existing intended business semantics

The design intent is visible in the code and is **not** contradicted:

- Detection owns the **alert and its timeline**; Core owns the
  **enforcement, the audit trail and the idempotency bookkeeping**
  (`app/alerts.py::request_security_action` docstring, and
  `docs/assignments/CONTRACT_CORE_DETECTION.md` §C).
- The automatic path deliberately prefers **reversible** actions over
  locking (`app/detection.py` comment on `RISK_ACTION_MAP`): *"a false
  positive from the ML model would otherwise lock out a legitimate user,
  whereas revocation is cheap and reversible — they simply sign in again
  and pass MFA."* This is exactly the reasoning that argues against an
  automatic lock, and it is why `LOCK_USER` is absent from the map.
- `LOCK_USER` is reserved for an **explicit human decision** by a SOC
  analyst, on a specific alert, with an audit record.
- The action is **idempotent** and every application is **audited**
  (`protective_action:{action}` in `audit_logs`).

The gap is therefore precise: the **emergency** path is **deliberately**
able to lock a privileged account — that is its purpose — but it does not
consult the invariant that the IAM path enforces. Nothing in the codebase
says the emergency path *should* consult it; nothing says it *should not*.

### 6.5 Minimum safe correction options — for the Leader to decide

**None of these was applied.** They are ordered from least to most
invasive.

| Option | Change | Effect | Cost / risk |
|---|---|---|---|
| **A — report only** | Nothing | The gap remains | The last administrator can be locked out by a protective action, requiring an out-of-band recovery |
| **B — refuse only when the target is the last active admin** | `internal_actions.py` takes the advisory lock and refuses the `LOCK_USER` of the last active `SECURITY_ADMIN` (409 to the caller) | The invariant holds; the emergency path stays reversible for every other account | The emergency path can no longer lock a deployment's only administrator — a **deliberate** loss of emergency capability |
| **C — refuse, but allow a privileged override** | as B, plus an explicit, audited override field on the request | The invariant holds by default; a human can still break it deliberately | New API surface, new audit semantics, new decision for the Leader |

**Option B is the minimum safe correction**, because it is the only one
that requires no change to the emergency policy itself — it adds a
pre-condition to it. But it **is** a change to the authorized emergency
protective-action policy, which this milestone is explicitly not permitted
to make.

### 6.6 The open decision

> **OPEN DECISION (for the Project Leader).**
>
> Should the emergency protective-action path (`POST /api/v1/internal/actions`
> with `LOCK_USER`) refuse to lock the **last active `SECURITY_ADMIN`**,
> mirroring the IAM guard?
>
> * If **yes** → apply Option B, or Option C if a deliberate override is
>   wanted. The IAM guard's lock and refresh helpers would be reused; the
>   change is confined to `app/internal_actions.py`.
> * If **no** → the gap is accepted and must be documented as an accepted
>   risk, together with the recovery procedure for a deployment whose last
>   administrator was locked by a protective action.
>
> **This milestone does not decide it, and the current behaviour is
> unchanged.** The evidence in §6.3 stands until the decision is taken.

### 6.7 A note on the two protections that *are* already in place

Two things already limit the blast radius, and they should be part of the
decision:

1. The internal endpoint requires the **`X-Internal-Secret`**, so it is not
   reachable by an ordinary user or by a SOC analyst's browser session — the
   SOC path reaches it through Core's own service-to-service call.
2. The internal endpoint writes a **`protective_action:{action}`** audit row,
   so a lock of a privileged account is **visible after the fact**.

Neither is a substitute for the invariant, but both mean the gap is an
**audit-and-recover** problem rather than a silent one.

---

## 7. F-R2-04 — the false-pass test

### 7.1 What was wrong

The old test granted one privileged role to one user and a second
privileged role to a **different** user. The partial unique index is
scoped to `user_id`, so it never fired; the assertion lived inside an
optional `except IntegrityError` block that never executed; the test
passed with **no assertion run**.

### 7.2 What it is now

The test in `tests/test_m14r1_concurrency_migration_postgres.py` was
rewritten in place. It now:

1. applies the migration and **proves the constraint is installed**
   (`indisunique`, `indisvalid`, `indisready` read from `pg_index`);
2. grants the **first** privileged role to an account;
3. attempts the **second** privileged role on the **same** account inside
   `pytest.raises(IntegrityError)` — so the test **fails if the expected
   rejection does not occur**;
4. asserts the exception really is SQLSTATE `23505` **and** that
   `app.iam._is_unique_violation` recognises it — the exact predicate the
   application maps onto 409;
5. asserts that **nothing was committed**: the roles are exactly
   `["SOC_ANALYST", "USER"]`.

Four new tests in `tests/test_m14r2_corrections_postgres.py::TestF04ConflictHandling`
cover the parts the old test never reached:

| Test | Proves |
|---|---|
| `test_the_constraint_is_installed_before_the_conflict_is_attempted` | the precondition — the index exists and is valid/ready/single-column |
| `test_the_conflict_targets_the_same_account` | the conflict is real: the same account, both privileged roles, SQLSTATE 23505, no partial state |
| `test_the_application_maps_the_violation_onto_409_not_500` | the **application path**: the real `assign_role` handler answers 409 with the Separation-of-Duties detail, and commits no role and no audit row |
| `test_the_http_contract_answers_409` | the **HTTP contract**: the real FastAPI route over the real PostgreSQL engine answers **409**, not 500 |

The misleading original name was **removed**; the corrected tests carry
names that describe what they actually assert.

### 7.3 Review of the nearby M14-R1 tests

Every test in the M14-R1 module was reviewed for the same false-positive
pattern — *“assertion inside an optional exception handler”* and *“two
different accounts where one was intended”*. The result is in
`08-leader-independent-findings.md` §6.4: the one false-pass test was
corrected, and **no other** instance was found.

---

## 8. F-R2-05 — the production-path evidence

### 8.1 What was kept

The M14-R1 `TestC05LastActiveAdmin` and `TestC06ConcurrentLock` are
**kept unchanged**. They are legitimate **database-mechanism** evidence
about the PostgreSQL advisory lock and the partial unique index. They are
simply no longer described as end-to-end API verification.

### 8.2 What was added

`tests/test_m14r2_corrections_postgres.py` adds production-handler and HTTP
evidence. The harness:

- invokes the **real** `app.iam` handlers — `assign_role`, `revoke_role`,
  `lock_user`, `unlock_user`;
- gives each worker its **own connection** and its **own transaction**;
- opens the transaction **before** the barrier is released, so the
  transactions genuinely **overlap**;
- uses a `threading.Barrier` for synchronisation and **`pg_stat_activity`**
  for the deterministic case — **no `time.sleep` as the sole
  synchroniser**;
- **does not duplicate the production logic** inside the tests.

| Test | Class | Proves |
|---|---|---|
| `test_two_concurrent_admin_revocations_leave_one_active_admin` | production-handler | one succeeds, one gets 409, exactly one active admin survives |
| `test_two_concurrent_admin_locks_leave_one_active_admin` | production-handler | one succeeds, one gets 409, exactly one active admin survives |
| `test_lock_versus_revoke_leave_one_active_admin` | production-handler | one succeeds, one gets 409 |
| `test_grant_admin_versus_lock_leaves_a_consistent_population` | production-handler | both legitimate; the invariant holds; no partial role state |
| `test_unlock_admin_versus_revoke_leaves_one_active_admin` | production-handler | the invariant holds |
| `test_mixed_operations_on_different_admins_keep_the_invariant` | production-handler | the invariant holds whatever the interleaving |
| `test_a_role_revoked_after_the_eligibility_read_is_not_refused` | production-handler | **the F-R2-03 defect itself**, deterministically |
| `test_a_role_change_revokes_the_previously_valid_token` | production-handler | C04 on the production path: the real handler revokes the previously valid token |
| `test_the_revoked_token_is_rejected_by_the_authentication_path` | HTTP integration | the revoked token is refused with **401** by `/api/v1/auth/me` |
| `test_a_sequential_repeat_grant_is_an_idempotent_no_op` | production-handler | the sequential contract: no duplicate row, **no audit record** |
| `test_concurrent_same_role_grants_produce_a_conflict` | production-handler | the concurrent contract: one succeeds, one gets 409, exactly one row |
| `test_concurrent_conflicting_grants_produce_exactly_one_row` | production-handler | one succeeds, one gets 409, exactly one privileged role |

### 8.3 The scenario shape, and why it is what it is

The guard counts **active** accounts that hold `SECURITY_ADMIN`. A separate
“caller” administrator would count towards that population and make the
race unreachable. The realistic race is therefore **two administrators,
each acting on the other** — each worker is simultaneously a caller (it
needs the role to be authorised) and a target. With exactly two active
admins, both concurrent removals are individually legitimate — the first
one leaves one admin — so the **second** must observe the first one's
commit and refuse. That is precisely what the advisory lock plus the fresh
read under it guarantees.

### 8.4 The same-role grant contract

See `08-leader-independent-findings.md` §7.4. **Summary:** the established
contract is a **conflict (409)** for the concurrent case and an
**idempotent no-op** for the sequential case; it was preserved unchanged
and is now documented by two tests.

---

## 9. The complete change set of M14-R2

| File | Kind | Change |
|---|---|---|
| `app/iam.py` | modified | the guard's lock protocol, the state refresh, the four handlers |
| `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` | modified | the Step 3 catalogue verifier, the Step 2 header |
| `tests/owned_postgres.py` | **new** | the disposable-database ownership module |
| `tests/test_m14r2_corrections_postgres.py` | **new** | 40 tests: F-R2-01 … F-R2-05 and the protective-action boundary |
| `tests/test_m14r1_concurrency_migration_postgres.py` | modified | the fixture rewired; the false-pass test rewritten |
| `docs/v3.4/M14/review/08-leader-independent-findings.md` | **new** | this milestone's findings |
| `docs/v3.4/M14/review/09-targeted-corrections.md` | **new** | this document |
| `docs/v3.4/M14/review/10-r2-test-evidence.md` | **new** | the raw evidence |

**No other file was modified by M14-R2.** The M15 design documents, the
M14 documents and the M14-R1 review reports are byte-identical to the
pre-R2 baseline.
