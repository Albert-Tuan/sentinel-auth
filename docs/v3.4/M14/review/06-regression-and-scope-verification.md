# M14-R1 — 06 — Regression, ML Integrity and Scope Verification

> **Milestone:** M14-R1 — Leader Review, Verification and Acceptance Gate
> **Date:** 2026-12-08
> **Scope:** Task G (ML and scope integrity) + Task H (test verification)
> **Verdict:** **PASS** — M14 changed no ML behaviour and no authentication
> mechanism; the full backend and frontend suites are green.

---

## 1. Environment

| Component | Version / value |
|---|---|
| OS | Linux 7.3.6-200.fc44.x86_64 |
| Python | 3.12 (project venv `.venv`) |
| pytest | 9.2.0 |
| PostgreSQL | 16 (isolated container, `127.0.0.1:55440`) |
| Test database | `sentinel_r1_test` (disposable) |
| M14-R1 dedicated database | `sentinel_r1_test_m14r1` (created and dropped by the review module) |
| Node.js | **v22.23.1** (`/usr/bin/node`) for the frontend suite |
| npm | 10.9.8 |
| Frontend framework | React 18 + Vite + Vitest |

> **A Node.js version note, recorded because it affects reproducibility.**
> The first frontend run used the default `node` on `PATH`
> (`/home/thaus/.local/node/bin/node`, **v24.22.1**) and produced
> **17 failed / 278 passed** with `TypeError: RequestInit: Expected signal
> ("AbortSignal {}") to be an instance of AbortSignal` — a **known
> incompatibility between Node 24's `undici` and the React Router version
> this project pins**, entirely unrelated to M14. The suite was re-run on
> the project's Node 22 line (`/usr/bin/node`, v22.23.1), which is the
> version the project is developed against, and it is **fully green**
> (§3.2). The Node 24 result is recorded here rather than hidden.

---

## 2. ML and scope integrity (Task G)

### 2.1 Method

Two independent lines of evidence:

1. **SHA-256 comparison** of every ML-relevant file against its `HEAD`
   version — the content is provably identical, not merely "reviewed and
   looked fine".
2. **Source diff review** of every file that *was* modified, to confirm the
   modification touched only authorization and not any scoring path.

### 2.2 The six-feature input contract

`app/ml.py:46-53` defines the contract:

```python
FEATURE_FIELDS = (
    "hour_of_day",
    "fail_count_24h",
    "ip_change_rate_7d",
    "new_device",
    "average_login_interval_seconds",
    "deviation_score",
)
```

`app/detection.py:337-356` (`build_features`) constructs **exactly** those
six keys, in the canonical order.

**Evidence that M14 changed neither:**

| Artefact | SHA-256 (working tree) | SHA-256 (`git show HEAD:<file>`) | Identical? |
|---|---|---|---|
| `app/ml.py` | `cbd3a76a270f6e682c8dc10fbac4c7a98a1ac7146cdb61c6f077ee51d2c023c6` | `cbd3a76a270f6e682c8dc10fbac4c7a98a1ac7146cdb61c6f077ee51d2c023c6` | **YES** |
| `app/detection.py` | *modified* — see §2.4 | — | route guards only |

`app/ml.py` — the ML service's contract, the request/response models, the
feature validation, the inference call and the model registry — is
**byte-identical to HEAD**. The six-feature contract therefore cannot have
changed.

### 2.3 The full Task G checklist

| Item the Leader asked about | Evidence | Result |
|---|---|---|
| **Six-feature input contract** | `app/ml.py` byte-identical to HEAD; `FEATURE_FIELDS` unchanged | **PASS** |
| **Feature construction semantics** | `app/detection.py::build_features` unchanged — the diff of `app/detection.py` touches **only** the two policy read routes (`app/detection.py:1349, 1379`) and their docstrings; `build_features` at `:337-420` is not in the diff | **PASS** |
| **Rule evaluation and normalization** | `app/detection.py` — not in the diff | **PASS** |
| **Risk scoring formulas** | `app/detection.py` — not in the diff; the risk thresholds are not touched | **PASS** |
| **ML inference behaviour** | `app/ml.py` byte-identical | **PASS** |
| **ML model artifacts** | no artifact was retrained, replaced or reloaded. No `.joblib` / `.pkl` / `.onnx` artifact is tracked or modified by the M14 working tree — the only matches in the repository are inside `.venv/site-packages` test data, which is not part of the project | **PASS** |
| **Existing authentication mechanism** | `app/auth.py` SHA-256 `0deadea5ad218ecf37cffb5ef8e4462317422d5c32134e3298deb4a9816416e3` — **byte-identical to HEAD**. The opaque-token model, the Argon2id hashing, the refresh rotation, the MFA flow and the session model are all untouched | **PASS** |
| **Internal trust boundaries** | `app/internal_auth.py`, `app/internal_client.py`, `app/internal_actions.py` — **not in the diff**. The `X-Internal-Secret` boundary is unchanged | **PASS** |
| **ML service schema** | `infra/postgres/schema-ml-service-v3.3.sql` SHA-256 `5ca136f085235d059d5dfdeed5905e7b5b8c22f465719dee09a7aa1dac56456b` — **byte-identical to HEAD** | **PASS** |

### 2.4 The complete `app/detection.py` diff

The whole diff is **34 changed lines**, and every one of them is a route
guard or a docstring:

```
-    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN", "SECURITY_MANAGER")),
+    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN", "SECURITY_MANAGER", "SOC_ANALYST")),
```
× 2 (the two policy **read** routes), plus the accompanying docstrings.

The three policy **write** routes (`app/detection.py:1406, 1505, 1579`) are
**not** in the diff — their guards are unchanged.

**No scoring code, no rule evaluation, no feature construction and no
threshold appears anywhere in the M14 diff.**

### 2.5 Focused regression tests for the Detection and ML contracts

| Suite | Result |
|---|---|
| `tests/test_detection_soc_completion.py` | **PASS** (in the full run) — the module that carries the timeline-integrity assertions |
| `tests/test_core_analytics.py` | **PASS** — the analytics contract |
| `tests/test_manager_live_integration.py` | **PASS** — the Manager facade, including its ML-stat read |
| `tests/test_postgres_bootstrap.py` | **PASS** — the ML seed state and the model-version indexes |

The M14 change to `tests/test_detection_soc_completion.py` was **one**
assertion — the escalation marker (see §4.3). It changes the *expected
status code* of a timeline POST; it does not touch any detection logic.

### 2.6 The scope boundary, verified

| The Leader's prohibition | Verified how | Result |
|---|---|---|
| No Policy Approval Workflow | no approval endpoint, no approval state, no approval column; `app/detection.py` write routes unchanged | **PASS** |
| No Alert Review Workflow | no review endpoint, no review state; `app/alerts.py` write routes are `SOC_ANALYST`-only | **PASS** |
| No escalation endpoint | `app/alerts.py` route inventory unchanged — no new route | **PASS** |
| No new roles / role-approval workflow | `app/authz.py::ALL_ROLES` is exactly `{USER, SECURITY_ADMIN, SOC_ANALYST, SECURITY_MANAGER}` | **PASS** |
| No ML model / feature / formula / weight / threshold change | §2.2, §2.3, §2.4 | **PASS** |
| No unrelated business logic modified | the only non-M14-adjacent diffs are the demo-stack and bootstrap scripts, which were **pre-existing** changes preserved verbatim (`01-working-tree-integrity.md` §3.4) and the v3.3→v3.4 schema filename | **PASS** |
| No repository or database reset | no `git reset`, `git clean`, `git checkout`, `git stash`; the test databases are disposable and are recreated per run | **PASS** |
| No commit / push / merge / rebase / stash / deploy | none executed — `01-working-tree-integrity.md` §8.4 | **PASS** |
| No destructive command against an existing database | the M14-R1 module now owns a **dedicated** database and drops only that one | **PASS** |
| No credential, token, personal information, OTP or secret exposed | the review deliverables contain no credential; the test password is a per-run local throwaway; the bundle excludes environment files | **PASS** |

---

## 3. Test verification (Task H)

### 3.1 Backend — full suite

**Command**

```bash
cd /run/media/thaus/Lab/1_Project/sentinel-auth/sentinel-auth
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55440 \
       POSTGRES_USER=sentinel POSTGRES_PASSWORD=<local disposable> \
       POSTGRES_DB=sentinel_r1_test
.venv/bin/python -m pytest tests/ -q -p no:randomly -rs
```

**Result**

```
1721 passed, 17 skipped, 1 warning in 138.06s (0:02:18)
```

The same command without `-rs`, run before the test-module isolation
correction described in §3.6, produced the identical counts:

```
1721 passed, 17 skipped, 1 warning in 189.42s (0:03:09)
```

**The 17 skips — the complete list, with their reasons.** Every skip is a
**demo-stack** check, skipped because the demo databases were not
provisioned in this environment:

| Module | Count | Reason (verbatim) |
|---|---|---|
| `tests/test_demo_fixtures.py` | 13 | *"the demo databases are not provisioned. Start the demo stack with `scripts/demo_stack.sh start` and export `DEMO_CORE_DATABASE_URL`, `DEMO_DETECTION_DATABASE_URL` and `DEMO_ML_DATABASE_URL`."* |
| `tests/test_e2e_fixture_guards.py` | 3 | *"the demo databases are not provisioned. Export `DEMO_CORE_DATABASE_URL`, `DEMO_DETECTION_DATABASE_URL` and `DEMO_ML_DATABASE_URL` to run this check."* |
| `tests/test_e2e_fixture_target_guard.py` | 1 | *"the demo databases are not provisioned. Export `DEMO_CORE_DATABASE_URL`, `DEMO_DETECTION_DATABASE_URL` and `DEMO_ML_DATABASE_URL` to run this check."* |

> **These are the 17 demo-fixture checks the Leader's Task H explicitly
> allows to remain deferred to M20.** They are recorded here as
> **NOT RUN (deferred to M20)**, and they are marked as such — they are
> **not** counted as passes and are **not** folded into the 1721.

**Browser E2E: NOT RUN** — the browser-driven end-to-end suite was not
executed in M14-R1. It remains deferred to M20, explicitly marked.

### 3.2 Frontend

**Command**

```bash
cd /run/media/thaus/Lab/1_Project/sentinel-auth/sentinel-auth/frontend
export PATH=/usr/bin:$PATH      # Node v22.23.1
npm run test -- --run
```

**Result**

```
Test Files  20 passed (20)
     Tests  295 passed (295)
  Start at  00:45:07
  Duration  31.52s
```

### 3.3 Frontend typecheck, lint, production build

**Commands and results**

| Check | Command | Exit code | Output |
|---|---|---|---|
| Typecheck | `npm run typecheck` (`tsc -b --noEmit`) | **0** | no diagnostics |
| Lint | `npm run lint` (`eslint .`) | **0** | no findings |
| Production build | `npm run build` (`vite build`) | **0** | `✓ built in 3.12s` — `dist/assets/index-Bp07sdf3.js 422.09 kB │ gzip: 124.36 kB` |

### 3.4 Focused M14 suites — run individually

Each suite was additionally run **on its own**, to prove that no result
depends on the order in which the suite happens to be executed.

| Suite | Result |
|---|---|
| `tests/test_m14_rbac.py` | **63 passed** in 2.91s |
| `tests/test_m14_separation_of_duties_postgres.py` | **12 passed** in 3.85s |
| `tests/test_m14r1_concurrency_migration_postgres.py` | **30 passed** in 10.20s |
| `tests/test_rbac.py` | **54 passed** in 2.49s |
| `tests/test_core_iam_extensions.py` | **PASS** (in the full run) |

### 3.5 The PostgreSQL module ordering dependency — a finding

While running the M14 suites, M14-R1 discovered that
`tests/test_postgres_security.py` **depends on another module having run
first**. In isolation it produces **7 failed, 24 passed, 5 errors** — with
**no M14-R1 module involved at all**:

```bash
$ pytest tests/test_postgres_security.py -q
7 failed, 24 passed, 1 warning, 5 errors in 7.38s

$ pytest tests/test_postgres_bootstrap.py tests/test_postgres_security.py -q
52 passed, 1 warning in 20.48s
```

**Cause.** `tests/test_postgres_security.py` does **not** create the
schema it uses; it expects the three canonical schemas (Core, Detection,
ML) to be present. `tests/test_postgres_bootstrap.py` creates them
(`_bootstrap_schemas()` → `DROP SCHEMA public CASCADE` + the three schema
files). The full-suite run is green because `test_postgres_bootstrap.py`
sorts **before** `test_postgres_security.py` alphabetically.

**Classification:** a **pre-existing test-infrastructure fragility**, not an
M14 defect and not an M14-R1 defect. It is reported here because the
Leader asked for exact commands and real results, and a reader who runs a
single module would otherwise see failures that do not exist.

**M14-R1 did not change `tests/test_postgres_security.py`'s provisioning
model** — that would be an unrelated change to an existing test's
architecture, outside the M14-R1 scope. It is reported for the Leader's
decision.

### 3.6 A defect M14-R1 found **in its own new test module** — corrected

The first version of `tests/test_m14r1_concurrency_migration_postgres.py`
dropped and recreated the **`public` schema** of the **shared** test
database — the same pattern the pre-existing M14 module uses. Because the
module needs a pristine database, it destroyed the schema that the sibling
PostgreSQL modules depend on, and a combined run showed
`8 failed, 44 passed, 14 errors`.

**Correction.** The module now **owns a dedicated database**:

* it creates `sentinel_r1_test_m14r1` (a `CREATE DATABASE` against the
  configured server) at module start;
* it drops that database again in the module teardown;
* the **configured** database is never modified;
* if the role has no `CREATEDB` privilege, the module **skips with an
  explicit "NOT RUN" reason** rather than falling back to the destructive
  behaviour.

**Verification after the correction**

```bash
$ pytest tests/test_m14r1_concurrency_migration_postgres.py -q
30 passed in 10.20s

$ pytest tests/test_m14r1_concurrency_migration_postgres.py \
           tests/test_postgres_bootstrap.py \
           tests/test_postgres_security.py -q
82 passed, 1 warning in 29.15s
```

The module is now **order-independent** with respect to its siblings.

---

## 4. The six modified baseline assertions

The Leader asked for the before/after intent of each modified baseline
assertion and why the modification is legitimate. **No test was deleted**,
and coverage was **strengthened**, never weakened.

### 4.1 `tests/test_rbac.py` — assertion 1 of 2

| | |
|---|---|
| **Before** | `test_acknowledge_security_manager_allowed` — asserted `POST /alerts/{id}/acknowledge` returns **200** for the `SECURITY_MANAGER` |
| **After** | `test_acknowledge_security_manager_forbidden` — asserts **403**, with a docstring naming M14 / D01 |
| **Why legitimate** | The old assertion encoded the **defect** F-01 (the Manager held the SOC's operational write rights). D01 reverses it. Keeping the old assertion would have made the suite contradict the approved matrix. |
| **Coverage** | Not weakened — the test still exercises the same endpoint with the same role; only the **expected direction** of the authorisation changed, and the reason is documented in the test itself. |

### 4.2 `tests/test_rbac.py` — assertion 2 of 2

| | |
|---|---|
| **Before** | `test_get_policies_soc_analyst_forbidden` — asserted `GET /policies` returns **403** for the `SOC_ANALYST` |
| **After** | `test_get_policies_soc_analyst_allowed` — asserts **200** |
| **Why legitimate** | The old assertion encoded the defect F-05 (the analyst could not see the rule that produced the alert). D09 grants the read. |
| **Coverage** | Not weakened — the **write** half is asserted separately in `tests/test_postgres_security.py` (the activation attempt still expects 403) and in `tests/test_postgres_policy_crud.py` (the edit attempt still expects 403). The read/write split is now covered on **both** sides. |

### 4.3 `tests/test_detection_soc_completion.py` — the escalation marker

| | |
|---|---|
| **Before** | `test_timeline_accepts_the_escalation_marker` — asserted a client **may** post `escalated` and that the response carries `event_type == "escalated"` |
| **After** | `test_timeline_rejects_the_escalation_marker` — asserts **400** and that the detail contains `"server-owned"` |
| **Why legitimate** | This was the client-side forgery F-04. The marker is now server-owned; the **vocabulary** is unchanged (`escalated` is still a legal timeline event, still a legal DB CHECK value, still counted by the analytics — decision F-11). Only the **writer** changed. |
| **Coverage** | Not weakened — the test was **renamed and its expectation inverted**, and it now asserts the *reason* is present in the error message. The test was not deleted. |

### 4.4 `tests/test_postgres_security.py` — the SOC's policy access

| | |
|---|---|
| **Before** | `test_a_soc_analyst_cannot_activate_a_policy` — the body only asserted `GET /policies` → **403** |
| **After** | the same test now asserts `GET /policies` → **200**, **and** then attempts `POST /policies/{id}/activate` and asserts **403** |
| **Why legitimate** | D09 grants the read; D01/D09 do **not** grant the write. The old body could not distinguish "the SOC may not read" from "the SOC may not write" — it only tested the read. |
| **Coverage** | **Strengthened** — the test now asserts **both** halves of the split. This is the clearest example of a baseline assertion that became *stronger*, not weaker. |

### 4.5 `tests/test_postgres_policy_crud.py` — the SOC's policy detail

| | |
|---|---|
| **Before** | `test_a_soc_analyst_cannot_read_the_detail` — asserted `GET /policies/{id}` → **403** |
| **After** | split into **two** tests: `test_a_soc_analyst_can_read_the_detail` (**200**) and a **new** `test_a_soc_analyst_cannot_edit_the_detail` (**403**) |
| **Why legitimate** | Same reason as §4.2 — the read is now permitted (D09). |
| **Coverage** | **Strengthened** — one test became **two**, and the write half is now asserted where it previously was not. |

### 4.6 `tests/test_core_iam_extensions.py` — the role grant

| | |
|---|---|
| **Before** | `test_security_admin_can_list_assign_and_audit` granted `SECURITY_ADMIN` to the shared `user` fixture, which **already holds `SOC_ANALYST`** |
| **After** | the same test creates a **separate plain account** (`grant_target`, holding only `USER`) and grants the role to it. A **new** test `test_security_admin_cannot_grant_a_second_privileged_role` asserts that granting `SECURITY_ADMIN` to the `SOC_ANALYST`-carrying account returns **409** with `"Separation of Duties"` in the detail |
| **Why legitimate** | The old grant was **illegal under D03** — it granted a second privileged role to an account that already held one. Under M14 that request is correctly refused with a 409, so the old test could not have kept its original shape. The **fixture** was changed, not the rule; the rule is now asserted separately and explicitly. |
| **Coverage** | **Strengthened** — a new test covers the conflict path that did not exist before. |

### 4.7 Summary

| Metric | Value |
|---|---|
| Baseline assertions modified | **6** |
| Baseline tests **deleted** | **0** |
| Baseline tests that became **stronger** (both halves of a split asserted) | **2** (§4.4, §4.5) |
| Baseline tests that became a **pair** (one test → two) | **1** (§4.6) |
| Tests **added** by the modification | **1** (§4.6) |
| Tests whose expected direction was **reversed** | **3** (§4.1, §4.2, §4.3) |
| Modifications whose reason is documented in the test itself | **6 / 6** |

The three reversals are all consequences of an **explicitly approved M14
decision** (D01, D09, Step E). None of them removes an assertion.

---

## 5. Task G / Task H verdict

| Item | Result |
|---|---|
| Six-feature input contract unchanged | **PASS** — `app/ml.py` byte-identical |
| Feature construction semantics unchanged | **PASS** |
| Rule evaluation and normalization unchanged | **PASS** |
| Risk scoring formulas unchanged | **PASS** |
| ML inference behaviour unchanged | **PASS** |
| ML model artifacts unchanged | **PASS** |
| Existing authentication mechanism unchanged | **PASS** — `app/auth.py` byte-identical |
| Internal trust boundaries unchanged | **PASS** |
| Focused Detection / ML regression tests | **PASS** — §2.5 |
| No retraining, no scoring change | **PASS** |
| Backend full suite | **PASS** — 1721 passed, 17 skipped |
| Backend skip reasons reported | **PASS** — §3.1 (all 17 are the demo-stack checks) |
| Backend authorization tests | **PASS** |
| PostgreSQL Separation-of-Duties tests | **PASS** — 12 + 30 |
| PostgreSQL migration tests | **PASS** — 30 (MIG01–MIG11 + E-07) |
| PostgreSQL security tests | **PASS** in the full suite (§3.5 records the pre-existing ordering dependency) |
| Frontend authorization tests | **PASS** — 295/295 |
| Typecheck | **PASS** — exit 0 |
| Lint | **PASS** — exit 0 |
| Production build | **PASS** — exit 0 |
| Browser E2E | **NOT RUN** — deferred to M20, explicitly marked |
| 17 demo-fixture checks | **NOT RUN** — deferred to M20, explicitly marked (§3.1) |
| Overlapping runs combined into one misleading total | **NO** — each run is reported separately with its own command |
