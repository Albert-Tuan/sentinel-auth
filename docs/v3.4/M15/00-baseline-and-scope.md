# M15 — 00 — Baseline and Scope

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Date:** 2026-12-08
> **Phase:** **PRE-IMPLEMENTATION BASELINE** — written before any source modification
> **Authority:** the Project Owner approved D01–D10.
> **Gate:** M15 source modifications are **BLOCKED** until the Project
> Leader confirms M14 acceptance after reviewing the M14-R1 bundle.
>
> **This document is the M15 baseline record. It exists so that the M15
> attribution is exact and so that the M14 baseline-attribution mistake is
> not repeated.**

---

## 1. The gate

The M15 task states:

> *"Do not begin source modifications until the Project Leader has confirmed
> M14 acceptance after reviewing the supplied M14-R1 bundle. Before that
> confirmation, you may perform read-only preparation for M15."*

**Current state:** the Project Leader's M14 decision is **CONDITIONAL
PASS**. M14-R1 has been delivered (`docs/v3.4/M14/review/01…07` +
`/tmp/m14r1_bundle/`). **The independent source-level acceptance has NOT
been confirmed.**

| Phase | Status |
|---|---|
| Read-only inspection of the repository | **DONE** — §4, §5 |
| Pre-M15 baseline documentation | **DONE** — this document |
| Source modification of any kind | **NOT STARTED — BLOCKED on the gate** |
| Migration / schema / model / endpoint / frontend work | **NOT STARTED — BLOCKED** |
| M15 tests | **NOT STARTED — BLOCKED** |

**What this document contains** and **what it does not**: it records the
baseline that the implementation will be measured against. It proposes
design decisions for the Leader to review (§6) but implements **nothing**.

---

## 2. Repository baseline

| Item | Value |
|---|---|
| Repository | `Albert-Tuan/sentinel-auth` |
| Working copy | `/run/media/thaus/Lab/1_Project/sentinel-auth/sentinel-auth` |
| Branch | `fix/admin-account-lock` |
| HEAD | `146354495185456ede844d7d52febe967c38c253` |
| HEAD subject | `docs(hotfix): say plainly which commit of the branch is the release candidate` |
| HEAD date | 2026-12-04 01:37:00 +0700 |
| Upstream | `origin/fix/admin-account-lock` — in sync (no ahead/behind) |
| Stashes | **none** |
| Staged changes | **none** (`git diff --cached` empty) |
| Backend version | `app/main.py:98` — `version="3.3.0"` |
| Frontend version | `frontend/package.json` — `0.1.0` |
| Worktrees | 1 |
| Submodules | none |

> **The baseline is the CURRENT WORKING TREE, not the old HEAD.** The
> working tree contains the pre-existing user changes, M14 and M14-R1.
> The M15 implementation starts from **this** state, not from
> `1463544`.

---

## 3. Working-tree inventory

### 3.1 Tracked, modified — **39 files**

```
Dockerfile
app/alerts.py
app/authz.py
app/detection.py
app/iam.py
frontend/src/app/router/guards.test.tsx
frontend/src/app/router/policy.test.ts
frontend/src/app/router/policy.ts
frontend/src/features/admin/iam.test.tsx
frontend/src/features/admin/pages/UserManagementPage.tsx
frontend/src/features/alerts/alertDetail.test.tsx
frontend/src/features/alerts/alertMutations.test.tsx
frontend/src/features/alerts/components/AlertActionPanel.tsx
frontend/src/features/policies/components/PolicyEditor.tsx
frontend/src/features/policies/pages/PolicyDetailPage.tsx
frontend/src/features/policies/pages/PolicyListPage.tsx
frontend/src/features/policies/policies.test.tsx
frontend/src/features/policies/policyEditorHotfix.test.tsx
frontend/src/test/fixtures.ts
frontend/src/test/renderApp.tsx
infra/postgres/init/00-init-databases.sh
scripts/ci_bootstrap_demo_databases.sh
scripts/ci_bootstrap_postgres.sh
scripts/demo_scenarios.py
scripts/demo_seed_demo.py
scripts/demo_stack.sh
tests/test_core_analytics.py
tests/test_core_iam_extensions.py
tests/test_demo_fixtures.py
tests/test_detection_soc_completion.py
tests/test_full_system_e2e.py
tests/test_manager_live_integration.py
tests/test_postgres_auth.py
tests/test_postgres_bootstrap.py
tests/test_postgres_mfa_concurrency.py
tests/test_postgres_policy_crud.py
tests/test_postgres_security.py
tests/test_postgres_topology.py
tests/test_rbac.py
```

### 3.2 Untracked — **28 paths**

```
docs/v3.4/M14/00-baseline-audit.md … 07-open-findings-and-decisions.md   (8)
docs/v3.4/M14/review/01…07-*.md                                          (7)
frontend/src/test/SignedInHarness.tsx
infra/postgres/migrations/v3.4/001-separation-of-duties.sql
infra/postgres/schema-core-v3.4.sql
scripts/demo_prepare_manual.py
scripts/entdemo_prepare_manual.py
scripts/entdemo_probe.py
scripts/entdemo_seed.py
scripts/entdemo_stack.sh
scripts/entdemo_verify.py
scripts/entdemo_workflows.py
tests/test_m14_rbac.py
tests/test_m14_separation_of_duties_postgres.py
tests/test_m14r1_concurrency_migration_postgres.py
```

### 3.3 The reproducible pre-M15 snapshot

A **sanitized, reproducible** baseline was captured **before** any source
modification:

| Artefact | Path | Content |
|---|---|---|
| Tracked-change patch | `/tmp/m15_baseline/tracked.patch` | `git diff HEAD` — every tracked change |
| Staged-change patch | `/tmp/m15_baseline/staged.patch` | `git diff --cached` — **empty**, recorded for completeness |
| Untracked-file copy | `/tmp/m15_baseline/untracked/` | all 28 untracked files, copied verbatim |
| Untracked manifest | `/tmp/m15_baseline/untracked-manifest.sha256` | SHA-256 of every untracked file |
| Protected-source hashes | §5 of this document | SHA-256 of every file M15 must not change |

**Why a copy and not a `git stash`:** a stash mutates the working tree and
would destroy the attribution evidence that the M15 diff depends on. A
`git bundle` was additionally recommended in the M14-R1 report; the copy +
patch pair here is the *M15-local* equivalent and it is what the M15 diff
will be measured against.

**No credential, secret, database dump, dependency directory or binary ML
artefact is included.** The snapshot contains only source, SQL, tests and
documentation.

### 3.4 Overlapping modifications and the attribution limitation

> **The pre-M14 snapshot was never captured** (established during M14-R1,
> `docs/v3.4/M14/review/01-working-tree-integrity.md`). The M14
> attribution is therefore **exact for 27 files**, **reconstructed for 11**
> and **absent for 3**.

**For M15 this means:**

1. **M15 must not attempt to re-derive the pre-M14 state.** The M14-R1
   attribution (`/tmp/m14r1_bundle/attribution.json` and the two patch
   files) is the accepted record and is the correct starting point.
2. **M15's own diff must be measured against the pre-M15 snapshot in
   §3.3**, not against `git diff HEAD`. A `git diff HEAD` after M15 would
   mix the pre-existing user changes, M14, M14-R1 **and** M15 into one
   unreadable diff — the exact mistake M14 made.
3. The 3 files carrying a pre-existing change that M14 did not touch
   (`scripts/demo_scenarios.py`, `scripts/demo_seed_demo.py`,
   `tests/test_demo_fixtures.py`) must be **preserved byte-for-byte**
   unless M15 has a documented reason to touch them.

---

## 4. The current implementation — inspected, not assumed

The M15 task requires inspecting the actual repository rather than assuming
the v3.3 documentation is current. What follows is what the code **is**.

### 4.1 The Detection schema — `policies` today

`infra/postgres/schema-detection-v3.3.sql:34-110`:

```sql
CREATE TABLE IF NOT EXISTS policies (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    version      TEXT NOT NULL UNIQUE,
    name         TEXT,
    description  TEXT,
    rules        JSONB NOT NULL DEFAULT '[]',
    config       JSONB NOT NULL DEFAULT '{}',
    is_active    BOOLEAN NOT NULL DEFAULT FALSE,
    created_by   UUID,  -- Reference to users.id in core-db
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    activated_at TIMESTAMPTZ,
    deactivated_at TIMESTAMPTZ
);
```

**Constraints that exist today:**

| Constraint | Where | Form |
|---|---|---|
| `idx_policies_single_active` | `schema-detection-v3.3.sql:106-108` | `CREATE UNIQUE INDEX … ON policies ((1)) WHERE is_active = TRUE` — at most one active policy |
| `version` uniqueness | line 37 | `TEXT NOT NULL UNIQUE` |
| `trg_policies_updated_at` | line 110 | `BEFORE UPDATE` → `update_updated_at_column()` |

> **There is NO `status` column, NO revision table and NO review table
> today.** The lifecycle states (`draft`, `pending_review`,
> `changes_requested`, `approved`, `active`, `superseded`) and the
> immutable-revision model are **entirely new** in M15.

### 4.2 The ORM model — `app/models.py:530-572`

`Policy` mirrors the table, and — importantly — **mirrors the
single-active partial unique index in the ORM** so the constraint also
holds in the SQLite-backed unit tests:

```python
Index(
    "idx_policies_single_active",
    literal_column("(1)"),
    unique=True,
    sqlite_where=text("is_active = TRUE"),
    postgresql_where=text("is_active = TRUE"),
),
```

`created_by` is a **logical** cross-context reference (`UUID`, no foreign
key) — the Detection DB has no FK to the Core DB. M15 must keep it that
way for `submitted_by_user_id` and `reviewed_by_user_id`.

### 4.3 The policy endpoints — `app/detection.py`

| Route | Line | Guard | Notes |
|---|---|---|---|
| `GET /policies` | 1348 | `SECURITY_ADMIN, SECURITY_MANAGER, SOC_ANALYST` | read-only |
| `GET /policies/{id}` | 1377 | same | read-only; returns `PolicyDetail` |
| `POST /policies/{id}/activate` | 1403 | `SECURITY_ADMIN` | **the endpoint M15 replaces** with the approval-gated version |
| `POST /policies` | 1512 | `SECURITY_ADMIN` | creates **inactive** |
| `PUT /policies/{id}` | 1582 | `SECURITY_ADMIN` | edit; **frozen** if active or ever activated |

**The canonical validators already exist and must be reused, not
duplicated:**

| Validator | Location | Semantics |
|---|---|---|
| `validate_rule(rule)` | `app/detection.py` | one rule; returns `None` or a problem string |
| `resolve_config(config)` | `app/detection.py:139-180` | returns `(ResolvedConfig, problems)`; never raises |
| `_policy_validation_problems(rules, config)` | `app/detection.py:1285-1319` | the aggregate validator used by create/edit/activate |
| `_server_owned_problems(body)` | `app/detection.py:1321-1340` | names the server-owned fields a client tried to set |

**The server-owned field set** — `app/schemas.py:413-419`:

```python
SERVER_OWNED_POLICY_FIELDS = frozenset({
    "is_active", "created_by", "created_at",
    "updated_at", "activated_at", "deactivated_at",
})
```

M15 **adds** `status`, `current_revision_id`, `approved_revision_id` and
the revision/review identity fields to this set, so a client that tries
to inject them gets a named 422/400 instead of a silent acceptance.

**The existing optimistic-concurrency token** — `PUT /policies/{id}`
requires `expected_updated_at` and refuses a mismatch with **409**
(`app/detection.py:1653-1665`). M15 keeps it and adds an analogous
`expected_revision_id` token to the review and activation requests.

### 4.4 The request/response schemas — `app/schemas.py:380-477`

`PolicyCreateRequest` (`extra="forbid"`), `PolicyUpdateRequest`
(`extra="forbid"`, mandatory `expected_updated_at`), `PolicyDetail`.

### 4.5 The scoring path — the thing that must not change

`app/detection.py:641`:

```python
policy = get_active_policy(db)
```

`get_active_policy` (`app/detection.py:182-184`) selects
`Policy.is_active.is_(True)`. **This is the single consumption point**,
and it is the invariant M15 must preserve: *only the currently active
policy may influence runtime scoring.*

The no-policy fallback (`app/detection.py:643-663`) allows the attempt,
records `reason="no_policy"`, `risk_level="low"`,
`decision="allow"`, `ml_status="unavailable"` — the **legacy fallback
behaviour** M15 must retain.

### 4.6 The audit facilities — and their boundary

| Facility | Location | Database | Usable for M15? |
|---|---|---|---|
| `_audit(...)` | `app/iam.py:49-74` | **Core** (`audit_logs`) | writes `AuditLog(actor_id, actor_type, action, resource, resource_id, before_state, after_state, change_reason, ip_address, user_agent)` — the exact field set the M15 audit requirement asks for |
| `audit_logs` table | `schema-core-v3.4.sql:254` | **Core** | exists |
| `detection_logs` table | `schema-detection-v3.3.sql:193` | **Detection** | **stages are constrained** to `('rule_evaluation','ml_call','scoring','action_sent')` — it is the *detection pipeline* trail, **not** a governance trail. Reusing it for policy governance would violate its CHECK constraint and its meaning |
| `policy_reviews` table | **does not exist** | — | M15 creates it |

> **The architectural consequence (design decision D-02, §6.2).** The
> authoritative review history must live in the **Detection** context
> (`policy_reviews`), because that is where the policy and its revisions
> live and because a review decision must be committed **in the same
> transaction** as the state transition it authorises. The Core
> `audit_logs` trail is the **cross-context** copy.
>
> This creates the **cross-context audit atomicity limit** the M15 task
> asks to be documented: the Detection transaction and the Core
> `audit_logs` insert are **two different databases** and cannot share a
> transaction without introducing a new distributed-transaction or
> event-delivery architecture — which M15 is explicitly forbidden to
> introduce. See §6.2.

### 4.7 The frontend policy surface

| File | Size | Role |
|---|---|---|
| `frontend/src/app/router/policy.ts` | — | the **centralized** authorization table: `SECTIONS`, `ALERT_MUTATION_ROLES`, `POLICY_MUTATION_ROLES`, `PRIVILEGED_ROLES`, `roleGrantConflict` — the M14 design M15 must extend, not replace |
| `frontend/src/lib/api/endpoints.ts:53-57` | — | `policies.list`, `policies.detail`, `policies.activate` — the endpoint table M15 must extend |
| `frontend/src/features/policies/pages/PolicyListPage.tsx` | 10.9 KB | the list |
| `frontend/src/features/policies/pages/PolicyDetailPage.tsx` | 11.4 KB | the detail |
| `frontend/src/features/policies/components/PolicyEditor.tsx` | 34.0 KB | the editor; M14 added a `readOnlyNote` prop (decision I-07) |
| `frontend/src/features/policies/policyValidation.ts` | 6.8 KB | the **frontend** validator — a usability layer, not a second rule grammar |

**The two role helpers M15 must extend** — `frontend/src/app/router/policy.ts:299-322`:

```ts
export const ALERT_MUTATION_ROLES: UserRole[] = [UserRole.SOC_ANALYST]
export const POLICY_MUTATION_ROLES: UserRole[] = [UserRole.SECURITY_ADMIN]

export function canMutateAlerts(roles: UserRole[]): boolean { … }
export function canWritePolicies(roles: UserRole[]): boolean { … }
```

> **`canWritePolicies` is the M15 design problem in one function.** Today it
> answers a single question — *"may this user write a policy?"* — which
> is true for the Admin and false for the Manager and the SOC. M15 needs
> **three distinct questions**, because the Admin and the Manager have
> **disjoint** rights:
>
> | Question | Admin | Manager | SOC | USER |
> |---|---|---|---|---|
> | may create / edit a draft? | ✔ | ✘ | ✘ | ✘ |
> | may approve / request changes? | ✘ | ✔ | ✘ | ✘ |
> | may activate an approved policy? | ✔ | ✘ | ✘ | ✘ |
>
> **Proposal:** M15 keeps `canWritePolicies` (the Admin's create/edit)
> and adds **two** explicit helpers in the **same module** —
> `canReviewPolicies` and `canActivatePolicies` — so the existing helper
> keeps its name and its meaning and the M14 callers and the M14 tests are
> unaffected. The one-table discipline the M14 comment insists on
> (*"one table is the only place a second copy could appear"*) is
> preserved: the new helpers are declared **in the same module**, next to
> the existing ones, not inside a component.

The frontend policy section currently permits `SOC_ANALYST` (M14 D09) and
carries a `readOnlyNote` mechanism for role-based read-only mode
(`PolicyDetailPage.tsx:255-262` — the note is already localized in
Vietnamese, and the M15 notes must follow the same convention).

### 4.8 The alert routes — the M16 caveat, verified

`app/alerts.py`:

| Route | Line | Guard |
|---|---|---|
| `GET /alerts` | 368 | read |
| `GET /alerts/{id}` | 420 | read |
| `GET /alerts/{id}/evidence` | 433 | read |
| `POST /alerts/{id}/acknowledge` | 535 | `SOC_ANALYST` |
| `POST /alerts/{id}/resolve` | 582 | **`SOC_ANALYST`** ← the legacy direct-closure path |
| `POST /alerts/{id}/assign` | 661 | `SOC_ANALYST` |
| `POST /alerts/{id}/actions` | 720 | `SOC_ANALYST` |
| `GET /alerts/{id}/timeline` | 847 | read |
| `POST /alerts/{id}/timeline` | 867 | `SOC_ANALYST` |

> **Confirmed:** `POST /api/v1/alerts/{alert_id}/resolve` is still
> `SOC_ANALYST`-only. The legacy SOC direct-closure path is **open**, and
> it is **M16**'s scope (M14 F-10). M15 closes the **policy** side of the
> governance gap (F-09 — the direct activation of a policy with no
> independent review) and leaves the **alert** side open. **M15 must
> therefore not be shipped as the final governance release.**

---

## 5. Protected-source and ML artefact hashes (pre-M15 baseline)

Every file M15 must **not** change semantically, with its SHA-256 in the
**current working tree**. These are the comparison values for the M15
"ML and scoring integrity" check.

| File | SHA-256 | Identical to `HEAD`? | M15 may change it? |
|---|---|---|---|
| `app/ml.py` | `cbd3a76a270f6e682c8dc10fbac4c7a98a1ac7146cdb61c6f077ee51d2c023c6` | **YES** | **NO** — ML service |
| `app/auth.py` | `0deadea5ad218ecf37cffb5ef8e4462317422d5c32134e3298deb4a9816416e3` | **YES** | **NO** — authentication |
| `app/internal_auth.py` | `27dfc0d2b51c0fb0186522379f66fbdd10606e2c374968bee2cfc3255177ef71` | **YES** | **NO** — trust boundary |
| `app/internal_client.py` | `9f2e8c55dbafa8849955c30d7a51917143972d93cb3b93c37adeb81bc5c5c6f9` | **YES** | **NO** — trust boundary |
| `app/internal_actions.py` | `a4b63477eaa828a9bb55d983289cd501f72e0f38d916cce45e55c65810c0260f` | **YES** | **NO** — trust boundary |
| `app/manager_client.py` | `ef873bb0596b562d58954cb1198da1cd3d799db4bcf19eea1bbbd504d3a4f32e` | **YES** | **NO** — trust boundary |
| `app/manager.py` | `0e5661242fa63ba0a49aa22c4b30de729037b0dd9ba97968bd46022978ef496d` | **YES** | **NO** — M16's Manager surface |
| `infra/postgres/schema-ml-service-v3.3.sql` | `5ca136f085235d059d5dfdeed5905e7b5b8c22f465719dee09a7aa1dac56456b` | **YES** | **NO** — ML schema |
| `infra/postgres/schema-detection-v3.3.sql` | `f212ed190b780f52911f23e9cdc929f6a6a02b81682127a413b6e32ac4467375` | **YES** | **NO** — the **historical** v3.3 Detection schema must be preserved |
| `infra/postgres/schema-core-v3.3.sql` | `299ebba09a227a058fd211df1b25392c4273b9d8dddee7e78e6371c03d1b6f1a` | **YES** | **NO** — the historical v3.3 Core schema |
| `app/authz.py` | `84a06742287dce9f6ee5f341e3ccfb2ea91f973c69975a634993a069dd52bf6c` | **no** (M14 changed it) | only by extension, never by weakening |
| `app/iam.py` | `46bb56526acdc4d4c1f8b83f7b5fe19f7a9b6980fe56a4401addf1936c0d79e7` | **no** (M14 + M14-R1) | only by extension, never by weakening |
| `app/alerts.py` | `73c89f29ee6846673794dfe4b16acc628748e07d15b2232c1ccf36d0051e31f2` | **no** (M14 changed it) | only by extension, never by weakening |
| `app/detection.py` | `734c79ba3e2da614e3f614881213503066a5564580c6d49e17165f790922987c` | **no** (M14 changed it) | **YES — this is the M15 implementation site** |
| `infra/postgres/schema-core-v3.4.sql` | `5f355ddd29073c63e3c97f896d4abb30c960597546b94c7a02f40ea8ee0904d0` | n/a (new in M14) | only if M15 needs a Core-side change — it does not |

### 5.1 ML artefacts — availability limitation

> **The M15 task says: "Do not claim that model artifacts were verified if
> actual artifact hashes are unavailable."**

**Finding:** there is **no tracked ML model artefact** in this repository.
The only `.joblib` / `.pkl` / `.onnx` files on the filesystem are inside
`.venv/lib/python3.12/site-packages/` (the `joblib` and `numpy` packages'
**own test data**) — they are not project artefacts, they are not tracked,
and they are not part of the delivery.

The ML model lives in the **ML Service's database**
(`schema-ml-service-v3.3.sql` — the `model_versions` table), seeded by
the bootstrap as an explicit **non-production placeholder**
(`tests/test_postgres_bootstrap.py::test_seed_model_is_nonproduction_placeholder`).

**Therefore the M15 integrity statement will be:**

> *The ML **code** (`app/ml.py`), the ML **schema** and the six-feature
> **contract** are verified byte-identical by SHA-256. The ML **model
> artefact** itself lives in the ML Service database and has **no
> file-level hash** in this repository; it was neither retrained, replaced
> nor reloaded by M15, and the M15 change does not touch the ML service,
> the model registry or the inference path. The artefact claim is
> therefore limited to "untouched", not to "hash-verified".*

---

## 6. Design decisions — PROPOSED, now SUPERSEDED

> **These proposals were submitted for the Leader's review and have been
> answered.** The Leader's M15-D1 review returned **CHANGES REQUIRED**
> and issued the binding decisions **B-01 … B-08** plus the mandatory
> concurrency and audit corrections.
>
> **The authoritative record is now `00-leader-design-decisions.md`.**
> The proposals below are kept for traceability — the corrections are
> marked inline.

These are **proposals**, not implementations. Each is recorded so that the
Leader can approve or redirect before the gate opens.

### 6.1 D-01 — Where the lifecycle state lives

**Proposal.** Extend `policies` with:

| Column | Type | Purpose |
|---|---|---|
| `status` | `TEXT NOT NULL DEFAULT 'draft'` | the lifecycle state |
| `current_revision_id` | `UUID` | the revision currently under review (logical FK) |
| `approved_revision_id` | `UUID` | the revision that carries a valid approval |
| `superseded_at` | `TIMESTAMPTZ` | when the policy was superseded |
| `approved_at` | `TIMESTAMPTZ` | when the approval was granted |

**Why `current_revision_id` *and* `approved_revision_id` are both needed:**
they answer different questions. `current_revision_id` is *"which
revision is the live draft?"* — it changes on every submit and every
edit. `approved_revision_id` is *"which revision carries the approval?"* —
it changes only on approval and is **cleared** when the content changes.
Without both, "the policy was edited after approval" and "the policy is
awaiting review" are indistinguishable.

**Consistency with `is_active`.** The task requires *"Consistency between
status and is_active"*. The invariant will be:

| `status` | `is_active` |
|---|---|
| `active` | `TRUE` |
| every other state | `FALSE` |

enforced in the application **and** by a database CHECK constraint
(`chk_policies_status_active`) — the minimum additional schema required.

### 6.2 D-02 — The revision and review tables

**Proposal.** Two new tables in the Detection context:

```sql
CREATE TABLE policy_revisions (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    policy_id            UUID NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    revision_number      INTEGER NOT NULL,
    content_snapshot     JSONB NOT NULL,
    content_hash         TEXT NOT NULL,
    change_reason        TEXT NOT NULL,
    validation_evidence  JSONB NOT NULL DEFAULT '{}',
    submitted_by_user_id UUID NOT NULL,   -- logical ref to core-db users.id
    submitted_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (policy_id, revision_number)
);

CREATE TABLE policy_reviews (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    revision_id          UUID NOT NULL REFERENCES policy_revisions(id) ON DELETE RESTRICT,
    policy_id            UUID NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    reviewed_by_user_id  UUID NOT NULL,   -- logical ref to core-db users.id
    decision             TEXT NOT NULL CHECK (decision IN ('approved','changes_requested')),
    review_comment       TEXT,
    reviewed_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revision_content_hash TEXT NOT NULL,
    UNIQUE (revision_id)          -- at most one FINAL decision per revision
);
```

**Key design points, each answering a stated requirement:**

| Requirement | Mechanism |
|---|---|
| Unique revision number per policy | `UNIQUE (policy_id, revision_number)` |
| A revision must belong to the correct policy | the FK `policy_id`; the API verifies the submitted revision's `policy_id` matches the path policy and answers **409** on mismatch |
| Immutable submitted content | the application **never** UPDATEs a revision row; there is no update path in the API. The database backstop is the `ON DELETE RESTRICT` FK plus the absence of any update statement — see §6.3 |
| At most one final decision per revision | `UNIQUE (revision_id)` on `policy_reviews` — a second decision is a **23505**, converted to a controlled **409** |
| Historical reviews remain accessible | rows are never deleted; `GET /policies/{id}/reviews` returns the whole history |
| Allowed state and decision constraints | `CHECK` on `policies.status` and `policy_reviews.decision` |
| Logical user IDs across contexts | `submitted_by_user_id` / `reviewed_by_user_id` are plain `UUID` columns with **no FK** — the Detection DB has no FK to the Core DB, exactly like `policies.created_by` |

### 6.3 D-03 — What immutability is enforced where

The task requires this to be **documented explicitly**, not merely asserted.

| Layer | Mechanism | Strength |
|---|---|---|
| **Application** | No API route updates or deletes a revision. The submission path only INSERTs. The revision content is copied out of the policy at submit time and never written back. | Complete for every **supported** operation |
| **Database** | `ON DELETE RESTRICT` on both FKs prevents a policy or a revision from being deleted while it is referenced. | Prevents deletion, **not** in-place UPDATE |
| **Database (recommended, minimal)** | A `BEFORE UPDATE` trigger on `policy_revisions` that raises unless the update touches nothing but a non-content column — or, more simply, a trigger that **refuses any UPDATE** of the immutable columns (`content_snapshot`, `content_hash`, `policy_id`, `revision_number`, `submitted_by_user_id`, `submitted_at`) | **Closes the in-place UPDATE hole** |

**Recommendation:** implement the minimal `BEFORE UPDATE` trigger on the
immutable columns. Without it, "immutable" is an application-level
convention only — the same distinction M14-R1 had to draw for the
base-role invariant (`docs/v3.4/M14/review/03-invariants-and-concurrency.md`
§1.1). The trigger adds one row to the catalogue and no new table.

### 6.4 D-04 — The canonical serialization and the content hash

**Proposal.** A deterministic canonical serialization, computed **on the
server**, over exactly the reviewable content:

```python
{
  "version":     "<policy.version>",
  "name":        "<policy.name>",
  "description": "<policy.description>",
  "rules":       [ ...the rule objects, key-sorted... ],
  "config":      { ...the config object, key-sorted... ],
}
```

* **JSON**, `sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=False`,
  UTF-8 encoded.
* `content_hash = "sha256:" + hashlib.sha256(canonical).hexdigest()`.

The hash therefore covers the **policy version, name, description, rules
and config** — the exact content a reviewer approves. The **change reason**
and the **validation evidence** are stored as separate columns (not inside
the hashed content), because the reason is the submitter's statement and
the evidence is the server's verdict, not the reviewed content.

**The client never supplies the hash.** It is computed at submit time and
stored; the approval records the hash it approved, and activation
re-computes the hash of the **current** policy content and compares it
with the approved hash. A mismatch is a **409** — "the approved content no
longer matches the policy".

### 6.5 D-05 — Self-approval and the immutable user ID

**Proposal.** The reviewer is refused when the **authenticated user id**
equals either the policy's `created_by` **or** the revision's
`submitted_by_user_id`.

* The comparison is on **UUIDs**, never on usernames and never on role
  names — a rename or a role change cannot defeat it.
* Because it compares the *immutable* ids, the restriction **survives a
  role change**: an account that submitted the revision and later became
  a `SECURITY_MANAGER` is still the submitter and is still refused.
* **403** with an explicit message.

> **The residual administrative-independence risk (M14 R-01) is
> unchanged and is documented again here.** M15's self-approval rule
> prevents one account from approving its own work. It does **not**
> prevent one administrator from creating a second account, granting it a
> privileged role and acting through it — M15 does not redesign
> privileged-account provisioning, and M14's partial unique index
> constrains one account at a time, not one administrator at a time.
> **The second-approver control remains an open business decision for the
> M15/M16 review (M14 E-06).**

### 6.6 D-06 — The comparison baseline and the "re-review" question

**Proposal.** Every revision stores `comparison_baseline_policy_id` —
the policy that was active when the revision was submitted — and the
review/activation endpoints compute a **deterministic diff** between the
revision's snapshot and the baseline's content (field-by-field for
`name`/`description`/`config`, rule-by-rule for `rules`).

If the active policy changed while the revision was pending or approved,
the comparison baseline **changes** and the diff is reported against the
**new** baseline, with the change explicitly exposed in the response
(`comparison_baseline_changed: true`).

> **The business question the task asks to be reported, not decided:**
> *"whether mandatory re-review of an otherwise unchanged revision is
> needed"* — i.e. if the active policy changed after a revision was
> approved, must the reviewer look again?
>
> **M15 does NOT make that mandatory.** The revision keeps its approval,
> and the difference is **exposed** on the activation response so the
> activating Admin can see it. Making re-review mandatory is a **business
> decision** and is reported as an open item
> (`09-open-findings-and-decisions.md`).

### 6.7 D-07 — The lock ordering

**Proposal.** A single, documented order, taken in this sequence and never
out of order:

1. **the target policy row** (`SELECT … FOR UPDATE` on `policies.id`),
2. **the revision row** (`SELECT … FOR UPDATE` on `policy_revisions.id`),
3. **the active policy row** (`SELECT … FOR UPDATE` on the currently
   `is_active = TRUE` row).

**Why this order:** the policy is the object every operation contends on,
so it is always the first lock; the revision is always subordinate to the
policy; and the active-policy row is last because it is the one that
changes during activation. Every operation acquires them in the same
relative order, so the cycle that produces a deadlock cannot form.

The M14 advisory-lock convention (`pg_advisory_xact_lock`) is **preserved
but not extended** — the row locks are sufficient for the policy
operations, and inventing a second lock namespace would be a new mechanism.

### 6.8 D-08 — The migration and fresh-install schema

**Proposal.** Following the M14 convention exactly:

| Artefact | Path |
|---|---|
| The migration | `infra/postgres/migrations/v3.4/002-policy-governance.sql` |
| The fresh-install Detection schema | `infra/postgres/schema-detection-v3.4.sql` |

**The historical `schema-detection-v3.3.sql` stays byte-identical** — it
is the historical baseline and is **not** modified, exactly as M14 left
`schema-core-v3.3.sql` untouched.

**Legacy classification** (the task's proposed classification):

| Legacy record | Classification |
|---|---|
| Currently active policy | `active`, with **explicit legacy provenance** (`status_source = 'legacy_active'`) |
| Previously activated, now inactive (`activated_at IS NOT NULL AND is_active = FALSE`) | `superseded` |
| Never activated (`activated_at IS NULL`) | `draft` |

**No fabricated approvals.** The migration creates **no** `policy_reviews`
row for any legacy policy. **No reviewer identity and no approval
timestamp is invented.** A legacy active policy is **not** granted an
"approval exemption" — it keeps operating because it *is* active, which is
a different fact from "it was approved by a human Manager".

**Incompatible data → stop safely.** If a legacy record cannot be
classified unambiguously — for example `activated_at IS NOT NULL` but
`is_active = TRUE` **and** another policy also claims `is_active = TRUE`,
or `activated_at > deactivated_at` — the migration **raises and changes
nothing** rather than guessing the intended status.

**The bootstrap exception.** The task requires a fresh install to have a
working active policy, but forbids pretending a human Manager approved it.
The proposal:

* the fresh-install schema seeds the canonical policy with
  `status = 'active'` and `status_source = 'bootstrap'` — a **narrow,
  explicit** provenance that is **not** a review record;
* the seed is applied by the **bootstrap script only**, never by an API
  route — an ordinary API caller cannot reach it;
* the bootstrap provenance is **visible** in the API (`status_source` is
  returned), so the UI can label it as a bootstrap policy rather than an
  approved one.

### 6.9 D-09 — The API surface

The task lists the endpoints. Two reuse decisions:

| Endpoint | Decision |
|---|---|
| `GET /api/v1/policies` | **Extended** — the existing route keeps its path and its guard, and additionally returns `status`, `status_source`, `revision_number`, `approved` and `review_state` so the frontend can render the lifecycle without extra round-trips |
| `GET /api/v1/policies/{policy_id}` | **Extended** — the same fields, plus `current_revision` and `approved_revision` |
| `POST /api/v1/policies/{policy_id}/activate` | **Modified in place** — it stays `SECURITY_ADMIN`-only, but it now requires an `expected_revision_id`, verifies the approval and the content hash, and activates the **exact approved revision**. The legacy direct-activation path (F-09) is thereby **replaced**, which is exactly what F-09 deferred to M15 |
| The eight other routes | **New** |

**No generic status-mutation endpoint.** Each transition gets its own
route with its own guard and its own body shape.

**Server-owned fields rejected on create/update** — the extended
`SERVER_OWNED_POLICY_FIELDS`:

```
is_active, created_by, created_at, updated_at, activated_at, deactivated_at,
status, current_revision_id, approved_revision_id, superseded_at, approved_at,
status_source
```

plus, on the review and submit bodies: `reviewed_by_user_id`,
`reviewed_at`, `content_hash`, `validation_evidence`,
`revision_number`, `decision`.

### 6.10 D-10 — The status codes

The task's contract, applied consistently with the existing M14
conventions:

| Code | When |
|---|---|
| **401** | unauthenticated |
| **403** | the role is not permitted, **or** the prohibited self-approval |
| **404** | the policy / revision does not exist **or is not accessible** |
| **409** | an invalid lifecycle transition, a stale revision, a content-hash mismatch, a concurrent conflict, a duplicate version |
| **422** | an invalid input — an invalid policy, a missing/whitespace-only reason, an injected server-owned field |

> **One deviation from the existing code, proposed deliberately.** The
> existing policy endpoints answer **400** for an invalid policy
> (`app/detection.py:1521-1530`). The M15 task specifies **422** for
> invalid input. M15 will use **422** for the *new* M15 bodies and
> **keep 400 for the existing create/edit bodies** unless the Leader
> wants them unified — changing the existing status code would break the
> existing clients and the existing tests, and M15 must not weaken them.
> **This is raised for the Leader's decision.**

---

## 7. The scope boundary for M15

### 7.1 In scope

* The policy lifecycle, the immutable submitted revisions, the independent
  Manager review, the Admin activation of the exact approved revision, the
  review history, the PostgreSQL migration, the backend and the frontend,
  and the regression/acceptance tests.

### 7.2 Explicitly OUT of scope — must not appear in M15

| Forbidden | Confirmation mechanism |
|---|---|
| Alert Review Workflow | no review route on `/alerts`; `app/alerts.py` unchanged except for a route addition in the *policy* namespace |
| Escalation endpoints | `app/alerts.py` timeline route unchanged |
| Explainable Detection | no explanation payload in the Detection response |
| User Risk Profile | no risk-profile model, endpoint or screen |
| New ML models or training | `app/ml.py` byte-identical |
| Risk scoring changes | `evaluate_rules`, `resolve_config`, `build_features` unchanged |
| New feature semantics | `FEATURE_FIELDS` unchanged |
| Automatic account blocking | no new blocking path in `app/iam.py` |
| New MFA methods | `app/auth.py` unchanged |
| New privileged roles | `app/authz.py::ALL_ROLES` stays `{USER, SECURITY_ADMIN, SOC_ANALYST, SECURITY_MANAGER}` |
| Manager account-provisioning redesign | the role-grant path in `app/iam.py` unchanged |
| Policy Simulation Engine | no simulation route, no simulation model, **no fabricated precision/recall/false-positive statistics** |
| New deployment infrastructure | no new service, no new dependency, no new container |

### 7.3 The release caveat

> **M15 must not be deployed as the final governance release** while the
> legacy SOC direct-closure path (`POST /api/v1/alerts/{id}/resolve`) is
> still `SOC_ANALYST`-only. That closure path is **M16**'s scope
> (M14 F-10). M15 closes the **policy** side of the governance gap
> (F-09) and leaves the **alert** side open.

---

## 8. The Leader's decisions — CLOSED

**The eight questions this section originally listed have all been
answered.** The binding decisions are recorded in
`00-leader-design-decisions.md` §2, and their effect on each design
proposal above is marked inline.

| # | The question | The Leader's answer |
|---|---|---|
| **B-01** | A mandatory re-review when the active policy changes? | **No.** Preserve and expose the comparison baseline. |
| **B-02** | Should the bootstrap seed exist? | **Yes — preserve the existing behaviour**, with narrowly scoped exceptions that ordinary API callers can never assign. |
| **B-03** | A CHECK constraint for the status / is_active consistency? | **Yes** — plus the allowed-states CHECK, both fields **NOT NULL**, and the single-active index preserved. |
| **B-04** | Immutability triggers? | **No.** Enforce through the supported application operations and the database constraints; document the direct-SQL limitation honestly. |
| **B-05** | 400 or 422 for an invalid policy? | **Preserve the existing contracts** (legacy **400**); **422** for the new request-schema validation, **409** for conflicts, **403** for authorization. |
| **B-06** | Expose the provenance? | **Yes** — read-only, and **distinguish origin from approval state**. |
| **B-07** | A second approver? | **No.** One independent Manager account is sufficient. |
| **B-08** | Show the provenance in the UI? | **Yes** — accurate bootstrap, legacy and reviewed provenance, never presenting a bootstrap or migrated policy as human-approved. |

**Two corrections were additionally required, and both have been applied
to the design documents:**

1. **The activation locking.** The `L1 → L2 → L3` design was insufficient.
   A dedicated transaction-scoped advisory lock
   (`_POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002`) is now the **first** lock
   (`L0`), the active row is queried **fresh** after it, the stale
   identity map is explicitly refreshed, and the "deadlocks are
   impossible" claim has been **withdrawn**. See `06-concurrency-and-security.md`.
2. **The authoritative governance audit.** The review history alone does
   not record every successful governance mutation, so a minimal
   `policy_governance_events` table is now part of the design. See
   `00-leader-design-decisions.md` §5 and `03-database-and-migration.md` §2.6a.

---

## 9. What was **not** done

| Action | Status |
|---|---|
| Any source modification | **NOT DONE** — blocked on the gate |
| Any migration or schema file | **NOT DONE** |
| Any ORM model change | **NOT DONE** |
| Any endpoint or frontend change | **NOT DONE** |
| Any test written | **NOT DONE** |
| `git commit` / `push` / `merge` / `rebase` / `reset` / `stash` / `clean` / `deploy` | **NOT DONE** |
| Any pre-existing user change reverted | **NOT DONE** |
| Any migration applied to a production or shared database | **NOT DONE** |
| M16–M20 work | **NOT DONE** |

---

## 10. Baseline verdict

| Item | Result |
|---|---|
| Branch, HEAD, repository status, version recorded | **PASS** — §2 |
| Tracked / staged / untracked inventories captured | **PASS** — §3 |
| Sanitized reproducible pre-M15 snapshot captured | **PASS** — §3.3 |
| Existing migration and schema files recorded | **PASS** — §4.1, §6.8 |
| Hashes of relevant ML artifacts and protected source files recorded | **PASS** — §5 (**artifact-hash limitation stated** — §5.1) |
| M14 and M14-R1 corrections confirmed present | **PASS** — §11 |
| Pre-existing user changes preserved | **PASS** — nothing was modified |
| Overlapping modifications and attribution limitations identified | **PASS** — §3.4 |
| Baseline documentation written **before** source modifications | **PASS** — this document |
| The M14 baseline-attribution mistake repeated | **NO** — §3.3, §3.4 |
| Source modification | **BLOCKED** on the Project Leader's M14 acceptance |

---

## 12. The M15 documentation set — written so far

Eight of the ten required M15 documents are written. They are **design
documents**, not implementation reports — the implementation has not
started.

| File | Status | Content |
|---|---|---|
| `00-baseline-and-scope.md` | **DONE** | this document — the baseline, the scope, the design proposals |
| `00-leader-design-decisions.md` | **DONE** | **the binding decisions B-01 … B-08** and the mandatory concurrency and audit corrections |
| `01-policy-business-rules.md` | **DONE** | the 6 states, the 10 allowed transitions, the rejected ones, the editing rules, the submission/review/activation rules, the limitations |
| `02-state-machine-and-rbac.md` | **DONE** | the formal state machine, the 10 properties, the 4-role authorization matrix, the lock ordering, the concurrency cases, the DB-vs-app enforcement split |
| `03-database-and-migration.md` | **DONE** | the schema extension, the two new tables, the constraints, the triggers, the migration steps, the legacy classification, the incompatible-data detection, the bootstrap exception |
| `04-api-contract.md` | **DONE** | the 10 endpoints, the request/response schemas, the error catalogue, the audit payload |
| `05-frontend-workflow.md` | **DONE** | the new helpers, the 3 new panels, the per-role workflows, the conflict handling, the F1–F12 test plan |
| `06-concurrency-and-security.md` | **DONE** | **corrected** — the `L0` advisory lock, the READ COMMITTED defect analysis, the identity-map correction, the withdrawn deadlock claim, the transaction boundaries, the 8 concurrency scenarios, the **T1–T20** test plan, the security posture, the audit failure semantics |
| `07-test-report.md` | **NOT WRITTEN** | requires the actual test run — it cannot be written honestly before the implementation |
| `08-implementation-handoff.md` | **NOT WRITTEN** | requires the implemented code |
| `09-open-findings-and-decisions.md` | **DONE** | 5 defects closed, **6** not closed (**F-11** added), 2 hypotheses, 10 deferred items, **8 business decisions — all CLOSED**, 26 design decisions |

> **`07` and `08` are deliberately not written.** A test report that
> precedes the test run and an implementation handoff that precedes the
> implementation would be fabrications. They are written after the gate
> opens and the work is done.

---

## 11. Confirmation that the M14 and M14-R1 corrections are present

Each correction was located in the **working tree** before M15 started.

| # | Correction | Where | Check |
|---|---|---|---|
| 1 | **Last-active-admin advisory lock** (M14-R1) | `app/iam.py` | `_lock_last_admin_guard` — 2 occurrences (the definition and the call inside `_guard_last_active_admin`) — **PRESENT** |
| 2 | **Migration catalogue verification** (M14-R1, MIG11) | `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` | the `Step 3 — VERIFY the catalogue` block — 1 occurrence — **PRESENT** |
| 3 | **Preflight role-existence check** (M14-R1, E-07 / H-01) | the same migration | `v_absent_roles` — 4 occurrences — **PRESENT** |
| 4 | **v3.4 Core schema** (M14) | `infra/postgres/schema-core-v3.4.sql` | `uq_user_roles_single_privileged` — 2 occurrences — **PRESENT** |
| 5 | **SOC-only alert mutation guards** (M14) | `app/alerts.py` | `require_roles("SOC_ANALYST")` — 5 occurrences — **PRESENT** |
| 6 | **Audit-logs read guard** (M14) | `app/iam.py` | `require_roles("SECURITY_ADMIN", "SECURITY_MANAGER")` — 1 occurrence — **PRESENT** |
| 7 | **Frontend centralized authorization split** (M14) | `frontend/src/app/router/policy.ts` | `admin-users` / `audit-logs` — 5 occurrences — **PRESENT** |
| 8 | **M14-R1 concurrency/migration test module** (M14-R1) | `tests/test_m14r1_concurrency_migration_postgres.py` | present, 44 394 bytes — **PRESENT** |

**Verdict:** all eight M14 / M14-R1 corrections are present in the working
tree that M15 will build on. M15 does not need to re-apply any of them and
does not revert any of them.
