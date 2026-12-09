# M15 — 03 — Database and Migration

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Date:** 2026-12-08
> **Phase:** **DESIGN** — written before any source modification
> **Status:** proposed for the Project Leader's approval; the gate (`00-baseline-and-scope.md` §1) is still closed
>
> **This document defines the schema changes and the migration. It does not
> create them.**

---

## 1. The target

### 1.1 Which database

The policies live in the **Detection** context —
`infra/postgres/schema-detection-v3.3.sql`. The Core context
(`sentinel_core`) holds the users, the roles and the `audit_logs`.

| | |
|---|---|
| **Database** | the Detection database (`sentinel_detection` / `sentinel_detection_test` …) |
| **Tables touched** | `policies` (extended), `policy_revisions` (new), `policy_reviews` (new), `policy_governance_events` (new) |
| **Tables NOT touched** | everything in the Core context, `login_attempts`, `risk_assessments`, `detection_logs`, `alerts`, `alert_timeline`, `soc_analysts` |
| **Cross-database references** | **logical UUIDs only** — no FK to the Core database |

> **Why the user references are logical.** The Detection database has no
> foreign key to the Core database — the existing `policies.created_by`
> is a plain `UUID` column with the comment *"Reference to users.id in
> core-db"* (`schema-detection-v3.3.sql:92`). M15's
> `submitted_by_user_id` and `reviewed_by_user_id` follow exactly that
> convention. Adding a cross-database FK is impossible in PostgreSQL
> anyway, and a **foreign-key-table** design (a local copy of the user
> ids) would be a new table with a synchronisation problem — a new
> infrastructure concept, which §3 forbids.

### 1.2 The minimum additional schema

The M15 task says: *"Use the minimum additional schema required."*

| Change | Size | Justification |
|---|---|---|
| `policies.status` | 1 column | the lifecycle state — unavoidable |
| `policies.current_revision_id` | 1 column | *"current_revision_id or equivalent reliable revision reference"* |
| `policies.approved_revision_id` | 1 column | the revision that carries the approval — **see §1.3** |
| `policies.status_source` | 1 column | the provenance marker (§1.4) |
| `policies.approved_at`, `policies.superseded_at` | 2 columns | the state timestamps |
| `policy_revisions` | 1 table | the immutable snapshots |
| `policy_reviews` | 1 table | the review history |
| `policies_status` CHECK | 1 constraint | the allowed states |
| `policies_status_active` CHECK | 1 constraint | the status/is_active consistency |
| `policy_reviews_decision` CHECK | 1 constraint | the allowed decisions |
| 2 UNIQUE constraints | 2 constraints | the revision number and the one-decision rule |
| 3 indexes | 3 indexes | the read paths |
| 0 triggers | 0 triggers | **B-04 — no immutability triggers in M15** |

> **The minimum was reduced deliberately.** A "review rounds" table, a
> separate `policy_states` lookup table, a `policy_diff` table and a
> `policy_audit` table were all considered and **rejected**:
>
> * the **states** are a closed set of six — a lookup table would be a
>   seventh table to join for no gain, and the M14 Core context already
>   stores its roles as plain strings in a `roles` table, so a CHECK
>   constraint is the consistent choice;
> * the **diff** is computed on demand from the snapshot and the
>   baseline — persisting it would create a third copy of the content
>   that can drift;
> * the **audit** already exists in the Core context (`audit_logs`);
> * the **review rounds** are exactly the review rows — one row per
>   decision is already one row per round.

### 1.3 Why both `current_revision_id` and `approved_revision_id`

They answer **different questions** and a single column cannot answer both:

| Column | Question | Changes when |
|---|---|---|
| `current_revision_id` | *"which revision is the live content under review?"* | every submit and every edit |
| `approved_revision_id` | *"which revision carries the valid approval?"* | every approval, and cleared on every content change |

**The scenario that proves the need:**

```
Admin edits P      → current = R1, approved = NULL (no approval yet)
Admin submits P    → current = R2 (a new revision), approved = NULL
Manager approves   → current = R2, approved = R2      ✔ both the same
Admin edits P      → current = R2, approved = NULL   ✔ they DIVERGE
Admin submits P    → current = R3, approved = NULL
Manager approves   → current = R3, approved = R3
```

With only `current_revision_id`, the state `approved` could not be
represented honestly: the approved revision and the current revision are
different objects after an edit.

**The database-level check that keeps them consistent.** The `approved`
status requires `approved_revision_id IS NOT NULL`, and the
non-`approved` statuses require it to be `NULL`. That is enforced by a
CHECK constraint, so it cannot be violated by a bad write.

---

## 2. The schema

### 2.1 The `policies` extension

```sql
ALTER TABLE policies
    ADD COLUMN IF NOT EXISTS status          TEXT NOT NULL DEFAULT 'draft',
    ADD COLUMN IF NOT EXISTS status_source   TEXT NOT NULL DEFAULT 'lifecycle',
    ADD COLUMN IF NOT EXISTS current_revision_id  UUID,
    ADD COLUMN IF NOT EXISTS approved_revision_id UUID,
    ADD COLUMN IF NOT EXISTS approved_at      TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS superseded_at    TIMESTAMPTZ;
```

**No foreign keys on the revision columns.** The reason is specific and
important:

> `current_revision_id` and `approved_revision_id` point at
> `policy_revisions.id`, and `policy_revisions.policy_id` points back at
> `policies.id`. A circular FK would mean:
>
> * the migration must defer the FK constraints (`NOT VALID` +
> `VALIDATE CONSTRAINT`), because the columns are added to a table that
>   already has rows and the referenced rows do not exist yet;
> * every insert order becomes constrained — you cannot create a policy
>   and its first revision without a deferrable constraint;
> * and the `policy_revisions.policy_id` FK already gives the **referential
>   integrity** that matters: a revision cannot exist without its
>   policy, and a revision cannot be moved to another policy.
>
> **The alternative — a real FK from `policies.current_revision_id` to
> `policy_revisions.id`** — is a genuine cycle and is rejected. The
> integrity it would add (the pointer really points at a revision) is
> enforced by the **application**, which writes both columns in the same
> transaction. This is the same trade-off the existing code already makes
> with `created_by` (a logical cross-context reference).

**What the FK on `policy_revisions.policy_id` does give:**

| Guarantee | Mechanism |
|---|---|
| a revision cannot exist without its policy | `REFERENCES policies(id) ON DELETE RESTRICT` |
| a revision cannot be reassigned to another policy | the FK + no UPDATE path |
| a policy with revisions cannot be deleted | `ON DELETE RESTRICT` |
| the revision belongs to the correct policy | the FK, **plus** the API check (a mismatch is a 409) |

### 2.2 The CHECK constraints

```sql
ALTER TABLE policies
    ADD CONSTRAINT chk_policies_status
        CHECK (status IN ('draft','pending_review','changes_requested',
                          'approved','active','superseded'));

ALTER TABLE policies
    ADD CONSTRAINT chk_policies_status_source
        CHECK (status_source IN ('lifecycle','legacy_active','bootstrap'));

-- The status / is_active consistency invariant.
ALTER TABLE policies
    ADD CONSTRAINT chk_policies_status_active
        CHECK ((status = 'active') = is_active);

-- The approval pointer agrees with the status.
ALTER TABLE policies
    ADD CONSTRAINT chk_policies_approved_revision
        CHECK (
            (status = 'approved' AND approved_revision_id IS NOT NULL AND approved_at IS NOT NULL)
         OR (status <> 'approved' AND approved_revision_id IS NULL AND approved_at IS NULL)
        );
```

> **BINDING — Leader decision B-03.** The `chk_policies_status` and
> `chk_policies_status_active` constraints are **mandatory**, **both**
> `status` and `is_active` are **NOT NULL** (`is_active` already is, and
> M15 must not make it nullable), and the `idx_policies_single_active`
> partial unique index is **preserved unchanged**. This is also why
> `status_source` — the read-only provenance field of **B-06** — is a
> server-owned column that no API route can write.
>
> **The `chk_policies_status_active` constraint is the one the M15 task
> calls "Consistency between status and is_active".** It makes the two
> representations of "in force" unable to disagree — a disagreement would
> otherwise mean the scoring path (`is_active`) and the governance view
> (`status`) tell different stories.

> **The `chk_policies_approved_revision` constraint** is what makes §1.3
> safe. It also means the application cannot leave a policy in `approved`
> without a revision pointer, and cannot leave a stale approval pointer
> on a policy that is not `approved` — which is precisely the
> "invalidate by clearing the pointer" mechanism from
> `01-policy-business-rules.md` §6.5.

### 2.3 The `policy_revisions` table

```sql
CREATE TABLE IF NOT EXISTS policy_revisions (
    id                       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    policy_id                UUID NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    revision_number          INTEGER NOT NULL,
    content_snapshot         JSONB NOT NULL,
    content_hash             TEXT NOT NULL,
    change_reason            TEXT NOT NULL,
    validation_evidence      JSONB NOT NULL DEFAULT '{}'::jsonb,
    submitted_by_user_id     UUID NOT NULL,
    submitted_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    comparison_baseline_policy_id UUID,
    CONSTRAINT uq_policy_revisions_number UNIQUE (policy_id, revision_number),
    CONSTRAINT chk_policy_revisions_number_positive CHECK (revision_number >= 1),
    CONSTRAINT chk_policy_revisions_change_reason
        CHECK (btrim(change_reason) <> '')
);
```

**Every column, and why:**

| Column | Purpose | Notes |
|---|---|---|
| `id` | the revision identity | `gen_random_uuid()`, the existing UUID convention |
| `policy_id` | the owning policy | FK, `ON DELETE RESTRICT` |
| `revision_number` | the ordinal within the policy | `UNIQUE (policy_id, revision_number)` |
| `content_snapshot` | the exact reviewed content | JSONB: `{version, name, description, rules, config}` |
| `content_hash` | the hash of the canonical serialization | server-computed; `sha256:<hex>` |
| `change_reason` | the submitter's statement | `CHECK (btrim(...) <> '')` — whitespace-only is rejected **by the database too** |
| `validation_evidence` | the server's validation result | JSONB: `{valid, problems, resolved_config}` |
| `submitted_by_user_id` | the submitter | **logical** ref to the Core `users.id` — no FK |
| `submitted_at` | the server timestamp | `NOW()` |
| `comparison_baseline_policy_id` | the active policy at submit time | the comparison baseline (`01-policy-business-rules.md` §6.6 of the M15 baseline) |

> **The `chk_policy_revisions_change_reason` constraint is a deliberate
> addition.** The application rejects a whitespace-only reason with a
> **422**; the constraint makes the same rule true at the database level,
> so a bug in a future code path cannot write an empty reason. This is
> the "enforce it where it can be enforced" principle M14-R1 applied to
> the base-role invariant.

### 2.4 The `policy_reviews` table

```sql
CREATE TABLE IF NOT EXISTS policy_reviews (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    revision_id           UUID NOT NULL REFERENCES policy_revisions(id) ON DELETE RESTRICT,
    policy_id             UUID NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    reviewed_by_user_id   UUID NOT NULL,
    decision              TEXT NOT NULL,
    review_comment        TEXT,
    reviewed_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revision_content_hash TEXT NOT NULL,
    CONSTRAINT uq_policy_reviews_revision UNIQUE (revision_id),
    CONSTRAINT chk_policy_reviews_decision
        CHECK (decision IN ('approved','changes_requested'))
);
```

**`UNIQUE (revision_id)`** is the "at most one final review decision per
submitted revision" rule, enforced by the database. It is also the
**concurrency arbiter** for the "two Managers approve the same revision"
case: the second insert is a unique violation, converted to a **409**.

**`revision_content_hash`** records the hash the reviewer actually
approved. It is the same value as the revision's `content_hash` (the
reviewer approves *that* content), stored again on the review row so the
review record is **self-contained**: a reader of `policy_reviews` sees
exactly what was approved without having to join. It is **not** a
client-supplied value — it is copied from the revision by the server.

### 2.5 The indexes

```sql
CREATE INDEX IF NOT EXISTS idx_policy_revisions_policy
    ON policy_revisions (policy_id, revision_number DESC);

CREATE INDEX IF NOT EXISTS idx_policy_reviews_policy
    ON policy_reviews (policy_id, reviewed_at DESC);

CREATE INDEX IF NOT EXISTS idx_policy_reviews_revision
    ON policy_reviews (revision_id);
```

**Why `revision_number DESC`** — the revision list is read newest-first,
exactly like the policy list is ordered by `created_at DESC`
(`app/detection.py:1359`). The index matches the sort.

### 2.6 The immutability enforcement — WITHOUT triggers (B-04)

> **Leader decision B-04 is binding: M15 does NOT introduce immutability
> triggers.** The trigger-based design that the previous draft of this
> document proposed is **removed**.

**What replaces the triggers.**

| The mechanism | What it prevents |
|---|---|
| **no application UPDATE or DELETE path** for `policy_revisions` | the supported operations cannot mutate a submitted revision |
| **no application UPDATE or DELETE path** for `policy_reviews` | the supported operations cannot alter or delete a review decision |
| `ON DELETE RESTRICT` on `policy_revisions.policy_id` and `policy_reviews.revision_id` | a referenced revision cannot be deleted out from under a review |
| `UNIQUE (revision_id)` on `policy_reviews` | a second final decision on one revision |
| `chk_policy_reviews_decision` | an unknown decision value |
| `chk_policy_revisions_change_reason` | an empty or whitespace-only change reason |
| `chk_policy_revisions_number_positive` | a non-positive revision number |
| `uq_policy_revisions_number` | two revisions with the same number on one policy |
| the **approval-invalidation mechanism** | clearing `approved_revision_id` **without** deleting the review row |

**The database-level enforcement that REMAINS** (no trigger needed):

```sql
ALTER TABLE policy_revisions
    ADD CONSTRAINT uq_policy_revisions_number
        UNIQUE (policy_id, revision_number),
    ADD CONSTRAINT chk_policy_revisions_number_positive
        CHECK (revision_number > 0),
    ADD CONSTRAINT chk_policy_revisions_change_reason
        CHECK (length(btrim(change_reason)) > 0);

ALTER TABLE policy_reviews
    ADD CONSTRAINT uq_policy_reviews_revision
        UNIQUE (revision_id),
    ADD CONSTRAINT chk_policy_reviews_decision
        CHECK (decision IN ('approved', 'changes_requested'));
```

**The honest direct-SQL limitation — stated as B-04 requires:**

> **A direct SQL `UPDATE` against the Detection database can still
> modify a submitted revision's `content_snapshot`, `content_hash`, or a
> review row's `decision`, and can still delete a revision or a review
> row where the `ON DELETE RESTRICT` FKs do not block it.** M15 does
> **not** install triggers to prevent this, per decision B-04.
>
> **What protects the data instead is the trust boundary.** The Detection
> database is not reachable by ordinary API callers; only the
> application's own service account writes to it. The immutability M15
> claims is therefore a property of **the supported application
> operations** plus the **database constraints** — and it is **not** a
> property of the database against a privileged direct-SQL actor.
>
> **This is a deliberate trade-off with a known cost.** It is recorded
> as an open item (M15-F-11) in `09-open-findings-and-decisions.md` so
> the residual risk is visible to the Leader and to any future auditor.

**The enforcement table — what is DB-enforced vs application-enforced:**

| The invariant | The enforcement | The level |
|---|---|---|
| the allowed lifecycle states | `chk_policies_status` | **database** |
| the status / is_active consistency | `chk_policies_status_active` | **database** |
| exactly one active policy | `idx_policies_single_active` | **database** |
| one revision number per policy | `uq_policy_revisions_number` | **database** |
| one final decision per revision | `uq_policy_reviews_revision` | **database** |
| a known decision value | `chk_policy_reviews_decision` | **database** |
| a non-empty change reason | `chk_policy_revisions_change_reason` | **database** |
| a revision cannot be deleted under a review | `ON DELETE RESTRICT` | **database** |
| a revision's content never changes | no UPDATE path in the application | **application** |
| a review decision is never altered | no UPDATE path in the application | **application** |
| an approval is invalidated by clearing the pointer | the update route | **application** |
| the self-approval prohibition | the review route's UUID comparison | **application** |
| the actor identity | the auth context | **application** |

### 2.6a The `policy_governance_events` table — the authoritative governance audit

> **Added by the M15-D1 Leader review.** The review history alone does
> not record every successful governance mutation. See
> `00-leader-design-decisions.md` §5.

**Why a new table is necessary — the inspection of the existing
mechanisms:**

| The existing mechanism | The database | Why it does **not** suffice |
|---|---|---|
| `audit_logs` | **Core** | a **different database** — it cannot be written in the Detection transaction, so it cannot be atomic with the governance change |
| `detection_logs` | Detection | the `stage` CHECK constraint limits it to `('rule_evaluation','ml_call','scoring','action_sent')`. It is the **detection pipeline** trail; reusing it would violate its CHECK constraint and corrupt its meaning |
| `alert_timeline` | Detection | the SOC's alert trail. The M15 task explicitly forbids treating a client-generated timeline entry as authoritative evidence of a review |
| `policy_reviews` | Detection | records only the **review decisions** — it is the review history, not the governance event log |

**The table:**

```sql
CREATE TABLE IF NOT EXISTS policy_governance_events (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    policy_id         UUID NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    revision_id       UUID REFERENCES policy_revisions(id) ON DELETE RESTRICT,
    actor_user_id     UUID NOT NULL,
    actor_role        TEXT NOT NULL,
    event_type        TEXT NOT NULL,
    previous_state    TEXT,
    new_state         TEXT,
    content_hash      TEXT,
    details           JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_policy_governance_events_type CHECK (event_type IN (
        'policy.created',
        'policy.edited',
        'policy.submitted',
        'policy.approved',
        'policy.changes_requested',
        'policy.approval_invalidated',
        'policy.activated',
        'policy.superseded'
    ))
);

CREATE INDEX idx_policy_governance_events_policy
    ON policy_governance_events (policy_id, created_at DESC);

CREATE INDEX idx_policy_governance_events_correlation
    ON policy_governance_events ((details->>'correlation_id'))
    WHERE details ? 'correlation_id';
```

**Every column the Leader required, mapped:**

| The requirement | The column |
|---|---|
| Event ID | `id` |
| Policy ID | `policy_id` |
| Revision ID where applicable | `revision_id` (nullable — a creation has no revision) |
| Actor user ID | `actor_user_id` |
| Actor role | `actor_role` |
| Event type | `event_type` (CHECK-constrained to the eight types) |
| Previous and new state | `previous_state`, `new_state` |
| Relevant content hash | `content_hash` |
| Structured event details | `details` (JSONB) |
| Server timestamp | `created_at` |

**The before/after evidence.** The `details` JSONB carries the
**structured** difference, so a reader can reconstruct **what** changed,
not merely **that** something changed:

```json
{
  "changed_fields": ["rules", "config"],
  "rules_added": ["impossible_travel"],
  "rules_removed": [],
  "rules_modified": ["multiple_failures"],
  "config_before": {"weights": {"rule": 0.4, "ml": 0.6}},
  "config_after":  {"weights": {"rule": 0.3, "ml": 0.7}},
  "content_hash_before": "sha256:...",
  "content_hash_after":  "sha256:...",
  "expected_updated_at": "2026-12-08T01:11:22.123456Z",
  "reason": "Raised the rule weight",
  "correlation_id": "..."
}
```

**The activation / supersession attribution.** A `correlation_id` is
generated **inside** the activation transaction and carried in the
`details` of **both** the `policy.superseded` and the `policy.activated`
events, so the two are attributable to the **same** authorized
operation:

```sql
SELECT policy_id, event_type, details->>'correlation_id'
  FROM policy_governance_events
 WHERE details->>'correlation_id' = :correlation_id
 ORDER BY created_at;
```

**This is local governance audit persistence — NOT an outbox.** There is
no poller, no broker, no worker, no retry. The events are written by the
**same transaction** as the mutation they describe; if that transaction
rolls back, the events roll back with it — which is **correct**.

**The impact on the table counts:**

| The count | Before | After |
|---|---|---|
| the Detection tables (the bootstrap assertion) | 7 | **10** |
| the legacy single-database tables | 23 | **26** |

The Detection count changes 7 → 9 (adding `policy_revisions` and
`policy_reviews`) → **10** (adding `policy_governance_events`).

**The drift check must NOT be relaxed.** `scripts/ci_bootstrap_postgres.sh:196`
asserts the exact count. The assertion is updated **in the same change**
as the schema. Weakening it would destroy the drift detector that the
script exists to provide.

### 2.7 The ORM models

```python
class PolicyRevision(Base):
    """An immutable snapshot of a policy's content at a point in time."""
    __tablename__ = "policy_revisions"
    __table_args__ = (
        UniqueConstraint("policy_id", "revision_number",
                         name="uq_policy_revisions_number"),
        Index("idx_policy_revisions_policy", "policy_id", "revision_number"),
    )

    id: Mapped[str] = Column(uuid_type(), primary_key=True, default=uuid4)
    policy_id: Mapped[str] = Column(uuid_type(), ForeignKey("policies.id",
                              ondelete="RESTRICT"), nullable=False)
    revision_number: Mapped[int] = Column(Integer, nullable=False)
    content_snapshot: Mapped[dict] = Column(JSON, nullable=False)
    content_hash: Mapped[str] = Column(Text, nullable=False)
    change_reason: Mapped[str] = Column(Text, nullable=False)
    validation_evidence: Mapped[dict] = Column(JSON, nullable=False, default=dict)
    # logical cross-DB reference to users.id in core-db
    submitted_by_user_id: Mapped[str] = Column(uuid_type(), nullable=False)
    submitted_at: Mapped[datetime] = Column(DateTime(timezone=True), nullable=False, default=now_utc)
    comparison_baseline_policy_id: Mapped[Optional[str]] = Column(uuid_type(), nullable=True)
```

**Two ORM details that matter:**

1. **The `JSON` type, not a JSONB-specific type.** The existing `Policy`
   model uses `Column(JSON, ...)` for `rules` and `config`
   (`app/models.py:558-559`) — the JSON type maps to `JSONB` on
   PostgreSQL and to `JSON` on SQLite. M15 follows the same convention so
   the SQLite-backed unit tests work unchanged.
2. **The `Index` on `("policy_id", "revision_number")` is declared
   ascending in the ORM while the SQL migration creates it `DESC`.** The
   ORM index is only used by the SQLite unit tests; the PostgreSQL index
   comes from the migration. This mirrors the existing pattern in the
   codebase, where the ORM mirrors the PostgreSQL partial unique index
   for the same reason (`app/models.py:539-551`).

---

## 3. The migration

### 3.1 The file

**`infra/postgres/migrations/v3.4/002-policy-governance.sql`**

**The naming follows the M14 convention exactly** — one file per
numbered change, in the `v3.4/` directory, with the header comment block
that states the target, what it does, the safety properties and the
usage.

### 3.2 The structure

The M14 migration's structure is: **PRE-FLIGHT → DDL → VERIFY the
catalogue → COMMIT → a ROLLBACK/RECOVERY note.** M15 follows it:

| Step | What |
|---|---|
| **Step 1** | **PRE-FLIGHT** — the legacy classification and the incompatible-data detection |
| **Step 2** | **DDL** — the columns, the tables, the constraints, the indexes (**no triggers** — B-04) |
| **Step 3** | **VERIFY the catalogue** — read the real definitions out of `pg_catalog` and refuse to finish unless they match |
| — | `COMMIT;` |
| — | the **ROLLBACK / RECOVERY** note |

### 3.3 Step 1 — the pre-flight and the legacy classification

**The classification rule**, exactly the one the M15 task proposes:

| The legacy record | Classified as | `status_source` |
|---|---|---|
| `is_active = TRUE` | `active` | `legacy_active` |
| `activated_at IS NOT NULL AND is_active = FALSE` | `superseded` | `legacy_active` |
| `activated_at IS NULL AND is_active = FALSE` | `draft` | `lifecycle` |

**The SQL:**

```sql
UPDATE policies SET status = 'active',      status_source = 'legacy_active'
 WHERE is_active = TRUE;

UPDATE policies SET status = 'superseded',  status_source = 'legacy_active'
 WHERE is_active = FALSE AND activated_at IS NOT NULL;

UPDATE policies SET status = 'draft',       status_source = 'lifecycle'
 WHERE is_active = FALSE AND activated_at IS NULL;
```

**Why `status_source = 'lifecycle'` for a never-activated legacy
policy.** It was never activated and never reviewed; its state is simply
"a draft". The `lifecycle` marker is accurate — nothing about it is
special. The `legacy_active` marker is reserved for the policies that
were **in force**, because for those the state is a *fact about the past*
that no human approval backs.

**The explicit legacy provenance** the task requires — "Existing active
policy → active, with explicit legacy provenance" — is
`status_source = 'legacy_active'`, and it is **exposed in the API**
(`01-policy-business-rules.md` §2.3) so the UI can label it.

> **No fabricated approvals.** The migration creates **no**
> `policy_reviews` row. There is no reviewer id, no approval timestamp
> and no `approved_revision_id` for any legacy policy. A legacy active
> policy keeps operating because **it is active** — which is a
> different fact from "it was approved by a human Manager", and M15
> never conflates the two.

> **No legacy approval exemption.** There is no code path that lets a
> policy without a real `policy_reviews` row be activated. The
> activation route requires an approved revision with an approval
> record, without exception. A legacy active policy does not need one —
> it is already active — but it could not be re-activated even if
> someone tried.

### 3.4 Step 1 — the incompatible-data detection

> *"Detect inconsistent historical timestamps or incompatible records and
> stop safely rather than guessing their intended status."*

The pre-flight **refuses** the migration when the legacy data cannot be
classified unambiguously:

```sql
DO $$
DECLARE
    v_bad text;
BEGIN
    -- (1) More than one active policy: the single-active invariant is
    --     already broken in the historical data.
    SELECT string_agg(version, ', ' ORDER BY version) INTO v_bad
      FROM policies WHERE is_active = TRUE
     HAVING count(*) > 1;

    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION
            'M15 pre-flight FAILED: more than one policy is marked active (%). '
            'The single-active-policy invariant is already broken in the historical data. '
            'No data was changed.', v_bad
            USING HINT = 'SELECT id, version, activated_at FROM policies WHERE is_active = TRUE;';
    END IF;

    -- (2) An activation timestamp that precedes the deactivation timestamp.
    SELECT string_agg(version, ', ' ORDER BY version) INTO v_bad
      FROM policies
     WHERE activated_at IS NOT NULL
       AND deactivated_at IS NOT NULL
       AND deactivated_at < activated_at;

    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION
            'M15 pre-flight FAILED: policy version(s) % have deactivated_at BEFORE activated_at. '
            'The historical timeline is inconsistent and the intended status cannot be inferred. '
            'No data was changed.', v_bad
            USING HINT = 'SELECT version, activated_at, deactivated_at FROM policies '
                         'WHERE activated_at IS NOT NULL AND deactivated_at IS NOT NULL;';
    END IF;

    -- (3) A policy that was deactivated but never activated.
    SELECT string_agg(version, ', ' ORDER BY version) INTO v_bad
      FROM policies
     WHERE activated_at IS NULL AND deactivated_at IS NOT NULL;

    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION
            'M15 pre-flight FAILED: policy version(s) % carry a deactivation timestamp but no '
            'activation timestamp. The historical record is inconsistent. No data was changed.', v_bad
            USING HINT = 'SELECT version, activated_at, deactivated_at FROM policies '
                         'WHERE activated_at IS NULL AND deactivated_at IS NOT NULL;';
    END IF;

    -- (4) A policy that is active but carries a deactivation timestamp.
    SELECT string_agg(version, ', ' ORDER BY version) INTO v_bad
      FROM policies
     WHERE is_active = TRUE AND deactivated_at IS NOT NULL;

    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION
            'M15 pre-flight FAILED: policy version(s) % are active but also carry a deactivation '
            'timestamp. The historical record is inconsistent. No data was changed.', v_bad
            USING HINT = 'SELECT version, is_active, activated_at, deactivated_at FROM policies '
                         'WHERE is_active = TRUE;';
    END IF;
END
$$;
```

**The four conditions, and what each one means:**

| # | Condition | Why it cannot be guessed |
|---|---|---|
| 1 | more than one `is_active = TRUE` | the single-active invariant is already broken; which one is "the" active policy is unknown, and picking one would be a guess |
| 2 | `deactivated_at < activated_at` | the timeline is impossible; the intended status is unknown |
| 3 | `activated_at IS NULL AND deactivated_at IS NOT NULL` | a policy was "deactivated" without ever being activated — the record is inconsistent |
| 4 | `is_active = TRUE AND deactivated_at IS NOT NULL` | a policy is active *and* recorded as deactivated — the two facts contradict |

> **The pre-flight runs BEFORE the DDL**, exactly as the M14 migration
> does, so an abort leaves the database **exactly as it was**. The
> `RAISE EXCEPTION` happens inside the migration's own transaction, so
> PostgreSQL rolls it back automatically. **Nothing was changed.**

### 3.5 Step 2 — the DDL

The DDL is a sequence of `ALTER TABLE … ADD COLUMN IF NOT EXISTS`,
`CREATE TABLE IF NOT EXISTS`, `DO $$ … ADD CONSTRAINT … $$` (guarded on
`NOT EXISTS`), `CREATE INDEX IF NOT EXISTS` and `CREATE OR REPLACE
FUNCTION` + a guarded `CREATE TRIGGER`.

**Every statement is idempotent**, so re-running the migration on an
already-migrated database is safe — a requirement the M15 task states
("Safe rerun behavior").

**The constraint guard.** PostgreSQL has no `ADD CONSTRAINT IF NOT
EXISTS`, so each constraint is added inside a `DO` block that checks
`pg_constraint` first:

```sql
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'chk_policies_status'
          AND conrelid = 'policies'::regclass
    ) THEN
        ALTER TABLE policies ADD CONSTRAINT chk_policies_status
            CHECK (status IN ('draft','pending_review','changes_requested',
                              'approved','active','superseded'));
    END IF;
END
$$;
```

> **This is the M14-R1 lesson applied.** The M14-R1 review found that
> `CREATE UNIQUE INDEX IF NOT EXISTS` is a **silent no-op** when an index
> with the same name but a different definition already exists (MIG11).
> M15 therefore (a) uses the `pg_constraint` guard rather than assuming
> a name is free, and (b) **verifies the resulting catalogue in Step 3**
> — so a pre-existing object with the right name and the wrong definition
> is caught rather than silently accepted.

### 3.6 Step 3 — verify the catalogue

The M14-R1 Step 3 is the model. M15's verification reads the **real**
definitions out of `pg_catalog` and refuses to finish unless they match:

| Verified | How |
|---|---|
| the `status` column exists and is `NOT NULL` with the default `'draft'` | `information_schema.columns` |
| the `status` CHECK constraint exists and its definition contains all six states | `pg_get_constraintdef` |
| the `status`/`is_active` CHECK constraint exists and its definition references both columns | `pg_get_constraintdef` |
| `policy_revisions` exists with the expected columns | `information_schema.columns` |
| the `uq_policy_revisions_number` constraint exists **and covers `policy_id` and `revision_number`** | `pg_get_constraintdef` |
| the `uq_policy_reviews_revision` constraint exists **and covers `revision_id`** | `pg_get_constraintdef` |
| the `chk_policy_reviews_decision` constraint covers the two decisions | `pg_get_constraintdef` |
| the `policy_governance_events` table exists with the expected columns and the eight event types | `information_schema.columns` + `pg_constraint` |
| **no** immutability trigger exists on `policy_revisions` or `policy_reviews` | `pg_trigger` — the count must be **zero** (B-04) |
| the `idx_policies_single_active` partial unique index is still intact | `pg_index` / `pg_get_expr(indpred)` — the same check M14-R1 wrote, re-used verbatim |
| every policy has a status in the allowed set | a `SELECT count(*)` query |

**A failure aborts the whole migration** — the `RAISE EXCEPTION` is
inside the transaction, so nothing is committed.

### 3.7 The rollback / recovery procedure

```sql
-- ROLLBACK (only if the migration must be undone):
BEGIN;
DROP TABLE IF EXISTS policy_governance_events;
DROP FUNCTION IF EXISTS policy_reviews_append_only();
DROP FUNCTION IF EXISTS policy_revisions_immutable();
ALTER TABLE policy_reviews DROP CONSTRAINT IF EXISTS chk_policy_reviews_decision;
ALTER TABLE policy_reviews DROP CONSTRAINT IF EXISTS uq_policy_reviews_revision;
ALTER TABLE policy_revisions DROP CONSTRAINT IF EXISTS chk_policy_revisions_change_reason;
ALTER TABLE policy_revisions DROP CONSTRAINT IF EXISTS chk_policy_revisions_number_positive;
ALTER TABLE policy_revisions DROP CONSTRAINT IF EXISTS uq_policy_revisions_number;
DROP TABLE IF EXISTS policy_reviews;
DROP TABLE IF EXISTS policy_revisions;
ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_approved_revision;
ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_status_active;
ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_status_source;
ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_status;
ALTER TABLE policies DROP COLUMN IF EXISTS superseded_at;
ALTER TABLE policies DROP COLUMN IF EXISTS approved_at;
ALTER TABLE policies DROP COLUMN IF EXISTS approved_revision_id;
ALTER TABLE policies DROP COLUMN IF EXISTS current_revision_id;
ALTER TABLE policies DROP COLUMN IF EXISTS status_source;
ALTER TABLE policies DROP COLUMN IF EXISTS status;
COMMIT;
```

**The rollback is destructive of the M15 data** — it removes the review
history. It is documented **for completeness**, and the procedure notes
that it must not be run against a database that has already been used
for governance. **The preferred recovery is forward, not backward:** fix
the cause and re-run the migration, which is idempotent.

**If the pre-flight aborted, there is nothing to roll back** — the
transaction was rolled back automatically.

### 3.8 The fresh-install schema

**`infra/postgres/schema-detection-v3.4.sql`** — the v3.4 Detection schema
for a fresh installation.

**It contains the same columns, constraints and indexes as the
migration produces.** The relationship between the two is the same as in
M14: the migration is the **upgrade** path, the schema file is the
**fresh-install** path, and they must converge.

**The historical `infra/postgres/schema-detection-v3.3.sql` is NOT
modified.** It stays byte-identical — it is the historical baseline and
is preserved exactly as M14 left `schema-core-v3.3.sql` untouched.
The v3.4 file is a **new** file.

**The bootstrap seed.** The fresh-install schema seeds the canonical
policy with `status = 'active'` and `status_source = 'bootstrap'` — the
explicit, narrowly-scoped provenance that §4 requires. It creates **no**
`policy_reviews` row and **no** reviewer identity.

---

## 4. The bootstrap exception

### 4.1 The requirement

> *"Any active seed policy used on a fresh install must have explicit,
> narrowly scoped bootstrap provenance. It must not pretend to have been
> approved by a human Manager. The bootstrap path must not be available
> to ordinary API callers. Document and test the bootstrap exception, or
> propose a safer equivalent if the existing architecture requires one."*

### 4.2 The design

| Aspect | Design |
|---|---|
| **Provenance** | `status_source = 'bootstrap'` — a distinct value from `lifecycle` and `legacy_active` |
| **The seed** | the canonical policy, inserted by the **bootstrap script** with `status = 'active'`, `is_active = TRUE`, `status_source = 'bootstrap'` |
| **No review record** | the seed creates **no** `policy_reviews` row and **no** reviewer id |
| **No approval exemption** | the activation route has **no** path that accepts a bootstrap policy — the bootstrap policy is active from the start and is never activated |
| **Reachability** | the seed is applied by `scripts/ci_bootstrap_postgres.sh` / the schema file — **never** by an API route. **There is no endpoint that can create a bootstrap policy.** |
| **Visibility** | `status_source` is returned by the API, so the UI can label it *"chính sách khởi tạo"* rather than presenting it as an approved policy |
| **Readiness** | the `chk_policies_status_active` constraint requires `(status = 'active') = is_active` — the seed sets both |

### 4.3 The safer equivalent

> *"…or propose a safer equivalent if the existing architecture requires
> one."*

**The existing architecture does NOT require the bootstrap exception.**
A fresh installation could simply start with **no active policy**, and
the existing no-policy fallback would apply
(`app/detection.py:643-663` — allow, `risk_level="low"`,
`ml_status="unavailable"`).

**The trade-off, stated plainly:**

| Option | Consequence |
|---|---|
| **(A) bootstrap seed with `status_source = 'bootstrap'`** | a fresh install has a working policy immediately; the provenance is explicit and never implies a human review |
| **(B) no seed — start with no active policy** | a fresh install has **no** policy until an Admin creates, submits, gets approved and activates one. The **full M15 governance flow** is exercised from the very first policy, and **no** policy can ever exist without a real approval. The runtime falls back to the documented legacy no-policy behaviour until then. |

> **Recommendation: (A), with the provenance mandatory.** The reason is
> that the demo and CI stacks depend on a working policy, and (A) keeps
> that working with an **explicit** marker. **But (B) is the strictly
> safer option** and is the only one in which *no* policy can ever exist
> without a human approval.

> **This is a business decision and it is raised for the Leader**
> (`00-baseline-and-scope.md` §8 item 7, `09-open-findings-and-decisions.md`).
> M15 will implement **(A)** — the task's own proposed classification
> assumes a fresh install has an active policy and asks for its
> provenance to be explicit — but the provenance will be visible and
> unambiguous, and the alternative is documented.

---

## 5. The artefacts that must be inspected and updated

The M15 task lists them: *"Bootstrap scripts. CI bootstrap. ORM test
metadata. Seed scripts. Demo fixtures. PostgreSQL integration fixtures."*

| Artefact | What M15 must change | Status |
|---|---|---|
| `infra/postgres/schema-detection-v3.3.sql` | **nothing** — preserved byte-identical | verified unchanged |
| `infra/postgres/schema-detection-v3.4.sql` | **new** — the fresh-install Detection schema | to create |
| `infra/postgres/migrations/v3.4/002-policy-governance.sql` | **new** — the migration | to create |
| `infra/postgres/init/00-init-databases.sh` | the database creation list, if the Detection DB name changes — **it does not** | to verify, likely unchanged |
| `scripts/ci_bootstrap_postgres.sh` | apply the v3.4 Detection schema and the migration; seed with the bootstrap provenance | to update |
| `scripts/ci_bootstrap_demo_databases.sh` | the same, for the demo databases | to update |
| `scripts/demo_seed_demo.py` | the seeded policies' `status`/`status_source` | to update || `scripts/demo_scenarios.py` | the demo scenarios that assume a directly-activated policy | to update |
| `app/models.py` | the `Policy` extension, the two new models | to update |
| `tests/conftest.py` (ORM metadata) | the SQLite test metadata must create the new tables and columns | to update |
| the PostgreSQL integration fixtures | the new tables must be created in the isolated test databases | to update |
| `tests/test_postgres_policy_crud.py` | the existing policy CRUD tests — they must keep passing unchanged where the semantics are unchanged | to verify |

> **The "ORM test metadata" point is the one that bites.** The existing
> tests create the schema from the ORM metadata, so the new columns and
> tables must be in the ORM models or the SQLite-backed tests will fail
> with "no such column". M15 will verify this explicitly rather than
> discovering it as a test failure.

### 5.1 The table-count assertions — a concrete trap

**The CI bootstrap asserts the exact table count of every database**
(`scripts/ci_bootstrap_postgres.sh:190-198`):

```bash
log "sentinel_core_test:      ${core_tables} base tables (expected 13)"
log "sentinel_detection_test: ${detection_tables} base tables (expected 10)"
log "sentinel_ml_test:        ${ml_tables} base tables (expected 3), ${ml_views} view(s) (expected 1)"

[ "${core_tables}" -eq 13 ]      || fail "…expected 13"
[ "${detection_tables}" -eq 10 ] || fail "…expected 10"
[ "${ml_tables}" -eq 3 ]         || fail "…expected 3"
```

> **M15 adds two tables to the Detection context, so the expected count
> becomes 9 — and the assertion must be updated in the same commit as
> the schema change.** If it is not, the CI bootstrap **fails loudly**
> (which is the correct behaviour — it is the drift detector the
> comment describes: *"CI fails loudly when a schema file drifts instead
> of silently running against an incomplete database"*).

**The legacy single-database layout** is affected too. The bootstrap loads
all three schemas into the legacy database
(`scripts/ci_bootstrap_postgres.sh:170-178`) and asserts **26** base
tables. Two new Detection tables make it **25**.

**The Detection schema file the bootstrap loads must change** from
`schema-detection-v3.3.sql` to `schema-detection-v3.4.sql` — in three
places in the script (the precondition check at line 73, the load at
line 163, and the legacy load at line 173).

> **The M15 change list must therefore include the CI bootstrap's
> expected counts.** This is exactly the class of "silent drift" the
> M14-R1 review caught with the `IF NOT EXISTS` index (MIG11), and it is
> listed here so it is not forgotten.

---

## 5.2 The entity relationship diagram

**The M15 governance model — three new entities around `policies`.**

```mermaid
erDiagram
    policies ||--o{ policy_revisions : "has revisions"
    policies ||--o{ policy_reviews : "has reviews"
    policies ||--o{ policy_governance_events : "has governance events"
    policy_revisions ||--o| policy_reviews : "receives at most one decision"
    policy_revisions ||--o{ policy_governance_events : "referenced by"

    policies {
        uuid id PK
        text status "NOT NULL - the six lifecycle states"
        boolean is_active "NOT NULL - the single active slot"
        text status_source "NOT NULL - provenance, read-only"
        uuid current_revision_id "the submitted revision"
        uuid approved_revision_id "the approved revision"
        uuid created_by "immutable author UUID"
        timestamptz approved_at
        timestamptz activated_at
        timestamptz superseded_at
    }

    policy_revisions {
        uuid id PK
        uuid policy_id FK
        int revision_number "monotonic per policy"
        jsonb content_snapshot "the immutable reviewed content"
        text content_hash "server-computed, deterministic"
        text change_reason "the submitter's statement"
        jsonb validation_evidence "the server's verdict"
        uuid submitted_by_user_id "immutable submitter UUID"
        timestamptz submitted_at
    }

    policy_reviews {
        uuid id PK
        uuid revision_id FK "UNIQUE - at most one final decision"
        uuid policy_id FK
        uuid reviewed_by_user_id "immutable reviewer UUID"
        text decision "approved | changes_requested"
        text review_comment
        timestamptz reviewed_at
    }

    policy_governance_events {
        uuid id PK
        uuid policy_id FK
        uuid revision_id FK "nullable"
        uuid actor_user_id
        text actor_role
        text event_type "the eight governance event types"
        text previous_state
        text new_state
        text content_hash
        jsonb details "structured before/after evidence"
        timestamptz created_at
    }
```

**The relationship summary:**

| The relationship | The cardinality | The enforcement |
|---|---|---|
| `policies` → `policy_revisions` | one-to-many | `policy_revisions.policy_id` FK, `ON DELETE RESTRICT` |
| `policies` → `policy_reviews` | one-to-many | `policy_reviews.policy_id` FK |
| `policy_revisions` → `policy_reviews` | one-to-**zero-or-one** | `UNIQUE (revision_id)` — **at most one final decision per submitted revision** |
| `policies` → `policy_governance_events` | one-to-many | `policy_governance_events.policy_id` FK, `ON DELETE RESTRICT` |
| `policy_revisions` → `policy_governance_events` | one-to-many (nullable) | `policy_governance_events.revision_id` FK, `ON DELETE RESTRICT` |
| `policies` → the active slot | **exactly one** | `idx_policies_single_active` + `chk_policies_status_active` |

**The revision ownership boundary.** `policy_revisions.policy_id` is the
**sole** ownership anchor. A revision belongs to exactly one policy, and
the review and activation routes verify that the revision's `policy_id`
matches the policy in the request path. A revision from another policy
is **409** — never silently accepted, never crossed. Tested by **T17**.

## 6. The isolation rules

> *"Never apply migrations to a production or shared database. Never drop
> shared schemas. Use dedicated isolated PostgreSQL test databases."*

| Rule | How M15 honours it |
|---|---|
| **Never a production or shared database** | every migration run in the M15 work is against a **dedicated, disposable** database created for the test. The M14 runbook pattern (`docs/v3.4/M14/03-database-migration.md`) is reused |
| **Never drop a shared schema** | the migration contains **no** `DROP SCHEMA`, no `DROP DATABASE`, no `TRUNCATE`. The only `DROP` statements are in the documented rollback block, which is not executed by the migration |
| **Isolated test databases** | each migration test creates its own database, applies the v3.3 schema, seeds representative data, runs the migration and asserts the result |
| **The migration is read-only on the historical data** apart from the `status` classification | the pre-flight reads; the DDL adds structure; the classification updates three columns. **No policy row is deleted, and no historical `risk_assessment` or `login_attempt` is touched** |

**The migration touches only the `policies` table's governance columns.**
`risk_assessments.policy_id` and `login_attempts.policy_id` keep pointing
at the same policy ids — **"Preserve historical policy IDs and
foreign-key relationships"** (§6 of the M15 task) is satisfied by
construction: M15 never deletes a policy and never changes its id.

---

## 7. The migration test plan

The M15 task requires migration tests covering: fresh bootstrap, upgrade
from representative v3.3 data, preservation of historical records,
legacy classification, incompatible-data detection, schema/catalogue
equivalence, failed-migration rollback and safe rerun.

| Test | What it asserts | Test ID |
|---|---|---|
| fresh bootstrap | the v3.4 Detection schema creates the new tables and the seed has `status_source = 'bootstrap'` and **no** review row | POL-02 |
| upgrade from v3.3 data | applying the migration to a v3.3-shaped database succeeds | POL-02 |
| legacy classification | an active policy → `active`/`legacy_active`; an activated-but-inactive one → `superseded`; a never-activated one → `draft` | POL-02 |
| **no fabricated approvals** | after the migration, `policy_reviews` is **empty** — no reviewer id, no timestamp | POL-02 |
| incompatible data (×4) | each of the four pre-flight conditions aborts the migration and **changes nothing** | POL-02 |
| catalogue equivalence | the migration's result and the fresh-install schema produce the **same** catalogue for the new objects | POL-02 |
| failed migration rollback | an aborted migration leaves the database byte-identical to before | POL-02 |
| safe rerun | running the migration twice is a no-op | POL-02 |
| historical preservation | every pre-existing policy id, version and `risk_assessments` row survives unchanged | POL-02 |
| the single-active index survives | `idx_policies_single_active` is still a valid, ready, unique partial index | POL-02 |

---

## 8. The decision points

| # | Decision | The recommendation | Where it is recorded |
|---|---|---|---|
| 1 | The CHECK constraints (`status`, `status`/`is_active`, the approval pointer) | **implement them** — they make the invariants database-enforced | `00` §8 item 1 |
| 2 | The immutability triggers | **NOT implemented** — Leader decision **B-04** forbids them. The in-place-UPDATE hole against a privileged direct-SQL actor is documented as an open item (M15-F-11) | `00-leader-design-decisions.md` §2.5 |
| 3 | The `current_revision_id` / `approved_revision_id` FKs | **no FK** (circular); the integrity comes from `policy_revisions.policy_id` + the application | §2.1 |
| 4 | The bootstrap seed vs no seed | **(A)** — with the provenance visible; **(B)** is the strictly safer alternative | §4.3 |
| 5 | Whether `status_source` is exposed in the API | **expose it** — the provenance is only meaningful if it is visible | §4.2 |
