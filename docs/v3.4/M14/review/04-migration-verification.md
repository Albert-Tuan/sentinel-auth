# M14-R1 — 04 — Migration Verification (MIG01 – MIG11)

> **Milestone:** M14-R1 — Leader Review, Verification and Acceptance Gate
> **Date:** 2026-12-08
> **Scope:** Task E only
> **Artefacts inspected:**
> `infra/postgres/schema-core-v3.4.sql`,
> `infra/postgres/migrations/v3.4/001-separation-of-duties.sql`,
> `scripts/ci_bootstrap_postgres.sh`,
> `infra/postgres/init/00-init-databases.sh`
> **Environment:** isolated PostgreSQL 16 container on `127.0.0.1:55440`,
> disposable database `sentinel_r1_test`. **No migration was executed
> against a production or shared database.**
> **Verdict:** **PASS** — MIG01–MIG11 all verified against the PostgreSQL
> catalogue; one defect (MIG11) was found and corrected.

---

## 1. What was inspected

| Artefact | Role |
|---|---|
| `infra/postgres/schema-core-v3.4.sql` | the **fresh-install** schema; the M14 delta is the partial unique index at lines 131-133 |
| `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` | the **upgrade** path; three steps — pre-flight, DDL, catalogue verification — inside one explicit transaction |
| `scripts/ci_bootstrap_postgres.sh` | loads `schema-core-v3.4.sql` into `sentinel_core` and `sentinel_core_test` (lines 72, 162, 172) |
| `infra/postgres/init/00-init-databases.sh` | loads `schema-core-v3.4.sql` into the Core database at container start (line 93) |

Both bootstrap scripts point at the **v3.4** schema; the v3.3 schema file
is kept unchanged as the historical baseline and is not modified by M14.

### 1.1 The verification method

Every scenario was executed by **applying the real migration file** through
`psycopg` in the same way `psql -v ON_ERROR_STOP=1 -f` would, and the
result was then inspected **in the PostgreSQL catalogue** —

```sql
SELECT i.indisunique, i.indisvalid, i.indisready,
       pg_get_indexdef(i.indexrelid) AS def,
       pg_get_expr(i.indpred, i.indrelid) AS pred
  FROM pg_index i
  JOIN pg_class c ON c.oid = i.indexrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.relname = 'uq_user_roles_single_privileged'
   AND n.nspname = 'public';
```

— **not** by trusting that `CREATE INDEX IF NOT EXISTS` did not raise.
This is the explicit Leader requirement and the reason the M14-R1
catalogue helper `_index_catalog()` exists.

---

## 2. The eleven scenarios

| # | Scenario | Result | How it was proven |
|---|---|---|---|
| **MIG01** | Fresh v3.4 bootstrap | **PASS** | `schema-core-v3.4.sql` applied to an empty schema; catalogue shows a **unique, valid, ready** partial index over `user_roles (user_id)` with the three privileged role identifiers in the predicate |
| **MIG02** | Upgrade from an isolated v3.3 database with existing records | **PASS** | v3.3 schema + a seeded user + an audit row → migration applied → index present, roles unchanged, audit row preserved |
| **MIG03** | Migration rerun / idempotency | **PASS** | applied **three** times; the catalogue definition is byte-identical after every run (`pg_get_indexdef` unchanged) |
| **MIG04** | Conflicting privileged-role records → safe failure | **PASS** | an account with `USER` + `SOC_ANALYST` + `SECURITY_MANAGER` makes the pre-flight raise; **no index** is created and the roles are **unchanged** |
| **MIG05** | Missing `USER` assignment → safe failure | **PASS** | an account with only `SOC_ANALYST` makes the pre-flight raise ("base role"); no index, roles unchanged |
| **MIG06** | An account with **zero** `user_roles` rows is detected | **PASS** | a `users` row with no role row at all → pre-flight raises "base role"; the **account survives** |
| **MIG07** | Existing audit records and unrelated data preserved | **PASS** | five `audit_logs` rows before → the count is **identical** after; `users` count unchanged |
| **MIG08** | A transaction failure leaves no partially applied schema | **PASS** | after the refusal there is **no** relation named `uq_user_roles%` in `pg_class`; the script carries its own `BEGIN;` / `COMMIT;` (asserted by reading the file) |
| **MIG09** | Fresh install ≡ upgraded database | **PASS** | the **catalogue entry** — `pg_get_indexdef` and `pg_get_expr(indpred)` — is **identical** in both paths, and `indisunique`/`indisvalid` are `true` in both |
| **MIG10** | Rollback preserves existing business records | **PASS** | after `DROP INDEX`, every role row, every user and every audit record survives; the **documented cost** is asserted separately (§4) |
| **MIG11** | A same-named but wrongly-defined index must not produce a false success | **PASS** *(after the M14-R1 correction — §3)* | a non-unique index with the right name, and a unique index with the right name but the wrong predicate, are both **refused** with an explicit error; the correct index is accepted |

### 2.1 Migration pre-flight — the three conditions

The pre-flight is a single `DO $$ … $$;` block that runs **before** any
DDL. It raises an exception — and therefore aborts the whole transaction —
in three distinct situations:

| Condition | Message fragment | Scenario |
|---|---|---|
| the `roles` table lacks a privileged role identifier | `the roles reference table is missing the privileged role identifier(s)` | E-07 / H-01 (§5) |
| an account holds more than one privileged role | `hold more than one privileged role` | MIG04 |
| an account is missing the base role `USER` | `are missing the base role USER` | MIG05, MIG06 |

All three raise inside the migration's own transaction, so PostgreSQL
rolls it back automatically. **The pre-flight never repairs anything** —
it reports and refuses. It contains no `DELETE`, no `DROP`, no `UPDATE`
and no `TRUNCATE` anywhere in the file.

---

## 3. The defect M14-R1 found: MIG11

### 3.1 The defect

The M14 migration used a bare:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_roles_single_privileged
    ON user_roles (user_id)
    WHERE role_id IN ('SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER');
```

`CREATE INDEX IF NOT EXISTS` is a **silent no-op** when an index with the
same *name* already exists — **even when that index has the wrong
definition**: not unique, over the wrong column, or with the wrong
predicate. In that case the migration reported **success** while the
Separation-of-Duties backstop was **not in place**. The application-level
409 would still fire for a single request, but the race-free database
backstop would be absent — exactly the guarantee M14 claims to add.

This is a **confirmed defect**, not a hypothesis: it was reproduced
against the real catalogue.

### 3.2 The correction

`001-separation-of-duties.sql` gained a **Step 3** — a catalogue
verification that runs **after** the `CREATE` and **before** the
`COMMIT`:

```sql
DO $$
DECLARE
    v_unique   boolean;
    v_valid    boolean;
    v_ready    boolean;
    v_predicate text;
    v_definition text;
BEGIN
    SELECT i.indisunique, i.indisvalid, i.indisready,
           pg_get_expr(i.indpred, i.indrelid),
           pg_get_indexdef(i.indexrelid)
      INTO v_unique, v_valid, v_ready, v_predicate, v_definition
      FROM pg_index i
      JOIN pg_class c ON c.oid = i.indexrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE c.relname = 'uq_user_roles_single_privileged'
       AND n.nspname = 'public';
    ...
```

It refuses to finish unless the index is simultaneously:

| Check | Catalogue column | Refused when |
|---|---|---|
| it exists | the `SELECT` returns no row | `v_unique IS NULL` |
| it is **UNIQUE** | `indisunique` | `false` |
| it is **VALID** | `indisvalid` | `false` (e.g. a failed `CREATE INDEX CONCURRENTLY`) |
| it is **READY** | `indisready` | `false` |
| its **predicate** covers the three privileged roles | `pg_get_expr(indpred, indrelid)` | any of the three identifiers missing |
| its **definition** covers `user_id` | `pg_get_indexdef(indexrelid)` | `user_id` absent |

Any mismatch raises an exception **inside the migration's transaction**, so
the transaction is rolled back and the operator is told exactly what is
wrong (with the corrective `HINT`).

### 3.3 The regression tests

`tests/test_m14r1_concurrency_migration_postgres.py::TestMig11PreExistingWrongIndex`:

| Test | What it does |
|---|---|
| `test_a_non_unique_index_with_the_right_name_is_refused` | pre-creates a **non-unique** index named `uq_user_roles_single_privileged` → the migration must **refuse** |
| `test_a_unique_index_with_the_wrong_predicate_is_refused` | pre-creates a **unique** index with the right name but a **wrong predicate** → the migration must **refuse** |
| `test_the_correct_index_is_accepted` | the correctly defined index → the migration must **accept** it and the catalogue must confirm it |

---

## 4. The rollback — and what it costs

The rollback is a **documented comment** in the migration file (not a
separate executable script), consistent with decision I-12 of the M14
open-findings document:

```sql
BEGIN;
DROP INDEX IF EXISTS uq_user_roles_single_privileged;
COMMIT;
```

**MIG10 — the rollback preserves the business records.** Dropping the
index removes a *constraint*, not data: every `user_roles` row, every
`users` row and every `audit_logs` row survives. Verified.

**The concurrency cost is real and is asserted by a dedicated test.**
`TestMig10Rollback::test_the_rollback_removes_the_concurrency_backstop`
demonstrates that **after** the rollback a conflicting direct insert
(`SECURITY_MANAGER` onto an account that already holds `SOC_ANALYST`)
now **succeeds** — the account ends up holding two privileged roles.

> **Statement of the consequence.** Dropping the database constraint during
> the rollback **removes the concurrency guarantee**, even though the
> application-level checks in `app/iam.py` remain in place. After a
> rollback the Separation-of-Duties rule is still enforced *per request*,
> but it is **no longer enforced atomically** — two concurrent grants
> could both pass the application check. The rollback therefore
> **re-introduces the M14 race** and must be treated as a temporary,
> risk-accepting state, not as an equivalent configuration.

---

## 5. The E-07 / H-01 pre-flight correction

The Leader's Task F asked for the substance of E-07; the M14 report had
recommended it as "a one-line follow-up". M14-R1 implemented it, because
it is directly related to the previously approved M14 acceptance criteria
(migration pre-flight correctness).

**Before:** the pre-flight verified the *data* (conflicts, missing base
role) but **not** the *reference table*. A database whose `roles` table
lacked `SECURITY_MANAGER` would pass the pre-flight, the index would be
created, the migration would report success — and then **every grant of
that role** would be refused by `app/iam.py` with
`422 "Role is not configured"`.

**After:** the pre-flight's first check verifies that all three privileged
role identifiers exist in `roles`:

```sql
    SELECT string_agg(missing_role, ', ' ORDER BY missing_role)
      INTO v_absent_roles
      FROM unnest(ARRAY['SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER'])
           AS required(missing_role)
     WHERE NOT EXISTS (
        SELECT 1 FROM roles r WHERE r.id = required.missing_role
    );

    IF v_absent_roles IS NOT NULL THEN
        RAISE EXCEPTION
            'M14 pre-flight FAILED: the roles reference table is missing the privileged '
            'role identifier(s): %. ...'
```

The corrective `HINT` carries the exact `INSERT INTO roles … ON CONFLICT DO NOTHING`
statement the operator needs.

**Regression test:**
`TestMigE07PreflightRoleIdentifiers` — two tests: one where a privileged
role row is deleted and the migration must refuse; one where the
`roles` table is complete and the migration must accept.

---

## 6. Race conditions in the pre-flight — required maintenance and locking assumptions

The Leader asked explicitly whether the pre-flight has race conditions
under concurrent writes, and to document the required assumptions.

### 6.1 Where the race is

The pre-flight is a **read-only** check performed **before** the DDL. It
is therefore a **point-in-time** check, not a lock. Between the pre-flight
and the `CREATE UNIQUE INDEX`, another transaction may write to
`user_roles`. Two consequences:

| Race | Consequence | Severity |
|---|---|---|
| a conflicting privileged role is granted **after** the pre-flight but **before** the index is created | the `CREATE UNIQUE INDEX` itself **fails** with `23505` — the transaction aborts, nothing is applied, the operator is told to resolve the conflict and re-run | **Safe.** The failure mode is a refusal, not a false success. The index build takes a `SHARE` lock on the table, so the write and the build serialise; one of them loses. |
| an account is created **without** the base role **after** the pre-flight | the index is created successfully; the account has no `USER` row | **Not enforced by the index.** This is the base-role gap (I-1), which the index never claimed to cover — see `03-invariants-and-concurrency.md` §1.1 and §5. |

### 6.2 The required maintenance and locking assumptions

1. **The migration must run in a maintenance window.** The upgrade path
   is designed for a quiesced deployment: application writes to
   `user_roles` should be stopped while the migration runs.
2. **`CREATE UNIQUE INDEX` (not `CONCURRENTLY`) is deliberate.** The
   plain form takes a `SHARE` lock that blocks writes for the duration of
   the build and runs inside the migration's transaction, which gives the
   all-or-nothing property. `CREATE INDEX CONCURRENTLY` **cannot** run
   inside a transaction block and would leave an `indisvalid = false`
   index behind on failure — precisely the state Step 3 now refuses.
3. **The transaction must be allowed to abort.** The pre-flight raises
   exceptions; the operator must re-run after resolving the data. The
   script must be run with `ON_ERROR_STOP=1` (or through `psycopg` with
   autocommit off and the error propagated) so the failure is not
   swallowed.
4. **The advisory lock used by the application guard is a different
   mechanism.** `pg_advisory_xact_lock(0x5E0D0001)` in `app/iam.py`
   serialises the *last-active-admin* guard between application
   requests. It does **not** protect the migration and must not be
   relied upon for it.
5. **The pre-flight's reads are not `SERIALIZABLE`-isolated.** They see
   the committed state at the start of the statement. This is sufficient
   for the *conflict* check (the index build re-checks it atomically) but
   **not** for the *base-role* check (MIG05/MIG06), which is a
   point-in-time gate on legacy data only.

### 6.3 Documented operational requirement

> **The v3.4 upgrade must be performed in a maintenance window with
> application writes to the Core database stopped.** The migration is
> atomic and safe to re-run, but it is **not** designed to run
> concurrently with live role-management traffic.

This is also the substance of decision **R-05** (the Leader's instruction
to document migration lock and maintenance requirements) and it is now
recorded here and in the migration file's header.

---

## 7. Constraint equivalence — what a fresh install and an upgrade produce

| Property | Fresh v3.4 install | v3.3 → v3.4 upgrade |
|---|---|---|
| `indisunique` | `true` | `true` |
| `indisvalid` | `true` | `true` |
| `indisready` | `true` | `true` |
| target column | `user_roles (user_id)` | identical |
| predicate | the three privileged role identifiers | identical |
| `pg_get_indexdef` | one string | **the same string** (MIG09 asserts equality) |
| base `USER` role enforcement | **not** provided by the index | **not** provided by the index |

The only difference between the two paths is *how* the index is created —
in the schema file with `IF NOT EXISTS`, or in the migration with
`IF NOT EXISTS` **plus** the Step 3 catalogue verification. The
**resulting constraint is identical**; the upgrade path is additionally
*self-verifying*.

> **Note.** The fresh-install path (`schema-core-v3.4.sql`) does **not**
> carry the Step 3 verification, because the schema file creates the
> index in the same session that just created the table — there is no
> pre-existing index it could collide with. If a **fresh** install is
> ever run against a database that already has a wrongly-defined index of
> the same name, the fresh path would silently accept it. The Leader
> should be aware of this asymmetry; the **upgrade** path — which is the
> one that meets an existing database — is verified.

---

## 8. Task E verdict

| Item | Result |
|---|---|
| MIG01 — fresh v3.4 bootstrap | **PASS** |
| MIG02 — upgrade from an isolated v3.3 database with records | **PASS** |
| MIG03 — rerun and idempotency | **PASS** (3 runs, identical catalogue) |
| MIG04 — conflicting records → safe failure | **PASS** |
| MIG05 — missing `USER` → safe failure | **PASS** |
| MIG06 — zero `user_roles` rows detected | **PASS** |
| MIG07 — audit records and unrelated data preserved | **PASS** |
| MIG08 — transaction failure leaves no partial schema | **PASS** |
| MIG09 — fresh ≡ upgraded constraints | **PASS** (catalogue string equality) |
| MIG10 — rollback preserves business records | **PASS** (+ concurrency cost documented, §4) |
| MIG11 — wrongly-defined pre-existing index must not false-succeed | **PASS** *(after the M14-R1 correction)* |
| Schema correctness established from the catalogue, not from `IF NOT EXISTS` | **PASS** — §1.1, §3 |
| Pre-flight race conditions and maintenance assumptions documented | **PASS** — §6 |
| Rollback's removal of the concurrency guarantee clarified | **PASS** — §4 |
| Migration executed against a production or shared database | **NO** — disposable `sentinel_r1_test` only |
