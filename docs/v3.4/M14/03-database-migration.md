# M14 — Database Migration

> **Milestone:** M14 — Baseline Audit, RBAC Hardening & Separation of Duties
> **Schema change:** one partial unique index on `user_roles`
> **Date:** 2026-12-07

---

## 1. The change, in one line

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_roles_single_privileged
    ON user_roles (user_id)
    WHERE role_id IN ('SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER');
```

Nothing else in the database changes. No column is added, renamed, retyped or
dropped. No table is rebuilt. No data is rewritten.

---

## 2. Files

| File | Status | Purpose |
|---|---|---|
| `infra/postgres/schema-core-v3.3.sql` | **unchanged** | the historical v3.3 baseline, kept verbatim |
| `infra/postgres/schema-core-v3.4.sql` | **new** | the fresh-install Core schema for v3.4 — identical to v3.3 plus the index |
| `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` | **new** | the upgrade migration with the pre-flight |
| `scripts/ci_bootstrap_postgres.sh` | modified | loads the v3.4 Core schema into the disposable Core database |
| `infra/postgres/init/00-init-databases.sh` | modified | same, for the container init path |

### 2.1 The delta between v3.3 and v3.4

The two Core schema files differ **only** by the index and its comment. The
v3.3 file was verified to remain byte-identical to its pre-M14 state.

`schema-core-v3.3.sql:91-99` (unchanged):

```sql
CREATE TABLE IF NOT EXISTS user_roles (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role_id         TEXT NOT NULL REFERENCES roles(id),
    assigned_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    assigned_by     UUID REFERENCES users(id) ON DELETE SET NULL,

    CONSTRAINT uq_user_role UNIQUE (user_id, role_id)
);
```

`schema-core-v3.4.sql:131-133` (the addition):

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_roles_single_privileged
    ON user_roles (user_id)
    WHERE role_id IN ('SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER');
```

The existing `uq_user_role (user_id, role_id)` constraint is untouched: the
base role `USER` and the `(user_id, role_id)` uniqueness keep working exactly
as before.

---

## 3. Choosing between "fresh install" and "upgrade"

| Situation | Path |
|---|---|
| A brand-new v3.4 deployment | `schema-core-v3.4.sql` — the index is in the file, nothing to migrate |
| An existing v3.3 database | `migrations/v3.4/001-separation-of-duties.sql` |

Both paths produce **the same** index with the same name and the same
definition, so `IF NOT EXISTS` makes them interchangeable and the upgrade
script is safe to run on a database that already has the index.

---

## 4. The upgrade migration

### 4.1 File

`infra/postgres/migrations/v3.4/001-separation-of-duties.sql`

### 4.2 Structure

```
BEGIN;

  -- Step 1: PRE-FLIGHT (read-only)
  DO $$
     1. count the accounts holding MORE THAN ONE privileged role
     2. count the accounts MISSING the base role USER
     3. RAISE EXCEPTION on either condition, with an actionable HINT
     4. otherwise RAISE NOTICE that the pre-flight passed
  $$;

  -- Step 2: the DDL
  CREATE UNIQUE INDEX IF NOT EXISTS uq_user_roles_single_privileged ...;

  COMMENT ON INDEX uq_user_roles_single_privileged IS '...';

COMMIT;

-- ROLLBACK / RECOVERY notes (comments, not executed)
```

### 4.3 Safety properties

| Property | How |
|---|---|
| The pre-flight runs **before** the DDL | the `DO $$` block precedes the `CREATE INDEX` |
| An incompatible database stops safely | `RAISE EXCEPTION` inside the transaction → PostgreSQL rolls back → nothing changed |
| The script never removes a role | there is no `DELETE`, `UPDATE` or `TRUNCATE` anywhere in the file |
| The script never picks a preferred role | the pre-flight only counts and reports |
| The script never deletes an account | no such statement exists |
| The audit history is preserved | `audit_logs` is never referenced |
| It is safe against partial application | one transaction; either the whole script lands or none of it does |
| It is idempotent | `CREATE UNIQUE INDEX IF NOT EXISTS`; the pre-flight is read-only, so a second run is a no-op |
| The DDL is atomic on its own | `CREATE UNIQUE INDEX` either creates the index or leaves the table untouched |

### 4.4 The pre-flight's two conditions

**Condition A — an account holds more than one privileged role.**

This is the only condition that can make the index creation fail. The script
refuses to guess which role the person should keep.

```
ERROR:  M14 pre-flight FAILED: 1 account(s) hold more than one privileged role.
        Resolve them manually (revoke one role per account, keeping the base
        role USER) and re-run this migration. No data was changed.
HINT:  SELECT ur.user_id, ur.role_id FROM user_roles ur
        WHERE ur.role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')
        GROUP BY ur.user_id HAVING count(*) > 1;
```

**Condition B — an account is missing the base role `USER`.**

The rule requires every account to keep the base role. The migration reports
the accounts and gives the operator the exact corrective statement:

```
ERROR:  M14 pre-flight FAILED: 2 account(s) are missing the base role USER.
        Assign the base role before upgrading (INSERT INTO user_roles …).
        No data was changed.
HINT:  SELECT u.id FROM users u WHERE NOT EXISTS
        (SELECT 1 FROM user_roles ur WHERE ur.user_id = u.id AND ur.role_id = 'USER');
```

Both messages end with **"No data was changed."** — that is the literal truth
at the moment the exception is raised, because the transaction is rolled back
by PostgreSQL.

---

## 5. The runbook

### 5.1 Preconditions

1. A **backup** of the Core database exists.
2. The Core database name is verified to be the intended target.
3. The maintenance window is agreed: `CREATE UNIQUE INDEX` takes a `SHARE`
   lock on `user_roles`, so writes to the table block while it runs.

### 5.2 Step 1 — inspect before touching anything

```bash
# How many accounts would the migration refuse?
psql -v ON_ERROR_STOP=1 -d "$CORE_DB" -c "
  SELECT count(*) AS conflicting_accounts FROM (
    SELECT user_id FROM user_roles
    WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')
    GROUP BY user_id HAVING count(*) > 1
  ) t;"

psql -v ON_ERROR_STOP=1 -d "$CORE_DB" -c "
  SELECT count(*) AS missing_base_role FROM users u
  WHERE NOT EXISTS (
    SELECT 1 FROM user_roles ur
    WHERE ur.user_id = u.id AND ur.role_id = 'USER');"
```

Both must return `0`.

### 5.3 Step 2 — run the migration

```bash
psql -v ON_ERROR_STOP=1 --dbname "$CORE_DB" \
     -f infra/postgres/migrations/v3.4/001-separation-of-duties.sql
```

`ON_ERROR_STOP=1` is required: without it `psql` reports the error but
continues, and the exit code would be `0`.

**Expected on success:**

```
NOTICE:  M14 pre-flight OK: no conflicting privileged roles, every account holds the base role USER.
CREATE INDEX
COMMENT
```

### 5.4 Step 3 — verify

```bash
psql -v ON_ERROR_STOP=1 -d "$CORE_DB" -c "
  SELECT indexname, indexdef FROM pg_indexes
  WHERE indexname = 'uq_user_roles_single_privileged';"
```

### 5.5 Step 4 — re-run the migration (idempotency proof)

Running it a second time must succeed and change nothing. The test suite
asserts exactly this.

---

## 6. Rollback and recovery

### 6.1 Rolling back a **successful** migration

```sql
BEGIN;
DROP INDEX IF EXISTS uq_user_roles_single_privileged;
COMMIT;
```

The rollback is **non-destructive**: it removes a constraint, not a role, not
an account, not an audit record. The application-level Separation-of-Duties
checks in `app/iam.py` keep enforcing the rule afterwards — only the
race-free database backstop is gone.

> **Recommendation.** Rolling the index back is a *temporary* mitigation, not
> a target state: it re-opens the concurrent-grant window. The application
> checks still refuse the single-grant case, so the exposure is narrow — but
> the index should be restored as soon as the conflicting data is resolved.

### 6.2 Recovering from an **aborted** pre-flight

**There is nothing to roll back.** The pre-flight raised inside the script's
own transaction, PostgreSQL rolled it back, and the database is exactly as it
was. The operator then:

1. runs the `HINT` query to list the offending accounts;
2. resolves each account by hand (revoke one privileged role; add the missing
   base role);
3. re-runs the migration.

### 6.3 Recovering from an **interrupted** run

The migration is one transaction. If the connection dies mid-run, PostgreSQL
rolls the transaction back. Either the index exists or it does not — never
half-applied. Re-running the script resolves the ambiguity, because the index
creation is `IF NOT EXISTS`.

---

## 7. Validation performed

### 7.1 Fresh-install bootstrap

The v3.4 Core schema was loaded into a disposable database and its table
count verified against the canonical expectation (13 base tables), exactly as
`scripts/ci_bootstrap_postgres.sh` does.

### 7.2 Upgrade from an isolated v3.3 database

`tests/test_m14_separation_of_duties_postgres.py` performs this against a
**real** PostgreSQL:

| Test | What it proves |
|---|---|
| `TestMigration::test_the_migration_creates_the_index` | the migration works on a v3.3-shaped database |
| `TestMigration::test_the_migration_is_idempotent` | running it twice is safe |
| `TestMigration::test_the_migration_aborts_on_a_conflicting_account` | the pre-flight refuses, and the account and its roles survive unchanged |
| `TestMigration::test_the_migration_aborts_on_a_missing_base_role` | the pre-flight refuses the missing base role |
| `TestMigration::test_the_rollback_removes_only_the_index` | the rollback removes the index and nothing else |
| `TestRbac07DatabaseConstraint::test_a_direct_conflicting_insert_is_rejected` | a **direct** SQL insert of a conflicting role is rejected with SQLSTATE `23505` |
| `TestRbac07DatabaseConstraint::test_the_index_is_partial_and_unique` | the index really is partial and unique |
| `TestRbac07DatabaseConstraint::test_the_base_role_is_not_affected_by_the_constraint` | the base role is outside the index |
| `TestRbac06Concurrency::test_concurrent_grants_cannot_break_the_exclusivity` | two concurrent grants → exactly one `23505`, exactly one privileged role |

Each test rebuilds the schema from `schema-core-v3.3.sql` first, so the
"upgrade from v3.3" premise is real, not simulated.

---

## 8. Safety constraints observed

| Constraint | How it was honoured |
|---|---|
| No destructive reset against an existing user database | the migration contains no `DROP`/`DELETE`/`TRUNCATE`; the test fixtures rebuild only the **disposable** databases |
| Not executed against production or shared databases | every run was against the isolated `postgres:16-alpine` container `sentinel-m14-pg` on a non-default port, with `_test`-suffixed database names |
| The pre-existing v3.3 schema preserved | `schema-core-v3.3.sql` is unchanged |
| The audit history preserved | `audit_logs` is never touched by the migration |
| No role silently chosen | the pre-flight reports and stops |
