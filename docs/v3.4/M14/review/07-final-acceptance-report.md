# M14-R1 — 07 — Final Acceptance Report

> **Milestone:** M14-R1 — Leader Review, Verification and Acceptance Gate
> **Date:** 2026-12-08
> **Prepared for:** the Project Leader's independent review
> **Status of M14 after this review:** **recommended for acceptance**, with
> three residual risks and one documented limitation carried forward.
> **M15 was NOT started.**

---

## 1. Repository and working-tree baseline

| Item | Value |
|---|---|
| Repository | `Albert-Tuan/sentinel-auth` |
| Working copy | `/run/media/thaus/Lab/1_Project/sentinel-auth/sentinel-auth` |
| Branch | `fix/admin-account-lock` |
| HEAD | `146354495185456ede844d7d52febe967c38c253` |
| Upstream | `origin/fix/admin-account-lock` — in sync, no ahead/behind |
| Stashes | **none** |
| Staged changes | **none** (`git diff --cached` empty) |
| Working-tree entries at the end of M14-R1 | **53** — 39 tracked modified + 14 untracked |
| Git integration operations executed | **none** |

Full detail: `01-working-tree-integrity.md`.

### 1.1 The attribution finding, stated plainly

> **The exact pre-M14 working-tree snapshot was never captured.** The
> M14 audit document's "pre-existing modifications" block was written
> **after** M14's own source edits and therefore cannot be a pre-M14
> snapshot. The M14-R1 review reconstructed the attribution by reversing
> M14's 126 recorded edit operations against the current tree and
> verifying the result byte-exactly against `git show HEAD:<file>`.

| Class | Files | Confidence |
|---|---|---|
| M14-modified, pre-M14 content identical to HEAD | **27** | **Exact** — the whole diff is M14's |
| M14-modified **and** carrying a pre-existing change | **11** | **Reconstructed & verified** — the M14 contribution is recoverable; the pre-existing change is not attributable from the repository alone |
| Pre-existing change that M14 did **not** touch | **3** | Preserved verbatim, untouched |
| M14-created (new) | **5** + the 8 M14 report documents | Exact |
| M14-R1-created | **1** test module + the 7 review documents | Exact |

**No fabricated "clean M14-only diff" was produced for the whole tree.**
**No pre-existing change was reverted.**

---

## 2. RBAC-01 … RBAC-16 — verification results

Every criterion was verified at **source level** (guard inspection) **and**
by test (execution). Source references are in
`02-source-level-rbac-verification.md`.

| # | Criterion | Result | Primary evidence |
|---|---|---|---|
| **RBAC-01** | Manager receives 403 from every forbidden operational mutation | **PASS** | `app/alerts.py:539, 586, 665, 724, 871` — all five write routes are `require_roles("SOC_ANALYST")`. `test_m14_rbac.py::TestRbac01ManagerForbiddenMutations` (8 tests) |
| **RBAC-02** | Manager can read alerts, evidence, timeline, policies, login history, analytics, audit logs | **PASS** | `app/alerts.py:370, 423, 436, 850`; `app/detection.py:1349, 1379`; `app/iam.py:488`; `app/login_history.py`; `app/manager.py` (5 × GET). `TestRbac02ManagerReads` (9 tests) |
| **RBAC-03** | SOC can read policies but cannot create, edit or activate them | **PASS** | `app/detection.py:1349, 1379` (read) vs `:1406, 1505, 1579` (write, `SECURITY_ADMIN` only). `TestRbac03SocPolicyAccess` (7 tests) + `test_postgres_policy_crud.py` (read **and** write halves) |
| **RBAC-04** | USER cannot access privileged endpoints | **PASS** | `require_roles(...)` on every privileged route; `TestRbac04UserIsUnprivileged` (8 parametrized) |
| **RBAC-05** | Admin cannot grant a second privileged role | **PASS** | `app/iam.py:322-327` → 409 via `app/authz.py:244-253`. `TestRbac05SeparationOfDuties` (3 tests) |
| **RBAC-06** | Concurrent privileged-role assignments cannot violate mutual exclusivity | **PASS** | The partial unique index; `TestRbac06Concurrency` (real PostgreSQL, two connections) **+ M14-R1 C01/C02** |
| **RBAC-07** | A direct DB insert of conflicting roles violates the constraint | **PASS** | `TestRbac07DatabaseConstraint` (4 tests, SQLSTATE `23505`) |
| **RBAC-08** | Admin cannot grant a privileged role to themselves | **PASS** | `app/iam.py:301-310` → 403. `TestRbac08NoSelfGrant` (2 tests) |
| **RBAC-09** | Existing sessions are revoked on actual role changes; a no-op does nothing | **PASS** | `app/iam.py:314-317` (no-op early return), `:337` (`_revoke_sessions`). `TestRbac09SessionRevocation` (4 tests) **+ M14-R1 C02/C03/C04** |
| **RBAC-10** | The `USER` base role cannot be removed | **PASS** | `app/iam.py:366-368` → 422. `TestRbac10BaseRoleIsRetained` (2 tests) |
| **RBAC-11** | Last-active-Admin protection remains intact | **PASS** *(corrected by M14-R1)* | `app/iam.py:189-233` + the new advisory lock at `:131-154`. `TestRbac11LastActiveAdmin` (3 tests) **+ M14-R1 C05/C06** |
| **RBAC-12** | Client-generated server-owned timeline events are rejected | **PASS** | `app/alerts.py:907-916`; the actor comes from `ctx` at `:925`; the empty note is refused at `:918-923`. `TestRbac12TimelineIntegrity` (5 tests, parametrized over **all eight** server-owned types) |
| **RBAC-13** | Frontend Manager pages expose no forbidden mutation controls | **PASS** | `frontend/src/app/router/policy.ts` — `ALERT_MUTATION_ROLES = [SOC_ANALYST]`, `POLICY_MUTATION_ROLES = [SECURITY_ADMIN]`; `AlertActionPanel.tsx`. `alertMutations.test.tsx`, `alertDetail.test.tsx` |
| **RBAC-14** | Manager audit-log access does not expose user-management routes | **PASS** | `policy.ts` — the `admin` section was **split** into `admin-users` (`SECURITY_ADMIN`) and `audit-logs` (`SECURITY_ADMIN`, `SECURITY_MANAGER`). `policy.test.ts` (36 tests) + `guards.test.tsx` |
| **RBAC-15** | Legacy conflicting role records are detected without destructive modification | **PASS** | The migration pre-flight refuses and changes nothing. `TestRbac15LegacyConflictsAreDetected` (2) + `TestRbac15LegacyDetection` (2) **+ M14-R1 MIG04/MIG05/MIG06** |
| **RBAC-16** | Existing bounded-context and internal-auth boundaries remain intact | **PASS** | `app/internal_auth.py`, `app/internal_client.py`, `app/internal_actions.py` are **not in the M14 diff**; `X-Internal-Secret` unchanged. `TestRbac16Boundaries` (3 tests) + `test_bounded_context_isolation.py`, `test_postgres_topology.py`, `test_postgres_auth.py` |

### 2.1 The Leader's ten specific verification points

| # | Point | Result | Reference |
|---|---|---|---|
| 1 | Manager cannot execute ordinary SOC mutations | **PASS** | `app/alerts.py:539, 586, 665, 724, 871` |
| 2 | Manager cannot execute policy mutations | **PASS** | `app/detection.py:1406, 1505, 1579` — `SECURITY_ADMIN` only |
| 3 | Manager can read audit logs without gaining IAM administration | **PASS** | `app/iam.py:479-488` (`require_roles("SECURITY_ADMIN", "SECURITY_MANAGER")`) — **only** the audit-log route; every other `/admin/*` route stays `SECURITY_ADMIN`-only |
| 4 | SOC can read policies without gaining policy-mutation rights | **PASS** | `app/detection.py:1349, 1379` read vs `:1406, 1505, 1579` write |
| 5 | USER cannot gain privileged access | **PASS** | `require_roles` on every privileged route; `TestRbac04UserIsUnprivileged` |
| 6 | Internal service authentication unchanged | **PASS** | `app/internal_auth.py` is **not in the M14 diff**; SHA-verified for `app/auth.py` |
| 7 | No alternative route, alias or generic handler bypasses the restrictions | **PASS** | The **complete** route inventory was enumerated per module (§2 of `02-source-level-rbac-verification.md`); there is no generic catch-all handler; the only `DELETE`/`POST` role-management routes are the two guarded ones |
| 8 | Actor identity and timestamps come from trusted server-side context | **PASS** | `app/alerts.py:925` — `actor_id = get_authenticated_user_id(ctx)`; the timestamp is the DB column; the client cannot supply either (`TestRbac12TimelineIntegrity::test_the_client_cannot_supply_the_actor`) |
| 9 | Whitespace-only timeline notes are rejected | **PASS** | `app/alerts.py:918-923` — `comment = (request.comment or "").strip()` then `if not comment: raise 422` |
| 10 | Existing self-service permissions remain available to privileged users | **PASS** | The `self-service` section (`/sessions`, `/devices`, `/profile`) is guarded by `access: 'authenticated'`, not by role. `TestRbac02ManagerReads` + the frontend `policy.test.ts` |

---

## 3. Concurrency results C01 … C06

All six were executed against an **isolated PostgreSQL 16** with
**independent connections and independent transactions** (a
`threading.Barrier` synchronises the two workers). Sequential requests
were explicitly **not** used as evidence.

| # | Scenario | Result | What was asserted |
|---|---|---|---|
| **C01** | Two concurrent grants of **different** privileged roles to one account | **PASS** | Exactly one grant wins; exactly one `23505`; exactly one privileged row survives |
| **C02** | Repeated / concurrent grants of the **same** privileged role | **PASS** | One row only; no duplicate; no session revocation; no audit noise |
| **C03** | A failed grant leaves roles / sessions / audit consistent | **PASS** | No role row, no session change, no audit row; the application answers **409**, not 500 |
| **C04** | A revoked session cannot continue on a privileged endpoint | **PASS** | The revoked token is rejected; the re-issued token works |
| **C05** | Concurrent removal of the last remaining active administrators | **PASS** *(after correction)* | The **final committed state** holds exactly one active `SECURITY_ADMIN`; the loser gets 409 |
| **C06** | Concurrent account-lock of the administrators | **PASS** *(after correction)* | The **final committed state** holds exactly one active `SECURITY_ADMIN`; the loser gets 409 |

**Which operations the last-admin guard covers** — established before
testing: only (a) revoking the `SECURITY_ADMIN` role
(`app/iam.py:378`) and (b) locking an account (`app/iam.py:391+`). A
lock on an ordinary `USER` is **not** blocked, and a regression test
asserts that explicitly.

---

## 4. Migration results MIG01 … MIG11

Every scenario was executed by applying the **real migration file** and
the result was inspected in the **PostgreSQL catalogue**
(`pg_index.indisunique`, `indisvalid`, `indisready`,
`pg_get_indexdef`, `pg_get_expr(indpred)`).

| # | Scenario | Result |
|---|---|---|
| **MIG01** | Fresh v3.4 bootstrap | **PASS** |
| **MIG02** | Upgrade from an isolated v3.3 database with records | **PASS** |
| **MIG03** | Rerun / idempotency (3 runs) | **PASS** — identical catalogue definition |
| **MIG04** | Conflicting privileged records → safe failure | **PASS** — no index, roles unchanged |
| **MIG05** | Missing `USER` → safe failure | **PASS** |
| **MIG06** | An account with **zero** `user_roles` rows is detected | **PASS** — the account survives |
| **MIG07** | Audit records and unrelated data preserved | **PASS** |
| **MIG08** | A transaction failure leaves no partial schema | **PASS** |
| **MIG09** | Fresh ≡ upgraded constraints | **PASS** — the catalogue **string** is identical |
| **MIG10** | Rollback preserves the business records | **PASS** — **and** the concurrency cost is asserted separately |
| **MIG11** | A wrongly-defined pre-existing index must not false-succeed | **PASS** *(after correction)* |

**Additional:** the E-07 / H-01 pre-flight correction — **PASS**
(`TestMigE07PreflightRoleIdentifiers`).

**Never** executed against a production or shared database — the review
module owns and drops a dedicated `sentinel_r1_test_m14r1`.

**Maintenance assumption (R-05):** the upgrade must run in a maintenance
window with application writes to the Core database stopped; the plain
`CREATE UNIQUE INDEX` is deliberate (it keeps the all-or-nothing
property, which `CREATE INDEX CONCURRENTLY` cannot).

---

## 5. Source references for the confirmed security invariants

| Invariant | Source reference |
|---|---|
| The privileged roles are mutually exclusive | `app/authz.py:50-70` (`BASE_ROLE`, `PRIVILEGED_ROLES`, `ALL_ROLES`, `is_privileged_role`); `app/authz.py:200-253` (`SOD_CONFLICT_STATUS`, `privileged_roles_of`, `sod_conflict_detail`, `raise_sod_conflict`) |
| The application refuses a conflicting grant with 409 | `app/iam.py:322-327` |
| The application refuses a self-grant with 403 | `app/iam.py:301-310` |
| A no-op grant has no side effect | `app/iam.py:314-317` |
| A unique-violation becomes a 409, not a 500 | `app/iam.py:157-186` (`_is_unique_violation`), `:328-341` (the `flush` / `rollback` / re-raise) |
| The `USER` base role cannot be revoked | `app/iam.py:366-368` |
| The last-active-admin guard | `app/iam.py:189-233`; the advisory lock at `:131-154`, invoked at `:221` |
| The database-level SoD backstop | `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` — the partial unique index + the Step 3 catalogue verification |
| The Manager's audit-log read, without IAM administration | `app/iam.py:479-488` |
| The Manager is excluded from every operational write | `app/alerts.py:539, 586, 665, 724, 871` |
| The SOC may read but not write policies | `app/detection.py:1349, 1379` (read) vs `:1406, 1505, 1579` (write) |
| Timeline integrity | `app/alerts.py:65-124` (the event-type vocabulary and the client/server-owned split), `:867-937` (the endpoint), `:907-916` (server-owned refusal), `:918-923` (empty-note refusal), `:925` (server-side actor) |
| The frontend's centralized capability helpers | `frontend/src/app/router/policy.ts` — `ALERT_MUTATION_ROLES`, `POLICY_MUTATION_ROLES`, `canMutateAlerts`, `canWritePolicies`, `PRIVILEGED_ROLES`, `existingPrivilegedRole`, `roleGrantConflict` |
| The frontend route split | `frontend/src/app/router/policy.ts` — `admin-users` and `audit-logs` sections |

---

## 6. E-07 and the previously unreproduced hypotheses

| Item | Substance | Class after M14-R1 | Status |
|---|---|---|---|
| **E-07** | The pre-flight did not verify that the three privileged role identifiers exist in `roles`; on such a database the pre-flight would pass, the index would be created, and every grant of the missing role would then be refused with `422 "Role is not configured"` — after the migration had reported success | **Confirmed defect** | **CORRECTED** in M14-R1 — the pre-flight now refuses with an actionable `HINT`; 2 regression tests |
| **H-01** | The same gap as E-07 | **Confirmed defect** | **CORRECTED** (H-01 and E-07 are the same item) |
| **H-02** | `user_roles.assigned_by` is a nullable FK with `ON DELETE SET NULL`; a deleted granting administrator would erase the attribution | **Out-of-scope risk** | **RECORDED, NOT IMPLEMENTED.** M14-R1 established *why* it cannot occur: **there is no user-deletion endpoint** in the whole route inventory. The `audit_logs` row already carries the actor, so the audit trail itself survives a hypothetical deletion |
| **H-03** | The Manager facade proxies to the Core and Detection services over the internal HTTP boundary, and those services might expose a write path behind it | **Accepted trade-off**; the hypothesis is **disproved** at source level | **CLOSED as "not a defect".** The facade's five routes are all `GET`; the internal client's **only** HTTP primitive is `client.get` — there is no `post`/`put`/`patch`/`delete` call in `app/manager_client.py` at all. The **live** confirmation remains on the M15 list (E-08) |

---

## 7. Confirmed defects and corrections

| # | Defect | Level | Correction | Regression test |
|---|---|---|---|---|
| **D-1** | `_guard_last_active_admin` was a **read-then-write**: two concurrent removals or locks could both observe "count = 2" and both proceed, leaving **zero** active `SECURITY_ADMIN` | Application | A transaction-scoped `pg_advisory_xact_lock(0x5E0D0001)` is now taken **before** the count — `app/iam.py:131-154`, invoked at `:221`. 55 lines. | `TestC05LastActiveAdmin::test_the_guard_takes_the_advisory_lock` + the C05/C06 final-state tests |
| **D-2** | `CREATE UNIQUE INDEX IF NOT EXISTS` is a **silent no-op** on a same-named but wrongly-defined index, so the migration could report success with the SoD backstop **absent** | Migration | A **Step 3 catalogue verification** refuses to finish unless the index is unique, valid, ready, over `user_id` and with the three privileged roles in the predicate — 131 lines | `TestMig11PreExistingWrongIndex` (3 tests) |
| **D-3** | The pre-flight did not verify the privileged role identifiers exist (**E-07 / H-01**) | Migration | A third pre-flight condition with an actionable `HINT` — included in the 131 lines above | `TestMigE07PreflightRoleIdentifiers` (2 tests) |
| **D-4** | The M14-R1 test module dropped the `public` schema of the **shared** test database, breaking the sibling PostgreSQL modules | Test infrastructure | The module now **owns a dedicated database** (`<POSTGRES_DB>_m14r1`), created and dropped by the module; it skips with an explicit NOT RUN reason if `CREATEDB` is unavailable | The combined run (`30 + 52` tests) is green |

**Nothing else was changed.** The workflow was not redesigned; the endpoint
semantics, the status codes, the audit trail, the ML behaviour and the
authentication mechanism are untouched.

---

## 8. Changed files

### 8.1 Modified by M14-R1 (4 files)

| File | Change | Size |
|---|---|---|
| `app/iam.py` | the advisory lock (D-1) | +45 lines |
| `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` | the E-07 pre-flight + the Step 3 catalogue verification (D-2, D-3) | +131 lines |
| `tests/test_m14r1_concurrency_migration_postgres.py` | the new C01–C06 / MIG01–MIG11 module; **corrected** (D-4) | new, 1135 lines |
| `docs/v3.4/M14/review/01…07-*.md` | the seven review deliverables | new |

### 8.2 Modified by M14 — not touched by M14-R1

The 27 "clean" files and the 11 "mixed" files listed in
`01-working-tree-integrity.md` §3.1 and §3.3. M14-R1 **read** them and
verified them; it **did not modify** them.

### 8.3 Pre-existing changes — preserved verbatim, not touched

`scripts/demo_scenarios.py`, `scripts/demo_seed_demo.py`,
`tests/test_demo_fixtures.py`, plus the five `entdemo_*` /
`demo_prepare_manual.py` untracked scripts.

---

## 9. Exact test commands and actual results

### 9.1 Backend — full suite

```bash
cd /run/media/thaus/Lab/1_Project/sentinel-auth/sentinel-auth
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55440 \
       POSTGRES_USER=sentinel POSTGRES_PASSWORD=<local disposable> \
       POSTGRES_DB=sentinel_r1_test
.venv/bin/python -m pytest tests/ -q -p no:randomly -rs
```

```
1721 passed, 17 skipped, 1 warning in 138.06s (0:02:18)
```

(The identical command without `-rs`, run before the test-module isolation
correction, produced `1721 passed, 17 skipped, 1 warning in 189.42s` — the
same counts, because the M14-R1 module's own tests are counted in both
runs.)

**The 17 skips** — every one is a demo-stack check, skipped because the
demo databases are not provisioned in this environment:

| Module | Count | Reason |
|---|---|---|
| `tests/test_demo_fixtures.py` | 13 | *"the demo databases are not provisioned. Start the demo stack with `scripts/demo_stack.sh start` and export `DEMO_CORE_DATABASE_URL`, `DEMO_DETECTION_DATABASE_URL` and `DEMO_ML_DATABASE_URL`."* |
| `tests/test_e2e_fixture_guards.py` | 3 | *"the demo databases are not provisioned. Export `DEMO_CORE_DATABASE_URL`, `DEMO_DETECTION_DATABASE_URL` and `DEMO_ML_DATABASE_URL` to run this check."* |
| `tests/test_e2e_fixture_target_guard.py` | 1 | *"the demo databases are not provisioned. Export `DEMO_CORE_DATABASE_URL`, `DEMO_DETECTION_DATABASE_URL` and `DEMO_ML_DATABASE_URL` to run this check."* |

> These are the **17 demo-fixture checks** the Leader allowed to remain
> deferred to M20. They are marked **NOT RUN (deferred to M20)** and are
> **not** counted as passes.

### 9.2 The M14-R1 module, alone

```bash
.venv/bin/python -m pytest tests/test_m14r1_concurrency_migration_postgres.py -q -p no:randomly
```
```
30 passed in 9.24s
```

### 9.3 The M14-R1 module together with the sibling PostgreSQL modules

```bash
.venv/bin/python -m pytest tests/test_m14r1_concurrency_migration_postgres.py \
                           tests/test_postgres_bootstrap.py \
                           tests/test_postgres_security.py -q -p no:randomly
```
```
82 passed, 1 warning in 29.15s
```

### 9.4 The M14 suites, individually

```bash
.venv/bin/python -m pytest tests/test_m14_rbac.py -q -p no:randomly
```
```
63 passed, 1 warning in 2.91s
```

```bash
.venv/bin/python -m pytest tests/test_m14_separation_of_duties_postgres.py -q -p no:randomly
```
```
12 passed in 3.85s
```

```bash
.venv/bin/python -m pytest tests/test_rbac.py -q -p no:randomly
```
```
54 passed, 1 warning in 2.49s
```

### 9.5 Frontend

```bash
cd frontend
export PATH=/usr/bin:$PATH        # Node v22.23.1
npm run test -- --run
```
```
Test Files  20 passed (20)
     Tests  295 passed (295)
  Duration  31.52s
```

```bash
npm run typecheck     # tsc -b --noEmit   → exit 0
npm run lint          # eslint .          → exit 0
npm run build         # vite build        → exit 0, "✓ built in 3.12s"
```

### 9.6 A reproducibility finding

`tests/test_postgres_security.py` **fails in isolation** (7 failed, 24
passed, 5 errors) because it does not create the schema it uses — it
depends on `tests/test_postgres_bootstrap.py` having done so. This is a
**pre-existing** test-infrastructure fragility, **not** an M14 or M14-R1
defect; it is invisible in the full-suite run because of the alphabetical
order. It is reported for the Leader's decision and was **not** changed.

### 9.7 Not run

| Item | Status | Reason |
|---|---|---|
| Browser E2E | **NOT RUN** | deferred to M20, explicitly marked |
| The 17 demo-fixture checks | **NOT RUN** | deferred to M20, explicitly marked (§9.1) |
| The live Manager-token verification of H-03 (E-08) | **NOT RUN** | the live stack was not brought up for the review; the static verification is complete and the live confirmation stays on the M15 list |

---

## 10. Remaining limitations and residual risks

### 10.1 Limitations of this review

| # | Limitation | Impact |
|---|---|---|
| L-1 | The pre-M14 working-tree snapshot was never captured | the M14 attribution is exact for 27 files, reconstructed for 11, and non-existent for 3. A clean whole-tree M14-only diff cannot be produced honestly |
| L-2 | H-03 was verified **statically**, not live | the static evidence is strong (no write verb exists in the client), but a live run would be conclusive |
| L-3 | Browser E2E and the 17 demo-fixture checks were not run | the deferred-to-M20 items; the backend and frontend unit suites are green |
| L-4 | `tests/test_postgres_security.py` has a pre-existing order dependency | a reader running one module in isolation sees failures that do not exist in the full suite |
| L-5 | The M14-R1 module needs `CREATEDB` | without it, the concurrency/migration verification is **NOT RUN** (with an explicit reason) rather than destructive |
| L-6 | The repository-wide `0777` file mode | not an M14 artefact, not a security issue, not corrected — out of scope; recorded for the Leader |

### 10.2 Residual risks carried forward (unchanged from M14, confirmed by this review)

| ID | Risk | Status |
|---|---|---|
| **R-01** | A single `SECURITY_ADMIN` can create a second account, grant it a privileged role and act through it — the SoD rule constrains **one account at a time**, not **one administrator at a time** | **RECORDED.** Not redesigned (Leader decision R-01). Recommended for the M15/M16 review |
| **R-02** | The Manager's write surface is empty in M14 | **RECORDED as intentional.** M15 adds the explicit policy-review write access; M16 adds the explicit alert-review write access and the D04 closure confirmation. **The Manager is not, and will not be, a role without write operations** |
| **R-03** | The 409 message names the account's existing privileged role | **ACCEPTED** — the caller is already a `SECURITY_ADMIN` who may read the directory and the audit logs anyway |
| **R-04** | The rule is enforced per **account**, not per **person** | **ACCEPTED** — the model has no notion of account ownership |
| **R-05** | The index takes a `SHARE` lock during the build | **ACCEPTED** and now documented (`04-migration-verification.md` §6.2) |
| **R-06** | The frontend re-states the backend's role tables | **ACCEPTED** (Leader decision R-06) — the backend remains authoritative |
| **R-07** | The `escalated` marker has no writer | **RECORDED.** The marker stays server-owned; no escalation endpoint was introduced (Leader decision F-08); the business decision is deferred to M16 |
| **NEW-1** | The **base-role** invariant (every account has `USER`) is enforced **only at the application level**. The partial unique index does **not** enforce it and was never claimed to | **PROPOSED, NOT IMPLEMENTED.** The minimum design (a deferred constraint trigger) and its impact are in `03-invariants-and-concurrency.md` §5. It is an architectural change and was **not** introduced without the Leader's approval |
| **NEW-2** | The migration's pre-flight is a point-in-time gate. A conflicting grant that lands **after** the pre-flight makes the index build itself fail (safe), but an account created **without** `USER` after the pre-flight is not caught by the index | **DOCUMENTED** in `04-migration-verification.md` §6.2 — the maintenance-window requirement |

---

## 11. Review bundle location

```
/tmp/m14r1_bundle/
```

| Path | Contents |
|---|---|
| `README.md` | the bundle guide, the attribution limitations, the reproduction commands |
| `attribution.json` | the machine-readable file-by-file attribution |
| `diff/m14-clean-base.patch` | the M14 change for the **27** files whose pre-M14 content was byte-identical to HEAD — **exact** |
| `diff/m14-mixed-attribution.patch` | the **whole-tree** diff for the **11** mixed files — **includes** the pre-existing change; the M14 contribution is recoverable, the pre-existing one is not attributable |
| `diff/m14r1-correction-iam-last-admin-lock.patch` | D-1 |
| `diff/m14r1-correction-migration-preflight-and-catalogue.patch` | D-2 + D-3 |
| `migration/001-separation-of-duties.sql` | the **actual** M14 migration (M14-R1 corrected) |
| `schema/schema-core-v3.4.sql` | the fresh-install schema |
| `tests/` | the three M14/M14-R1 test modules |
| `code/` | the modified authorization code (backend + frontend) |
| `reports/` | the **original** eight M14 reports |
| `evidence/` | the raw test output, the skip reasons, the environment versions |

**Excluded** (as required): database dumps, environment secrets,
credentials, tokens, real user information, the unrelated working-tree
changes, dependency directories, binary ML artefacts.

The seven M14-R1 review reports live in the repository at
`docs/v3.4/M14/review/`.

---

## 12. Recommended Git integration strategy

> **Proposal only. No Git operation was executed by M14-R1.**

### 12.1 Step 1 — preserve everything, without touching the branch

```bash
git bundle create ../m14-worktree-snapshot.bundle --all   # read-only on the working tree
git diff HEAD > ../m14-worktree-tracked.patch
tar czf ../m14-untracked-$(date +%Y%m%d).tar.gz docs/v3.4/ \
    frontend/src/test/SignedInHarness.tsx infra/postgres/migrations/ \
    infra/postgres/schema-core-v3.4.sql scripts/demo_prepare_manual.py \
    scripts/entdemo_*.py scripts/entdemo_stack.sh tests/test_m14_rbac.py \
    tests/test_m14_separation_of_duties_postgres.py \
    tests/test_m14r1_concurrency_migration_postgres.py
```

A `git bundle` is read-only on the working tree. **`git stash` would be
wrong** — it mutates the tree and would destroy the attribution evidence.

### 12.2 Step 2 — establish the v3.4 baseline as a **new branch**

```bash
git switch -c feature/v3.4-m14-baseline
git add -A
git commit -m "chore(v3.4): the M14 baseline — RBAC hardening and Separation of Duties"
```

This **preserves** every pre-existing change inside the baseline commit
rather than pretending it did not exist. `fix/admin-account-lock` stays
frozen as the historical v3.3 release candidate.

### 12.3 Step 3 — make the M14 work reviewable

* **(a) One honest baseline commit** — everything, with the M14 patch
  attached for review (already delivered in the bundle). **Recommended.**
* **(b) Two commits** — the reconstructed pre-M14 state, then the M14
  patch on top. Better for reviewability, but it **rewrites** reconstructed
  content into history and therefore needs the Leader's explicit approval.

### 12.4 What M14-R1 explicitly did **not** do

| Operation | Executed? |
|---|---|
| `git commit` / `git push` | **No** |
| `git merge` / `git rebase` | **No** |
| `git stash` (push / pop / drop) | **No** |
| `git checkout` / `git switch` | **No** |
| `git reset` / `git clean` | **No** |
| Any revert of a pre-existing change | **No** |
| Any deployment | **No** |

---

## 13. Final M14 status recommendation

> **The M14-R1 review recommends that the Project Leader accept M14.**
> This is a recommendation, **not** an acceptance — the acceptance
> decision belongs to the Project Leader alone.

### 13.1 The evidence base

| Dimension | Result |
|---|---|
| RBAC-01 … RBAC-16 | **16 / 16 PASS** |
| The ten specific verification points | **10 / 10 PASS** |
| C01 … C06 | **6 / 6 PASS** (two required corrections, both applied with regression tests) |
| MIG01 … MIG11 | **11 / 11 PASS** (two required corrections, both applied with regression tests) |
| The seven SoD invariants | **7 / 7 PASS** at the application level; the base-role invariant is application-level only and is reported as such |
| Backend full suite | **1721 passed, 17 skipped** (the 17 are the demo-stack checks, deferred to M20) |
| Frontend suite | **295 passed** |
| Typecheck / Lint / Build | **exit 0 / exit 0 / exit 0** |
| The six modified baseline assertions | **all legitimate; 0 tests deleted; 2 strengthened; 1 became a pair; 1 new test added** |
| ML, features, scoring, weights, thresholds | **unchanged** — `app/ml.py`, `app/auth.py` and the ML schema are SHA-verified byte-identical to HEAD |
| Authentication mechanism and internal trust boundaries | **unchanged** — not in the M14 diff |
| M15–M20 | **not implemented** — no approval endpoint, no review endpoint, no escalation endpoint, no new role, no new lifecycle state |

### 13.2 The conditions attached to the recommendation

1. **The two corrections (D-1, D-2) must be in the accepted baseline** —
   both are in the current working tree and both carry regression tests.
2. **The base-role invariant must be recorded as application-level only**
   (NEW-1). If the Leader wants it enforced at the database level, the
   deferred-constraint-trigger design in `03-invariants-and-concurrency.md`
   §5 should be scheduled — **it was deliberately not implemented without
   approval.**
3. **The v3.4 upgrade must run in a maintenance window** (R-05, NEW-2).
4. **This branch is not the governance release.** F-09 (direct Admin
   activation) and F-10 (direct SOC closure) are deferred by design; the
   Manager's policy-review write arrives in **M15** and the alert-review
   write and closure confirmation in **M16**.
5. **The attribution limitation must travel with the baseline** (L-1). The
   M14 patch is exact for 27 files, reconstructed for 11, and absent for 3.

### 13.3 What M14-R1 did **not** do

* It did **not** start M15.
* It did **not** create a policy lifecycle state, an approval endpoint, a
  review endpoint or an escalation endpoint.
* It did **not** introduce a new role or a role-approval workflow.
* It did **not** change any ML model, feature, formula, weight or
  threshold.
* It did **not** modify unrelated business logic.
* It did **not** reset the repository or any database.
* It did **not** commit, push, merge, rebase, stash or deploy.
* It did **not** execute any migration against a production or shared
  database.
* It did **not** expose any credential, token, personal information, OTP
  or secret.

**M14-R1 stops here.** The review is delivered; the acceptance decision
and the M15 implementation prompt belong to the Project Leader.
