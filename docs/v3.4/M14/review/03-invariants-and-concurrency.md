# M14-R1 — 03 — Separation-of-Duties Invariants and Concurrency Verification

> **Milestone:** M14-R1 — Leader Review, Verification and Acceptance Gate
> **Date:** 2026-12-08
> **Scope:** Task C (invariants) + Task D (concurrency C01–C06)
> **Environment:** isolated PostgreSQL 16 container on `127.0.0.1:55440`,
> database `sentinel_r1_test`, schema `sentinel_core` recreated per test.
> **Verdict:** **PASS** — all seven requested invariants hold; two defects
> were found during M14-R1 and corrected (C05/C06 TOCTOU race, MIG11
> catalogue hole). See §4 and §6.

---

## 1. The seven invariants, one by one

| # | Invariant | Where it is enforced | Level | Verdict |
|---|---|---|---|---|
| I-1 | Every account created through a supported flow receives `USER` | `app/auth.py:351-361` | Application | **PASS** |
| I-2 | `USER` cannot be removed through any role-management endpoint | `app/iam.py:366-368` | Application | **PASS** |
| I-3 | At most one privileged role per account | `app/iam.py:322-327` + partial unique index | Application **and** Database | **PASS** |
| I-4 | Self-grant of a privileged role is rejected | `app/iam.py:301-310` | Application | **PASS** |
| I-5 | No-op grants do not duplicate roles or revoke sessions | `app/iam.py:314-317` | Application | **PASS** |
| I-6 | Actual role changes revoke existing sessions | `app/iam.py:337` (`_revoke_sessions`) | Application | **PASS** |
| I-7 | A DB constraint failure leaves no partial state and no 500 | `app/iam.py:328-341` | Application | **PASS** |

### 1.1 I-1 — the base role

Every account-creation path in the repository was enumerated:

| Path | Source | Base role |
|---|---|---|
| Public registration | `app/auth.py:349-361` | `UserRole(user_id=..., role_id="USER")` inserted in the same transaction as the `User` row |
| IAM administration | `app/iam.py` — there is **no** user-creation endpoint; accounts are created by registration only | n/a |
| Bootstrap / seed | `scripts/ci_seed_frontend_users.py:60-81`, `scripts/demo_seed_demo.py:200-251`, `scripts/entdemo_seed.py:216-342` | every seeded account carries `"USER"` in its role tuple; `entdemo_seed.py:438` seeds all four roles |

**Finding.** Every supported flow assigns `USER`. The invariant is
enforced **only at the application level**. The database has **no**
constraint that guarantees it.

> **Explicit statement (per the Leader's instruction).** The partial unique
> index `uq_user_roles_single_privileged` enforces **only** "at most one
> privileged role per account". It says **nothing** about the presence of
> the `USER` base role. A row inserted directly into `user_roles` (or an
> account whose `USER` row is deleted by a direct SQL statement) would
> violate I-1 with no database-level objection.

This is reported, not silently fixed — see §6.

### 1.2 I-2 — the base role cannot be removed

```355:370:app/iam.py
@router.delete("/users/{user_id}/roles/{role_id}", response_model=UserItem)
async def revoke_role(
    user_id: UUID,
    role_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN")),
    db=Depends(get_core_db),
) -> UserItem:
    if role_id == BASE_ROLE:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The USER base role cannot be removed")
```

The refusal is the **first** statement of the handler, before the target
is even loaded — so it cannot be reached with a malformed path, and it
applies regardless of the target's state. `BASE_ROLE` is `"USER"`
(`app/authz.py:50`). The only other role-removal route family is
`POST/DELETE /admin/users/{id}/lock`, which changes `status` and never
touches `user_roles`.

**Verdict: PASS.** Verified by `tests/test_m14_rbac.py::TestRbac10BaseRoleIsRetained`
and `tests/test_m14r1_concurrency_migration_postgres.py` (MIG05, MIG06).

### 1.3 I-3 — at most one privileged role

**Application level.** `app/iam.py:322-327` — if the target already holds
any privileged role and the requested role is privileged, the endpoint
raises the controlled **409** via `raise_sod_conflict`
(`app/authz.py:244-253`).

**Database level.** `infra/postgres/migrations/v3.4/001-separation-of-duties.sql`
creates:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_roles_single_privileged
    ON user_roles (user_id)
    WHERE role_id IN ('SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER');
```

The index is **partial** — it covers only the three privileged role
identifiers, so it does not interfere with the base role `USER` nor with
the pre-existing `(user_id, role_id)` uniqueness `uq_user_role`.

**Both levels are present, and the database level is the race-free
backstop.** The application check alone would be a TOCTOU read-then-write;
the index makes the invariant hold under concurrency (§3, C01).

### 1.4 I-4 — self-grant is rejected

```301:310:app/iam.py
    if is_privileged_role(role_id) and target.id == ctx.user.id:
        raise HTTPException(
            status_code=403,
            detail=(
                "An administrator cannot grant a privileged role to their own "
                "account. Separation of Duties requires another administrator "
                "to make the grant."
            ),
        )
```

The check runs **before** the conflict check, so an administrator who
grants a second privileged role to *themselves* receives 403 (an
unauthorised operation), not 409 (a state conflict). This matches
decision I-03 in the M14 open-findings document.

The identity compared is `ctx.user.id` — the **server-side** authenticated
principal, never anything from the request body.

### 1.5 I-5 — no-op grants

```314:317:app/iam.py
    if role_id in before:
        return _user_item(db, target)
```

The early return happens **before** the `UserRole` insert, **before**
`_revoke_sessions` and **before** `_audit`. A repeated grant therefore
produces: no duplicate row, no session revocation, no audit entry, HTTP 200.

Verified by `tests/test_m14_rbac.py::TestRbac09SessionRevocation` (the
no-op half) and by C02 below.

### 1.6 I-6 — actual role changes revoke sessions

`app/iam.py:337` — `revoked = _revoke_sessions(db, target.id)` runs only
on the path that actually inserts a role row, and the count is written
into the audit entry's `after_state`.

Note the asymmetry, which is intentional: **grant** revokes the target's
sessions; **revoke** (`app/iam.py:379`) also revokes. A no-op does
neither.

### 1.7 I-7 — constraint failures produce no partial state and no 500

```328:341:app/iam.py
    try:
        db.flush()
    except Exception as exc:  # noqa: BLE001 - the DB raised a constraint error
        db.rollback()
        if _is_unique_violation(exc):
            current = privileged_roles_of(_roles(db, target.id))
            raise_sod_conflict(current, role_id)
        raise
```

`_is_unique_violation` (`app/iam.py:157-186`) detects the PostgreSQL
unique violation by SQLSTATE `23505` (reading `pgcode` or
`diag.sqlstate`, driver-dependent), with the index name as a
last-resort discriminator. A unique violation is translated into the
**same 409** the application-level check produces. Any other exception is
re-raised unchanged — it is a genuine internal error and must not be
disguised.

The `db.rollback()` before the re-read is essential: after a failed
`flush()` the session's transaction is aborted, and re-reading through the
same session would otherwise raise `InFailedSqlTransaction`. The
rollback discards the failed insert, so **no partial state survives**.

---

## 2. Application vs database vs migration pre-flight

The Leader asked for these three levels to be distinguished explicitly.

| Level | Mechanism | Enforces | Does **not** enforce |
|---|---|---|---|
| **Application** | `app/iam.py` checks, `app/authz.py` helpers | I-1 … I-7 in the normal request path, with actionable 403/409/422 answers | The invariant under a concurrent race (read-then-write) |
| **Database** | partial unique index `uq_user_roles_single_privileged` | I-3 **at most one privileged role**, atomically, under any writer | I-1 (presence of `USER`), I-2 (removal of `USER`), I-4, I-5, I-6 |
| **Migration pre-flight** | `001-separation-of-duties.sql` Step 1 | that the **existing data** is compatible before the index is created | anything at runtime; it runs once, at upgrade time |

> The pre-flight is a **one-time compatibility gate on legacy data**, not a
> runtime invariant. It reports, and refuses; it never repairs.

---

## 3. Concurrency verification — C01 … C06

All six scenarios were executed against the **isolated PostgreSQL 16**
container, using **independent database connections and independent
transactions** (a `threading.Barrier` synchronises the two workers so
their transactions genuinely overlap). Sequential requests were explicitly
*not* used as evidence.

New test module: `tests/test_m14r1_concurrency_migration_postgres.py`.

| # | Scenario | Result | Evidence |
|---|---|---|---|
| **C01** | Two concurrent grants of **different** privileged roles to one account | **PASS** | exactly one grant wins, exactly one `23505`, exactly one privileged row survives |
| **C02** | Repeated / concurrent grants of the **same** privileged role | **PASS** | one row only; no duplicate, no session revocation, no audit noise |
| **C03** | A failed role grant leaves roles / sessions / audit consistent | **PASS** | no role row, no session change, no audit row; the application answers **409**, not 500 |
| **C04** | Session revocation stops an old session from reaching a privileged endpoint after a role change | **PASS** | the revoked token is rejected; the re-issued token works |
| **C05** | Concurrent removal of the last remaining active administrators | **PASS** *(after correction — see §7.1)* | at least one active `SECURITY_ADMIN` always survives |
| **C06** | Concurrent account-lock / disable of the administrators | **PASS** *(after correction — see §7.1)* | at least one active `SECURITY_ADMIN` always survives |

### 3.1 Which operations the last-active-admin guard actually covers

The Leader asked for this to be established **before** testing C05/C06.
`app/iam.py:189-233` (`_guard_last_active_admin`) is called from exactly
two supported operations:

| Operation | Source | Guard invocation | Effect |
|---|---|---|---|
| Revoke the `SECURITY_ADMIN` role | `app/iam.py:378` — `_guard_last_active_admin(db, target, role_id)` | `role_id` = the revoked role | removing the role |
| Lock the account | `app/iam.py:391+` — `lock_user` | `role_id` = `"SECURITY_ADMIN"` (literal) | `status` → locked |

The guard fires only when **all** of the following hold:

1. the role concerned is `SECURITY_ADMIN`;
2. the **target** really holds `SECURITY_ADMIN` (this is the hotfix
   `8a9c403` behaviour — the guard follows the target's roles, not the
   role id the caller passed);
3. the target is currently `active`;
4. no other active `SECURITY_ADMIN` exists.

Consequently a lock on an ordinary `USER` is **not** blocked — a
regression test asserts this explicitly
(`TestC06ConcurrentLock::test_locking_a_non_admin_is_not_blocked`).

### 3.2 C05/C06 — the final committed state

The invariant is asserted **after both transactions have committed**, by
counting `users JOIN user_roles` rows with
`role_id = 'SECURITY_ADMIN' AND status = 'active'`:

* **C05** — two administrators concurrently lose the `SECURITY_ADMIN`
  role: the final committed state holds **exactly one** active
  `SECURITY_ADMIN`. The loser receives HTTP 409.
* **C06** — two administrators concurrently lock their accounts: the
  final committed state holds **exactly one** active `SECURITY_ADMIN`.
  The loser receives HTTP 409.

---

## 4. The pre-existing defect M14-R1 found and corrected

### 4.1 The defect

`_guard_last_active_admin` was a **read-then-write**: it counted the
active admins, and if more than one existed it returned, letting the
caller proceed to remove or lock the target. Two administrators acting at
the same time could therefore both observe "count = 2" and both proceed,
leaving **zero** active `SECURITY_ADMIN`.

This is a genuine violation of the M14 invariant
("*the final committed state must preserve at least one active
`SECURITY_ADMIN` wherever this invariant applies*") and of RBAC-11.

### 4.2 The correction — the smallest one that closes it

`app/iam.py:131-154` adds a **transaction-scoped PostgreSQL advisory
lock** taken **before** the count:

```131:154:app/iam.py
_LAST_ADMIN_LOCK_KEY = 0x5E0D0001


def _lock_last_admin_guard(db) -> None:
    """Serialise the last-active-admin guard for the current transaction.
    ...
    """
    bind = getattr(db, "bind", None)
    dialect = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect != "postgresql":
        return
    db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": _LAST_ADMIN_LOCK_KEY},
    )
```

Design properties:

* **Transaction-scoped** (`pg_advisory_xact_lock`), so it is released
  automatically at commit or rollback — there is no unlock path to get
  wrong and no lock to leak.
* **A fixed key** (`0x5E0D0001`), so every guard invocation from every
  connection and every process serialises against every other one.
* **Taken before the count**, so the count and the subsequent write are
  atomic with respect to every other guard invocation.
* **A no-op on non-PostgreSQL dialects** — the SQLite-backed unit tests
  are unaffected; SQLite serialises writers at the database level.

The guard is invoked at `app/iam.py:221`, before the counting query at
`app/iam.py:223-227`.

**Nothing else was changed.** The workflow was not redesigned; the
endpoint semantics, the status codes and the audit trail are untouched.

### 4.3 The regression test

`tests/test_m14r1_concurrency_migration_postgres.py::TestC05LastActiveAdmin::test_the_guard_takes_the_advisory_lock`
asserts that the guard really executes
`SELECT pg_advisory_xact_lock(...)` on a PostgreSQL session — so a future
refactor cannot silently drop the lock and leave the race open. The two
C05/C06 concurrency tests assert the **final committed state**, not just
the HTTP status.

---

## 5. The base-role invariant — proposal, not implementation

> **If a new database constraint or trigger is required to enforce the
> base-role invariant fully, propose the minimum design and report the
> impact before introducing an architectural change.**

The Leader's instruction is respected: **no architectural change was
introduced.** The following is a proposal for the Leader's decision.

### 5.1 The gap

I-1 ("every account has `USER`") is application-level only. The two
ways it can be violated outside the application are:

* a direct `DELETE FROM user_roles WHERE role_id = 'USER'` (a DBA
  action, or a buggy script);
* a direct `INSERT` into `users` without the matching `user_roles` row
  (the bootstrap and seed scripts do insert users and roles in one
  transaction, so they are safe).

### 5.2 Minimum design (two candidates)

**Candidate A — a `BEFORE INSERT OR DELETE` trigger on `user_roles`**

```sql
CREATE OR REPLACE FUNCTION m14_guard_base_role() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' AND OLD.role_id = 'USER' THEN
        RAISE EXCEPTION 'M14: the USER base role cannot be removed';
    END IF;
    RETURN NULL;
END; $$ LANGUAGE plpgsql;

CREATE TRIGGER trg_user_roles_base_role
BEFORE DELETE ON user_roles
FOR EACH ROW EXECUTE FUNCTION m14_guard_base_role();
```

* **Scope:** deletes only. It enforces I-2 at the database level.
* **Cost:** one trigger row per `user_roles` table; negligible.
* **Limitation:** it does **not** enforce I-1 (the *presence* of `USER`),
  because a trigger on `user_roles` cannot require a row that does not
  exist.

**Candidate B — Candidate A + a deferred constraint trigger on `users`**

```sql
CREATE CONSTRAINT TRIGGER trg_users_must_have_base_role
AFTER INSERT OR UPDATE ON users
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION m14_check_user_has_base_role();
```

* **Scope:** enforces I-1 fully — at commit time every `users` row must
  have a `USER` row in `user_roles`.
* **Cost:** the check runs at **commit** of every transaction that
  touched `users`; one indexed existence probe per touched row.
* **Constraint:** the `DEFERRABLE INITIALLY DEFERRED` form is
  **mandatory**, because registration inserts the `users` row and the
  `user_roles` row in one transaction — an immediate trigger would fire
  between the two inserts and reject every registration.

### 5.3 Impact assessment

| Area | Impact of Candidate B |
|---|---|
| Registration (`app/auth.py`) | none, provided the trigger is deferred — both rows are inserted in one transaction |
| Role grant / revoke (`app/iam.py`) | the revoke path must not delete `USER`; it already refuses with 422 before touching the row |
| Migration pre-flight | the pre-flight already reports accounts missing `USER` (MIG05/MIG06) — it would become the enforcement point's companion rather than the only line of defence |
| Existing databases | the trigger must be installed by a **new** migration (`002-…`), applied after `001-…`; it will fail against any database that still has an account without `USER` — the same refusal `001` already makes |
| Seed / bootstrap scripts | they insert user and role rows in one transaction → safe, but every script must commit both together |
| Rollback | dropping the trigger restores the v3.3 behaviour — and, exactly like dropping the unique index (MIG10), **removes** the database-level guarantee while leaving the application-level checks intact |

### 5.4 Recommendation

**Do not implement in M14-R1.** The application-level invariant holds for
every supported flow, and the only violation paths require direct SQL
that the application never issues. Adopting Candidate B is an
architectural change to the database schema, and the Leader's instruction
is to report it before introducing it. **M14-R1 recommends that the
Leader schedule the trigger as part of the M15 migration cycle**, together
with the `002-…` migration file and the accompanying rollback note.

---

## 6. Confirmed defects summary

| ID | Defect | Level | Correction | Status |
|---|---|---|---|---|
| **C05/C06-1** | TOCTOU race in `_guard_last_active_admin` — two concurrent removals/locks could leave zero active admins | Application | transaction-scoped advisory lock taken before the count (`app/iam.py:131-154, 221`) | **CORRECTED** + regression test |
| **MIG11-1** | `CREATE UNIQUE INDEX IF NOT EXISTS` is a silent no-op on a same-named but wrong index | Migration | Step 3 catalogue verification (see `04-migration-verification.md`) | **CORRECTED** + regression test |
| **E-07** | Pre-flight did not verify the privileged role identifiers exist | Migration | pre-flight condition added (see `05-open-findings-disposition.md`) | **CORRECTED** + regression test |

---

## 7. Task C / Task D verdict

| Item | Result |
|---|---|
| I-1 — every supported creation flow assigns `USER` | **PASS** (application-level only; the limitation is stated in §1.1 and §5) |
| I-2 — `USER` cannot be removed via role management | **PASS** |
| I-3 — at most one privileged role | **PASS** (application + database) |
| I-4 — self-grant rejected | **PASS** |
| I-5 — no-op grants are side-effect free | **PASS** |
| I-6 — actual role changes revoke sessions | **PASS** |
| I-7 — constraint failure → no partial state, no 500 | **PASS** |
| Application / database / pre-flight distinguished | **PASS** — §2 |
| Base-role guarantee claimed to come from the unique index | **NOT CLAIMED** — §1.1 |
| Trigger proposal reported before any architectural change | **PASS** — §5, nothing implemented |
| C01 … C06 executed with independent transactions | **PASS** — §3 |
| C05/C06 final committed state preserves ≥1 active `SECURITY_ADMIN` | **PASS** — §3.2 |
| Defect reproduced and minimally corrected | **PASS** — §4 |
| Underlying workflow redesigned | **NO** — §4.2 |
