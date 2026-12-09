# M14 — Separation of Duties: Design

> **Milestone:** M14 — Baseline Audit, RBAC Hardening & Separation of Duties
> **Decision:** D03
> **Date:** 2026-12-07

---

## 1. The rule

> An account may hold **at most one** privileged role from
> `{SECURITY_ADMIN, SOC_ANALYST, SECURITY_MANAGER}`.
> The base role `USER` is always present on every account and is never
> removed.

The rule is enforced **twice**, on purpose:

| Layer | Mechanism | What it buys |
|---|---|---|
| Application | `app/iam.py::assign_role` | an **actionable** answer: a 409 that names the two conflicting roles, before the write |
| Database | partial unique index on `user_roles(user_id)` | a **race-free** backstop: two concurrent grants cannot both win |

Neither layer alone is sufficient. The application check alone has a
time-of-check / time-of-use window; the index alone produces an opaque
constraint error.

---

## 2. The invariants, and where each one lives

| # | Invariant | Enforced in | Response |
|---|---|---|---|
| 1 | Every account retains the `USER` base role | `app/iam.py::revoke_role` | 422 |
| 2 | At most one privileged role per account | `app/iam.py::assign_role` + `uq_user_roles_single_privileged` | 409 |
| 3 | An admin cannot grant a privileged role to themselves | `app/iam.py::assign_role` | 403 |
| 4 | A conflicting assignment is a conflict, not a server error | `app/iam.py::_is_unique_violation` → `raise_sod_conflict` | 409 |
| 5 | An unauthorized role operation is forbidden | `app/authz.py::require_roles` | 403 |
| 6 | Session revocation on a **real** role change still works | `app/iam.py::_revoke_sessions` | — |
| 7 | A no-op grant writes nothing | `app/iam.py::assign_role` (early return) | 200 |
| 8 | The last active `SECURITY_ADMIN` is protected | `app/iam.py::_guard_last_active_admin` | 422 |
| 9 | Existing role assignments, audit records and identities are preserved | the migration's pre-flight | abort, change nothing |

---

## 3. The application layer

### 3.1 The role vocabulary (`app/authz.py:41-70`)

```python
BASE_ROLE = "USER"

PRIVILEGED_ROLES: FrozenSet[str] = frozenset({
    "SECURITY_ADMIN",
    "SOC_ANALYST",
    "SECURITY_MANAGER",
})

ALL_ROLES: FrozenSet[str] = frozenset({BASE_ROLE}) | PRIVILEGED_ROLES
```

The vocabulary lives in **one** module. `app/iam.py` imports it; the frontend
mirrors it in `frontend/src/app/router/policy.ts` (`PRIVILEGED_ROLES`,
`BASE_ROLE`). There is no third copy.

### 3.2 The grant flow (`app/iam.py:218-308`)

The order of the checks is deliberate:

```
1. role is known at all?                      → 422 "Unsupported role"
2. does the target account exist?             → 404
3. is the role configured in `roles`?          → 422 "Role is not configured"
4. is this a SELF-grant of a privileged role?  → 403          (D03.3)
5. does the account ALREADY hold the role?    → 200, no-op    (invariant 7)
6. does the account hold a privileged role?    → 409          (D03)
7. write the row
   └─ the database index may still fire       → 409          (D03, race-free)
8. revoke the target's sessions
9. write the audit entry
10. commit
```

Step 4 precedes step 6 deliberately: an administrator who tries to grant
themselves a privileged role is making an unauthorised operation, and the
answer to that is 403, not 409. The two conditions are independent — the
target may hold no privileged role at all — and the test suite pins both.

Step 5 precedes step 6 so that re-granting the role the account **already**
holds is a genuine no-op and not a 409. An account holding `SOC_ANALYST` that
is granted `SOC_ANALYST` again is not a Separation-of-Duties conflict; it is
the same assignment.

### 3.3 The 409 and its message

`app/authz.py:206-253`:

```python
SOD_CONFLICT_STATUS = 409

SOD_CONFLICT_DETAIL = (
    "Separation of Duties: an account may hold at most one privileged role "
    "(SECURITY_ADMIN, SOC_ANALYST, SECURITY_MANAGER). "
    "Revoke the existing privileged role before granting another one."
)
```

`sod_conflict_detail(existing, requested)` appends the two concrete roles, so
the administrator does not have to look them up:

```
Separation of Duties: an account may hold at most one privileged role
(SECURITY_ADMIN, SOC_ANALYST, SECURITY_MANAGER). Revoke the existing
privileged role before granting another one. The account already holds:
SOC_ANALYST. Requested: SECURITY_ADMIN.
```

409 is the right status: the request was well-formed and the caller was
allowed to make it, but the account's current role state makes it impossible
to satisfy. It is not 400 (the request was valid) and not 422 (the request was
well-formed) and above all not 500 (nothing is broken).

### 3.4 The race-free backstop (`app/iam.py:120-149`)

Two administrators granting a privileged role to the same account at the same
time both pass the application check — each read the account before the
other's write committed. The partial unique index settles it: one insert
succeeds, the other raises a unique violation.

`_is_unique_violation(exc)` recognises the PostgreSQL unique-violation
SQLSTATE `23505`, on either driver:

```python
sqlstate = getattr(orig, "pgcode", None)
if sqlstate is None:
    sqlstate = getattr(getattr(orig, "diag", None), "sqlstate", None)
if sqlstate is None:
    return "uq_user_roles_single_privileged" in str(exc)
return sqlstate == "23505"
```

The index name is the last-resort discriminator for the case where a driver
does not expose the SQLSTATE.

The losing writer converts the violation into **the same 409** the
application check would have produced — one business conflict, one status
code, one message shape. It never surfaces as a 500.

### 3.5 Failed operations commit nothing

The write path is:

```python
db.add(UserRole(...))
try:
    db.flush()          # ← the constraint fires HERE, inside the transaction
except Exception as exc:
    db.rollback()       # ← nothing partial is committed
    if _is_unique_violation(exc):
        raise_sod_conflict(...)
    raise
```

`flush()` rather than `commit()` is what makes this safe: the constraint is
evaluated before anything is committed, and the `rollback()` in the handler
discards the pending insert. The session revocation and the audit entry happen
**after** the flush, so a failed grant revokes nothing and audits nothing.

### 3.6 The self-grant refusal (`app/iam.py:256-265`)

```python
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

Only a **privileged** role is refused for a self-grant. Granting the base
role `USER` to one's own account remains possible and harmless — the account
already has it, so it is a no-op anyway.

### 3.7 The base role (`app/iam.py:319-321`)

```python
if role_id == BASE_ROLE:
    raise HTTPException(status_code=422, detail="The USER base role cannot be removed")
```

This behaviour existed before M14. M14 **preserved** it and expressed it in
terms of the shared constant so that the vocabulary has one source.

---

## 4. The database layer

### 4.1 The constraint

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_roles_single_privileged
    ON user_roles (user_id)
    WHERE role_id IN ('SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER');
```

Why a **partial unique index** and not a check constraint or a trigger:

* **Partial** — the index covers only the privileged rows. The base role
  `USER` is outside it, so the `(user_id, role_id)` uniqueness of
  `uq_user_role` keeps working exactly as before and the base role is not
  affected in any way.
* **Unique on `user_id` alone** — the index says "at most one privileged row
  per account", which is exactly the rule.
* **Index, not constraint** — a partial unique index cannot be expressed as a
  table constraint, because a table constraint cannot carry a `WHERE` clause.

### 4.2 Why it is race-free

A unique index is checked by the storage engine while the row is written,
inside the writing transaction. Two concurrent transactions that both try to
insert a privileged row for the same `user_id` cannot both commit: the second
one blocks on the first one's row lock and then fails with `23505`. No
application-level lock, no advisory lock and no serializable isolation level
is needed.

### 4.3 What it does **not** do

The index is a **backstop**, not the primary mechanism. On its own it would
produce an opaque constraint error; the application layer turns that error
into a meaningful 409 before it ever reaches the client. The index only
catches the window between the application check and the commit — which is
exactly the window a check alone cannot close.

---

## 5. The migration's pre-flight

`infra/postgres/migrations/v3.4/001-separation-of-duties.sql` refuses to
proceed on data it cannot safely transform:

```
DO $$
DECLARE
    v_conflicts integer;
    v_missing  integer;
BEGIN
    -- accounts holding MORE THAN ONE privileged role
    SELECT count(*) INTO v_conflicts FROM (
        SELECT user_id FROM user_roles
        WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')
        GROUP BY user_id HAVING count(*) > 1
    ) t;

    -- accounts MISSING the base role USER
    SELECT count(*) INTO v_missing
    FROM users u
    WHERE NOT EXISTS (
        SELECT 1 FROM user_roles ur
        WHERE ur.user_id = u.id AND ur.role_id = 'USER'
    );

    IF v_conflicts > 0 THEN
        RAISE EXCEPTION 'M14 pre-flight FAILED: % account(s) hold more than one '
                        'privileged role. ... No data was changed.', v_conflicts
            USING HINT = '...';
    END IF;

    IF v_missing > 0 THEN
        RAISE EXCEPTION 'M14 pre-flight FAILED: % account(s) are missing the '
                        'base role USER. ... No data was changed.', v_missing
            USING HINT = '...';
    END IF;
END $$;
```

The pre-flight is **read-only**. It counts and reports; it never repairs.

### 5.1 What the pre-flight will not do

| It will not | Why |
|---|---|
| remove a role | that is a business decision, not a migration's |
| pick a "preferred" privileged role | "which role should this person keep?" is the owner's answer, not the script's |
| delete an account | the account may be legitimate; only the role set is disputed |
| touch `audit_logs` | the audit history is evidence, not clutter |
| silently continue | an incompatible database must stop, loudly |

The migration **tells the operator exactly what to run** in the `USING HINT`
of the exception: the SELECT that lists the offending accounts, and — for the
missing base role — the INSERT that adds it.

### 5.2 Atomicity

The script is one transaction:

```sql
BEGIN;
DO $$ ... $$;                                  -- pre-flight
CREATE UNIQUE INDEX IF NOT EXISTS ...;        -- the DDL
COMMENT ON INDEX ... ;
COMMIT;
```

`CREATE UNIQUE INDEX` takes a `SHARE` lock on the table, so it cannot run
concurrently with writes to `user_roles`. The migration therefore needs a
short maintenance window on the Core database. This is recorded in
`03-database-migration.md`.

If the pre-flight raises, the transaction is rolled back by PostgreSQL and the
database is **exactly** as it was. There is nothing to roll back by hand.

---

## 6. The two failure modes, side by side

### 6.1 The application check fires (the common case)

```
Admin A → POST /api/v1/admin/users/{id}/roles  {"role": "SECURITY_ADMIN"}
         → the account already holds SOC_ANALYST
         → 409 Conflict
         → "… The account already holds: SOC_ANALYST. Requested: SECURITY_ADMIN."
         → nothing written, no session revoked, no audit entry
```

### 6.2 The database index fires (the race)

```
Admin A ─┐                     Admin B ─┐
          ├─ both read the account: no privileged role
          ├─ both pass the application check
          ├─ both INSERT …                    ┐
          │                                   │ one commits
          │  one commit succeeds ─────────────┘ the other raises 23505
          ▼
   the loser converts 23505 into the SAME 409
   → nothing partial is committed (the rollback discards the insert)
```

The proof is `tests/test_m14_separation_of_duties_postgres.py::TestRbac06Concurrency`,
which runs the two grants on two connections, in two transactions, against a
real PostgreSQL, and asserts that **exactly one** failed with `23505` and that
the account ends up with **exactly one** privileged role.

---

## 7. What was deliberately NOT done

| Not done | Why |
|---|---|
| A super-admin role | D03 requires the three privileged roles to be mutually exclusive; a role that holds all three would break the rule by definition |
| A role-approval workflow | explicitly out of scope — the approval workflow is M15/M16 |
| A redesigned Manager-identity administration | explicitly out of scope |
| A redesign of `user_roles` | the existing `(user_id, role_id)` uniqueness already fits; a new table would be a migration risk with no benefit |
| Automatic removal of a conflicting role | a business decision the script must not make on its own |

**Remaining administrative-independence risk (reported, not solved).** The
`SECURITY_ADMIN` role can still lock, unlock, change another administrator's
MFA settings and grant a first privileged role to any account. So a single
`SECURITY_ADMIN` can, in effect, obtain the operational power of a
`SECURITY_MANAGER` by creating a second account under their own control. M14
does **not** redesign that — the task forbids it — but it is a genuine residual
independence risk and is recorded in
`07-open-findings-and-decisions.md` for the M15+ review.

---

## 8. Test coverage of this design

| Invariant | Test |
|---|---|
| 1 — base role retained | `test_m14_rbac.py::TestRbac10BaseRoleIsRetained` |
| 2 — one privileged role | `test_m14_rbac.py::TestRbac05SeparationOfDuties`, `test_m14_separation_of_duties_postgres.py::TestRbac07DatabaseConstraint` |
| 3 — no self-grant | `test_m14_rbac.py::TestRbac08NoSelfGrant` |
| 4 — conflict, not 500 | `test_m14_rbac.py::TestRbac05SeparationOfDuties` |
| 5 — unauthorized → 403 | `test_m14_rbac.py::TestRbac01ManagerForbiddenMutations` |
| 6 — session revocation on a real change | `test_m14_rbac.py::TestRbac09SessionRevocation` |
| 7 — no-op writes nothing | `test_m14_rbac.py::TestRbac09SessionRevocation` |
| 8 — last active admin | `test_m14_rbac.py::TestRbac11LastActiveAdmin` |
| 9 — legacy conflicts detected, not modified | `test_m14_rbac.py::TestRbac15LegacyConflictsAreDetected`, `test_m14_separation_of_duties_postgres.py::TestRbac15LegacyDetection` |
| Race safety | `test_m14_separation_of_duties_postgres.py::TestRbac06Concurrency` |
| Migration safety and idempotency | `test_m14_separation_of_duties_postgres.py::TestMigration` |
