# M15 — 00 — Leader Design Decisions

> **Milestone:** M15-D1 — Leader Design Corrections and Gate Preparation
> **Date:** 2026-12-08
> **Phase:** **DESIGN CORRECTION** — no application source was modified
> **Status:** the M15 implementation gate remains **CLOSED**
>
> **This document records the Leader's binding decisions B-01 through B-08
> and the mandatory concurrency and audit corrections. It supersedes the
> corresponding proposals in `00-baseline-and-scope.md` §6 and §8.**

---

## 1. The Leader's verdict and the gate

| Item | Status |
|---|---|
| the M15 read-only preparation | **ACCEPTED** as preparation evidence |
| the concurrency and audit design | **CHANGES REQUIRED** |
| the M15 implementation gate | **CLOSED** |
| M14 source-level acceptance | **still pending** — independent review of the portable M14-R1 bundle |
| application source modifications | **NOT PERMITTED** |
| migration execution | **NOT PERMITTED** |
| commit / push / merge | **NOT PERMITTED** |
| M15 implementation | **NOT STARTED** |

**What this milestone authorises:** updating the M15 **design documents**
and preparing the requested review artifacts. Nothing else.

> **The corrections in §3 and §4 are corrections to a *proposal*, not to
> *code*.** No M15 code exists. Every "the implementation will…" in these
> documents is a **plan**, and the documents use planning language
> deliberately. No planned test is presented as an executed test.

---

## 2. The binding decision matrix — B-01 through B-08

### 2.1 The summary

| ID | The Leader's decision | The effect on the M15 design |
|---|---|---|
| **B-01** | **No mandatory re-review solely because the active policy changes.** Preserve and expose the comparison baseline; indicate when it differs from the current active policy. | The `approved` state is **not** invalidated by a baseline change. The comparison baseline is stored and **exposed**; a `comparison_baseline_changed` flag tells the reader when the baseline differs from the current active policy. **No re-review requirement is added.** |
| **B-02** | **Preserve the existing default-policy bootstrap behavior.** Allow narrowly scoped bootstrap and legacy migration exceptions. Ordinary API callers must never create or assign these exemptions. Never fabricate human approvals. | The bootstrap seed stays, with `status_source = 'bootstrap'`. The legacy migration exemption stays, with `status_source = 'legacy_active'`. **Neither is reachable through any API body** — the server-owned field set includes `status_source`, and the bootstrap path is a script, not a route. No `policy_reviews` row is ever fabricated. |
| **B-03** | **Implement database CHECK constraints** for the allowed lifecycle states and for the consistency between `status` and `is_active`. **Both fields must be NOT NULL.** Preserve the single-active partial unique index. | `chk_policies_status`, `chk_policies_status_active` are **mandatory**. `policies.status` and `policies.is_active` are both `NOT NULL`. `idx_policies_single_active` is preserved unchanged. |
| **B-04** | **Do NOT introduce immutability triggers in M15.** Enforce immutability through supported application operations and appropriate database constraints. Document direct-SQL limitations honestly. | The `trg_policy_revisions_immutable` and `trg_policy_reviews_append_only` triggers from the previous proposal are **REMOVED**. Immutability is enforced by: no application UPDATE/DELETE path, `ON DELETE RESTRICT` on the FKs, and the `UNIQUE (revision_id)` constraint. **The direct-SQL limitation is stated explicitly and honestly** — see §3.3. |
| **B-05** | **Preserve existing HTTP validation contracts**, including the intentional legacy HTTP 400 responses. Use 422 for new request-schema validation, 409 for lifecycle and concurrency conflicts, 403 for authorization or self-approval violations. | The existing create/edit invalid-policy responses **stay 400**. The **new** M15 bodies use **422** for schema validation, **409** for lifecycle/concurrency, **403** for authorization/self-approval. This is the previous proposal's option (a) — now it is **binding**, not a recommendation. |
| **B-06** | **Expose read-only policy provenance** through `status_source` or an equivalent clearly defined field. **Distinguish origin from approval state.** | `status_source` is **read-only and exposed** in the API. It answers *"where did this policy come from?"*. The `status` field answers *"where is it in the lifecycle?"*. The two are **never conflated** — a `bootstrap` policy has `status = 'active'` but **no approval state at all**. |
| **B-07** | **One independent Manager account is sufficient.** Do not introduce quorum, a second approver, or privileged-account provisioning changes. | The M15 state machine keeps **one** approver. No quorum. The second-approver control (M14 E-06 / R-01) stays **OPEN and documented** — it is explicitly out of scope. |
| **B-08** | **Display accurate bootstrap, legacy and reviewed provenance in the existing policy UI.** Never present a bootstrap or migrated policy as human-approved without actual evidence. | The policy UI gains the three provenance labels — *bootstrap*, *legacy*, *reviewed*. The list and the detail show them. A bootstrap or migrated policy is **never** rendered as human-approved. |

### 2.2 B-01 — the comparison baseline, in detail

**The rule.** The comparison baseline is recorded and exposed. It does
**not** gate the approval.

| Situation | The behaviour |
|---|---|
| the revision is submitted | the currently active policy is recorded as the revision's `comparison_baseline_policy_id` |
| the review | the reviewer sees the diff against that baseline |
| the active policy changes while the revision is pending | the revision's approval is **unaffected**. The response exposes `comparison_baseline_changed: true` |
| the activation | the activation succeeds. The response exposes `comparison_baseline_changed` |

**What B-01 explicitly forbids.** M15 must **not**:

* invalidate the `approved_revision_id` because the baseline changed;
* reject an activation because the baseline changed;
* add a "re-review required" flag that blocks anything.

> **The correction to the previous proposal.** The earlier design
> proposed that the comparison baseline change would be *surfaced* and
> that the re-review question would be *reported but not decided*
> (`01-policy-business-rules.md` §6.6 of the baseline / D-06). B-01 now
> settles it: **no mandatory re-review**, and the implementation must
> not build a mechanism that could later be read as one.

### 2.3 B-02 — the narrowly scoped exemptions

**The bootstrap exception.**

| Aspect | The rule |
|---|---|
| what exists | the seeded default policy, `status = 'active'`, `status_source = 'bootstrap'` |
| how it is created | the **bootstrap script / fresh-install schema** only |
| who can reach it | **no API route.** There is no endpoint that creates or assigns `status_source` |
| client injection | `status_source` is in the **server-owned field set** → a client that supplies it gets a **named 422** |
| review record | **none**. The bootstrap creates no `policy_reviews` row and no reviewer identity |
| activation | the bootstrap policy is **never activated** — it is active from the start. The activation route has **no** bootstrap exemption |

**The legacy migration exception.**

| Aspect | The rule |
|---|---|
| what exists | the pre-M15 policies, classified by the migration |
| how it is created | the **migration only** |
| client injection | same as above — `status_source` is server-owned |
| review record | **none**. The migration creates no `policy_reviews` row, no reviewer id, no approval timestamp |
| activation | a legacy policy is **never re-activated**. A superseded legacy policy cannot be reactivated; a new version is required |

> **The invariant that makes both safe.** The only two writers of
> `status_source` are the **bootstrap script** and the **migration**.
> Both are database-level or script-level operations, never request
> paths. And because `status_source` is server-owned in the request
> schemas, an ordinary API caller **cannot** mint an exemption.

### 2.4 B-03 — the mandatory constraints

```sql
-- Both NOT NULL.
status     TEXT NOT NULL DEFAULT 'draft',
is_active  BOOLEAN NOT NULL DEFAULT FALSE,

-- The allowed lifecycle states.
CONSTRAINT chk_policies_status
    CHECK (status IN ('draft','pending_review','changes_requested',
                      'approved','active','superseded')),

-- The status / is_active consistency.
CONSTRAINT chk_policies_status_active
    CHECK ((status = 'active') = is_active),
```

**`is_active` is already `NOT NULL`** in the existing schema
(`schema-detection-v3.3.sql:91`) — M15 preserves it and must **not**
make it nullable.

**The single-active partial unique index is preserved unchanged:**

```sql
CREATE UNIQUE INDEX idx_policies_single_active
    ON policies ((1))
    WHERE is_active = TRUE;
```

### 2.5 B-04 — immutability without triggers

**What M15 enforces:**

| Mechanism | What it prevents |
|---|---|
| no application UPDATE or DELETE path for `policy_revisions` | the supported operations cannot mutate a revision |
| no application UPDATE or DELETE path for `policy_reviews` | the supported operations cannot alter a review |
| `ON DELETE RESTRICT` on `policy_revisions.policy_id` and `policy_reviews.revision_id` | a referenced revision cannot be deleted out from under a review |
| `UNIQUE (revision_id)` on `policy_reviews` | a second final decision on one revision |
| `chk_policy_reviews_decision` | an unknown decision value |
| `chk_policy_revisions_change_reason` | an empty or whitespace-only change reason |
| the approval-invalidation mechanism | clearing `approved_revision_id` **without** deleting the review row |

**The honest direct-SQL limitation — stated as B-04 requires:**

> **A direct SQL `UPDATE` against the Detection database can still modify
> a submitted revision's `content_snapshot`, `content_hash`, or a
> review row's `decision`, and can still delete a revision or a review
> row if the `ON DELETE RESTRICT` FKs do not block it.** M15 does
> **not** install triggers to prevent this, per decision B-04.
>
> **What protects the data instead is the trust boundary:** the Detection
> database is not reachable by ordinary API callers; only the
> application's own service account writes to it. The immutability
> M15 claims is therefore a property of **the supported application
> operations** plus the **database constraints**, and it is **not** a
> property of the database against a privileged direct-SQL actor.
>
> **This is a deliberate trade-off with a known cost**, and it is
> recorded in `09-open-findings-and-decisions.md` as a new open item
> (M15-F-11) so that the residual risk is visible to the Leader and to
> any future auditor.

### 2.6 B-05 — the status-code map, now binding

| Condition | The status | Which routes |
|---|---|---|
| an invalid policy on the **existing** create/edit bodies | **400** *(legacy, preserved)* | `POST /policies`, `PUT /policies/{id}` |
| a new **request-schema** validation failure | **422** | submit, approve, request-changes, activate |
| an invalid policy on the **new** M15 bodies | **422** | submit, activate |
| an invalid lifecycle transition | **409** | all the M15 transition routes |
| a stale revision | **409** | approve, request-changes, activate |
| a content-hash mismatch | **409** | activate |
| a concurrency conflict | **409** | edit, submit, activate |
| a duplicate version | **409** *(legacy, preserved)* | create |
| an authorization failure | **403** | all the M15 routes |
| a **self-approval** violation | **403** | approve, request-changes |
| a missing resource | **404** | all |
| unauthenticated | **401** | all |

> **The important consequence.** The legacy 400 on the existing create /
> edit bodies is **preserved exactly**. The new M15 bodies use 422. A
> client that already handles 400 for an invalid policy keeps working.

### 2.7 B-06 — origin versus approval state

**Two different questions, two different fields.**

| Question | The field | The values |
|---|---|---|
| *"Where did this policy come from?"* | `status_source` | `lifecycle`, `legacy_active`, `bootstrap` |
| *"Where is it in the lifecycle?"* | `status` | the six lifecycle states |
| *"Has a human actually approved it?"* | the **review history** | a `policy_reviews` row with `decision = 'approved'` |

> **The distinction B-06 requires.** A `bootstrap` policy has
> `status = 'active'` — it is in force — but it has **no approval
> state at all**, because no `policy_reviews` row exists for it. The
> API must never report such a policy as "approved". The API therefore
> reports the approval state **from the review history**, not from
> `status`.

**The API surface for provenance** (read-only, in the list and the
detail):

```json
{
  "status": "active",
  "status_source": "bootstrap",
  "approval_state": "never_reviewed",
  "approved": false
}
```

| `approval_state` | Meaning |
|---|---|
| `never_reviewed` | no `policy_reviews` row exists — **bootstrap**, or a legacy policy that was never activated |
| `pending` | a revision is awaiting a decision |
| `approved` | there is a live, valid approval |
| `changes_requested` | the last decision was "request changes" |
| `approval_invalidated` | an approval exists in the history but is no longer eligible |

> **`never_reviewed` is the key new value.** It is what makes B-02 and
> B-06 verifiable from the outside: a bootstrap policy is `active` but
> `never_reviewed`, and the two facts are never collapsed.

### 2.8 B-07 — one approver

**The M15 model keeps exactly one Manager approver.** No quorum, no
second approver, no change to the privileged-account provisioning path.

**What stays open.** The administrative-independence risk (M14 R-01 /
E-06) is **unchanged** and remains documented:
`06-concurrency-and-security.md` §5.4 and `09-open-findings-and-decisions.md`
F-06. B-07 does not close it — it explicitly declines to.

### 2.9 B-08 — the UI provenance

**The three provenance labels, in the existing policy UI** (the list
card and the detail header):

| `status_source` | The badge | The meaning shown |
|---|---|---|
| `lifecycle` + `approval_state = 'approved'` | *"ĐÃ DUYỆT"* | reviewed by a human Manager and activated |
| `legacy_active` | *"KẾ THỪA"* | was in force before the governance workflow existed — **never reviewed** |
| `bootstrap` | *"KHỞI TẠO"* | installed by the bootstrap — **never reviewed** |

> **The rule B-08 states.** A bootstrap or migrated policy is **never**
> presented as human-approved without actual evidence. The UI reads the
> approval state from the **review history** (`approval_state`), not from
> `status`. A policy that is `active` because it was seeded shows
> *"KHỞI TẠO"* — **not** *"ĐÃ DUYỆT"*.

---

## 3. The mandatory concurrency corrections

### 3.1 Why the previous L1 → L2 → L3 design was insufficient

The previous design (`02-state-machine-and-rbac.md` §4.1,
`06-concurrency-and-security.md` §1.2) placed **no lock on the active
policy slot as a whole**. It relied on:

* `SELECT … FOR UPDATE … WHERE is_active = TRUE` to serialise the two
  activations, and
* the partial unique index `idx_policies_single_active` as the backstop.

**The Leader identified three defects in that reasoning.**

**(a) READ COMMITTED and the disappearing row.** Under PostgreSQL's
default `READ COMMITTED` isolation, a `SELECT … FOR UPDATE` statement
evaluates its snapshot when the statement starts. If it waits on a row
that another transaction has **superseded** (so the row no longer
satisfies `is_active = TRUE`), the statement — after the wait — can
**return no row**. It does **not** necessarily re-scan for the row that
*became* active in the meantime. The statement's snapshot was taken
before that row existed as active.

> **The consequence for the previous design.** A second activation
> could acquire the lock on a row set it computed *before* the first
> activation committed, find nothing, and proceed **without serialising
> against the first activation's changes to the active slot**. The
> partial unique index would then reject one of them — which is a
> **failure**, not the documented "both commit serially in order"
> behaviour.

**(b) No active row means no lock.** When the database has **no active
policy**, there is no row to lock at all. The `SELECT … FOR UPDATE
WHERE is_active = TRUE` returns the empty set immediately and takes no
lock. Two concurrent activations against a database with no active
policy would therefore **not** serialise against each other at all.

**(c) The empty-slot case is exactly the bootstrap reality.** A fresh
install starts with no active policy (B-02 preserves the bootstrap
behaviour, but the *upgrade* path and any policy that was deactivated
can also leave the slot empty). The design must handle it.

### 3.2 The correction — a dedicated activation advisory lock

**A transaction-scoped advisory lock in the Detection context.**

```python
#: The transaction-scoped advisory lock that serialises every operation
#: capable of modifying the active-policy slot.
#:
#: It is a *global* lock for the Detection context, not a per-policy
#: lock: the thing being serialised is THE active slot, which is
#: singular by definition.
#:
#: The namespace is disjoint from the Core last-active-admin lock:
#:     Core   : _LAST_ADMIN_LOCK_KEY       = 0x5E0D0001
#:     Detect : _POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002
#: They are different keys, so they can never collide, and the Core
#: lock is never reused for a Detection purpose.
_POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002
```

**The namespace-uniqueness check.** PostgreSQL's advisory locks live in
a **single 64-bit key space**, shared by all sessions in the database.
Two locks collide only if their 64-bit keys are equal.

| Lock | The key | The database | The collision check |
|---|---|---|---|
| `_LAST_ADMIN_LOCK_KEY` | `0x5E0D0001` | **Core** | — |
| `_POLICY_ACTIVATION_LOCK_KEY` | `0x5E0D0002` | **Detection** | `0x5E0D0002 != 0x5E0D0001` — **disjoint** |

**Two additional properties make the separation sound:**

1. **Different databases.** The Core lock lives in the Core database's
   lock space; the Detection lock lives in the Detection database's
   lock space. **Advisory locks are per-database** — they are not
   cluster-wide. The two cannot collide even in principle.
2. **Different keys.** Even within one database, `0x5E0D0001` and
   `0x5E0D0002` are distinct 64-bit values.

> **The verification M15 must perform.** A test asserts that the two
> constants are **not equal**, and a test asserts that the Detection
> lock key does not appear anywhere in the Core context's lock usage.
> The M15 implementation documents the namespace check in the code
> comment beside the constant.

**Why `pg_advisory_xact_lock` and not `pg_advisory_lock`.**

| | `pg_advisory_xact_lock` | `pg_advisory_lock` |
|---|---|---|
| the scope | the **transaction** | the **session** |
| the release | automatic at COMMIT/ROLLBACK | requires an explicit `pg_advisory_unlock` |
| the leak risk | **none** — a crash or a rollback releases it | a leaked lock survives the transaction and blocks every later activation until the session ends |
| the choice | **yes** | no |

**The session-level lock is the wrong tool here** because a leaked
session lock would wedge the entire activation path. The
transaction-scoped lock cannot leak.

### 3.3 The corrected lock ordering

```
L0   the global policy-activation advisory lock
     SELECT pg_advisory_xact_lock(0x5E0D0002)

L1   the target policy row
     SELECT … FOR UPDATE ON policies WHERE id = :policy_id

L2   the current revision row (where necessary)
     SELECT … FOR UPDATE ON policy_revisions WHERE id = :revision_id

L3   the current active policy row — a FRESH query, taken AFTER L0
     SELECT … FOR UPDATE ON policies WHERE is_active = TRUE
```

**The ordering rules the Leader set, and how M15 satisfies each:**

| Rule | How |
|---|---|
| **L0 before any policy row lock** | `pg_advisory_xact_lock` is the **first** statement of the activation transaction — before any `SELECT … FOR UPDATE` |
| **L3 is a fresh query after L0** | the active row is queried **after** the advisory lock is held, so the query runs against a **new** snapshot that reflects the preceding transaction's commit |
| **the same transaction and connection throughout** | one `db` session, one transaction, from the advisory lock to the COMMIT |
| **L0 is never acquired after a policy row lock** | the advisory lock is the first statement; a code path that tries to take it later is a bug and is covered by a test |
| **no policy lock is held during a cross-context HTTP audit call** | the Core audit write happens **after** the Detection transaction has **committed** — at which point **no** lock is held |

**Why L0 fixes the READ COMMITTED defect.** With L0 held:

* the second activation **cannot start** its row-locking phase until the
  first has **committed or rolled back**;
* therefore the second activation's `L3` query runs against a snapshot
  taken **after** the first transaction ended;
* so the second activation **does** see the newly active row — either
  the one the first activation created, or the original one if the first
  rolled back;
* and if there is **no** active row, the empty result is **correct**,
  because no other activation can be in flight — L0 guarantees it.

**The deadlock claim is withdrawn.** The previous design asserted that
a deadlock is "impossible". That claim is **removed**. M15 documents
instead:

* the lock ordering (a total order on the lock classes);
* the relevant database exceptions — `UniqueViolation` on
  `idx_policies_single_active`, `ForeignKeyViolation` on the review FK,
  `DeadlockDetected` from PostgreSQL's deadlock detector;
* the rollback behaviour (every one of them rolls back the transaction
  and leaves the previous active policy active);
* the controlled conflict handling (each is converted into a **409**,
  never a 500).

> **A deadlock is still unlikely**, because the lock order is a total
> order and every operation acquires its locks monotonically — but
> "unlikely" is not "impossible", and M15 will not claim otherwise.
> PostgreSQL's deadlock detector remains the backstop.

### 3.4 The isolation level — confirmed

**The implementation uses READ COMMITTED**, PostgreSQL's default. It is
**not** changed, and no `SERIALIZABLE` or `REPEATABLE READ` is
introduced.

**Why READ COMMITTED is sufficient *with* L0.** READ COMMITTED alone is
what created the defect in §3.1(a): a statement's snapshot is fixed at
statement start, so a waiting `SELECT … FOR UPDATE` can miss a row that
became active later. The **advisory lock** removes the problem at a
higher level: the second activation does not begin its statements until
the first transaction has ended, so **each statement in the second
transaction starts against a snapshot that already includes the first
transaction's commit.**

**The isolation level is asserted, not assumed.** M15's test suite
reads the effective isolation level from `pg_settings` /
`current_setting('transaction_isolation')` and **records it in the test
report** — the test evidence states the level it actually ran at.

### 3.5 The stale identity-map problem — explicit

**The problem.** SQLAlchemy's identity map caches a loaded object per
identity key for the life of the session. A `SELECT … FOR UPDATE` that
returns a row **already in the identity map** does **not** refresh the
Python object's attributes unless the ORM is told to.

> **The concrete failure.** The activation transaction loads the policy
> (`P`), then takes the advisory lock, then re-queries. If the ORM
> returns the **cached** `P` with its **old** `status` and **old**
> `is_active`, the activation would proceed on **stale** state — and
> could activate a policy whose approval was invalidated by a
> transaction that committed in between.

**The correction.** Every state read that matters **after** a lock is
acquired must be an **explicit refresh**, never the identity-map object.

| The read | The mechanism |
|---|---|
| the target policy | `db.expire(policy)` then re-query, **or** `db.refresh(policy, with_for_update=True)` |
| the revision | the same |
| the active policy | a **fresh query** after L0, with the identity map expired for the `Policy` entity |
| the review | the same |

**The ORM call M15 uses** — `sqlalchemy.orm.Query.with_for_update()` with
`populate_existing()`:

```python
policy = (
    db.query(Policy)
    .populate_existing()          # overwrite the identity-map copy
    .filter(Policy.id == policy_id)
    .with_for_update()
    .first()
)
```

**`populate_existing()` is the key.** It tells the ORM to refresh the
already-loaded instance from the row that was just fetched, instead of
keeping the stale attributes. Without it, the row lock is taken but the
Python object keeps its old values — a lock that protects nothing.

**T15** (see §4) tests exactly this: a transaction that loads a policy,
another transaction that commits a state change, then the first
transaction takes the lock and re-reads — the first must observe the
**new** state.

### 3.6 Every path that modifies the active slot must be serialised

**The requirement.** *"Serialize all supported runtime paths capable of
modifying the active-policy slot."*

| The path | How it modifies the active slot | Does it take L0? |
|---|---|---|
| `POST /policies/{id}/activate` | sets `is_active = TRUE` on one policy and `FALSE` on another | **yes** |
| `PUT /policies/{id}` | **cannot** — an edit of an active or ever-activated policy is refused (the existing immutability rule) | n/a |
| `POST /policies` | **cannot** — a new policy is always created `is_active = FALSE` | n/a |
| `POST /policies/{id}/submit` | **cannot** — it does not touch `is_active` | n/a |
| `POST /policies/{id}/approve` | **cannot** — it does not touch `is_active` | n/a |
| `POST /policies/{id}/request-changes` | **cannot** — it does not touch `is_active` | n/a |
| a **legacy / migration path** | the migration runs offline, before the service starts | n/a |
| the **bootstrap script** | runs offline, before the service starts | n/a |

**Conclusion: the activation route is the only supported runtime path
that modifies the active slot**, and it therefore takes L0. This is
verified by **T20** and by a static check that `is_active` is assigned
in exactly one place in the application code.

> **The check M15 performs.** A test reads the application source and
> asserts that `is_active = True` (and its SQLAlchemy equivalent) is
> assigned in **exactly one** function — the activation handler — plus
> the one place in the model default and the one in the creation
> handler that sets `False`. Any new path that sets it must take L0.

---

## 4. The corrected concurrency test matrix

### 4.1 The corrected and extended scenarios

| ID | Scenario | The corrected assertion |
|---|---|---|
| **T1** | edit vs submit | **Both** validate the concurrency token **under the target row lock**. If the edit commits first, the submit **rejects the stale token** (409). If the submit commits first, the edit **rejects the pending state or the stale token** (409). The token must **change reliably** — verified against **timestamp precision loss**. |
| **T2** | edit vs activation | The activation may be rejected by the **lifecycle-state check** before it ever reaches the hash comparison. **No specific hash-mismatch error is required** — an earlier authoritative rejection is equally correct. The assertion is: **exactly one** succeeds, and the outcome is a valid serial execution. |
| **T3** | approve vs request-changes | exactly **one** `policy_reviews` row; the policy is in exactly one of `approved` / `changes_requested` |
| **T4** | two Managers approve the same revision | exactly **one** `policy_reviews` row; the loser gets a **409** |
| **T5** | two valid concurrent activations of **different** approved policies | **Both may commit, in order.** The assertion is on the **actual committed sequence**: the supersession history, the governance records, the final active policy, and the order of the commits — **not** merely "one row was left active". |
| **T6** | stale **approval** | tested **independently** from T6b |
| **T6b** | stale **activation** | tested **independently** from T6 |
| **T7** | activation after the approval was invalidated | the previous active policy is **still active** |
| **T8** | activation after an active-policy replacement | after one valid activation replaces the previous policy, **another valid approved activation can supersede it** — both succeed, in order |
| **T9** | rollback after an activation failure | the transaction rolls back; the previous policy is **still active**; no `superseded` record is committed |
| **T10** | the single-active constraint | the partial unique index refuses a second active row |
| **T11** | visibility during replacement and rollback | **deterministic synchronization** with **independent database connections**, observing the committed policy visibility during **both** the replacement and the rollback. **Polling is supporting evidence, not a universal proof.** |
| **T12-A** | two submissions of the **same draft** | exactly **one** success, **one** 409, **one** revision |
| **T12-B** | multiple legitimate review rounds | the revision numbers increase **monotonically** without duplication |
| **T13** | concurrent activation starting with **no active policy** | the empty-slot case — the case the old design could not serialise |
| **T14** | a waiting activation continues correctly after the preceding transaction **rolls back** | the waiter proceeds and succeeds against the restored state |
| **T15** | **no stale ORM state** after lock acquisition | a transaction that loaded an object before a concurrent commit must observe the **new** state after the lock |
| **T16** | **Core audit failure after the Detection commit** | the governance mutation **remains committed**; the failure is **recorded structurally**; the response does not claim the Detection transaction rolled back, and does not claim the Core audit succeeded |
| **T17** | stale and cross-policy revision rejection | a stale revision of the same policy → 409; a revision belonging to **another** policy → 409 |
| **T18** | **runtime Detection cannot observe uncommitted policy changes** | a concurrent Detection read on an independent connection sees the **old** policy while an activation transaction is uncommitted, and the **new** one after it commits |
| **T19** | activation uses **exactly the reviewed content** | the activated content hash equals the approved revision's hash, byte-for-byte |
| **T20** | concurrent activation requests targeting the **same** approved policy | both serialise under L0; exactly one activates; the second gets a **409** (the policy is already active) |

### 4.2 The two corrections the Leader called out explicitly

**T1 — the token must change reliably.** The `updated_at` token is the
optimistic-concurrency mechanism. Two risks:

| The risk | The mitigation |
|---|---|
| **timestamp precision loss** | the token is carried as a **string** end-to-end. The existing code compares **instants** with `_same_instant` (`app/detection.py:1340-1342`), which normalises the tzinfo representation rather than relying on string equality |
| **the token does not change on a no-op edit** | M15 must ensure the token **changes** on every committed edit, even a no-op edit. The existing code sets `policy.updated_at = datetime.now(timezone.utc)` unconditionally (`app/detection.py:1675`). M15 keeps that, and **additionally** ensures the write actually persists (a flush) so the stored value differs |

> **The test.** T1 asserts that after a committed edit the stored
> `updated_at` **differs** from the value the other transaction read —
> **not** merely that the second request is rejected. A rejection caused
> by an unchanged token would be a false pass.

**T5 — both may commit.** The previous design's T5 asserted "one active
row remains", which the unique index guarantees even when one request
**fails**. The corrected T5 asserts the **committed sequence**:

1. both activations **succeed** (200), absent unrelated failures;
2. the **order** of the commits is recorded;
3. the first-committed policy is `superseded` in the history;
4. the second-committed policy is the final `active` one;
5. the `policy_governance_events` rows show both activations **and** the
   supersession, attributable to the same operation.

### 4.3 The test-harness correction

**The previous statement is withdrawn.** The earlier design asserted:

> *"the `TestClient` with the thread pool for the concurrency tests — the
> requests would not be genuinely concurrent at the database level"*

**That was an overreach.** The requirement is **independent, overlapping
database transactions** — not a prohibition on a particular HTTP
harness.

**The corrected position.**

| Allowed | Why |
|---|---|
| the HTTP harness **with genuinely concurrent requests** | it exercises the **production service path**, which §4.4 requires |
| the HTTP harness with **separate database connections** | the two requests must not share a connection |
| a direct-ORM harness | acceptable for the fine-grained database-level assertions, **provided** it drives the **same** production functions — not a re-implementation |

**Not acceptable.**

| Not acceptable | Why |
|---|---|
| a **separate SQL-only implementation** that duplicates the intended algorithm | it tests a different program than the one that ships |
| two **sequential** requests | proves nothing about a race |
| a **single** connection | one connection cannot hold two transactions |

> **The rule M15 follows.** The concurrency tests drive the **real**
> service path — the same handler functions the API calls — so the test
> exercises the algorithm that ships. Where a test needs to observe an
> intermediate database state, it uses an **independent connection** to
> the same database, never a re-implemented copy of the logic.

### 4.4 The deterministic-synchronization requirement

> *"Use deterministic synchronization rather than relying only on thread
> scheduling."*

**The technique.** A **barrier / rendezvous** built from the
database's own primitives, not from `time.sleep`:

```python
# A rendezvous point that both transactions reach before proceeding.
barrier = threading.Barrier(2, timeout=30)
```

plus a **database-level** rendezvous where the ordering must be
deterministic:

```python
# The waiter blocks until the holder has committed or rolled back.
# pg_advisory_lock on a dedicated test-only key gives a deterministic
# release point that does not depend on thread scheduling.
```

**The requirement.** Every concurrency test must:

1. reach a **known** rendezvous point before the contended operation;
2. perform the contended operation on an **independent connection**;
3. assert the **outcome** (which state, which rows, which order);
4. use a **timeout** so a deadlock fails the test rather than hanging it.

> **Why `time.sleep` is not acceptable as the synchroniser.** A sleep is
> a guess about the other thread's progress. It makes the test
> **flaky** — passing sometimes, failing sometimes, and never proving
> that the two transactions actually overlapped. The barrier proves the
> overlap.

### 4.5 The isolation requirements

| Requirement | How M15 satisfies it |
|---|---|
| an **explicitly owned** disposable database | M15 creates a database whose name it derives **and owns** for the duration of the module |
| **not** relying solely on a name suffix | ownership is proven by a **marker** — M15 creates a dedicated **ownership table** inside the database it creates and asserts it is present; a pre-existing database without the marker is **never** dropped |
| **never drop a pre-existing database whose ownership has not been proven** | the drop is guarded: the database is dropped **only** if the ownership marker is present |
| **document creation, isolation, cleanup and privilege checks** | the M15 test module's docstring records all four, and the test report quotes it |
| **NOT RUN kept separate from PASS** | when `CREATEDB` is missing, the module is **skipped** and the test report records **NOT RUN**, never PASS |

> **The ownership marker — the concrete mechanism.**

> ```python
> # The ownership marker.  A database that M15 did not create does not
> # have this table, so M15 never drops it.
> CREATE TABLE IF NOT EXISTS m15_test_database_ownership (
>     owner      TEXT PRIMARY KEY,
>     created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
> );
> ```

> The module:
>
> 1. connects to the **admin** database;
> 2. checks whether the target database **exists**;
> 3. if it exists, connects to it and checks for the marker table with
>    the expected owner row;
> 4. if the marker is **absent**, it **refuses to drop** it — it either
>    uses a **fresh unique name** or skips the module;
> 5. if it creates the database, it creates the marker table **first
>    thing**, before any test runs;
> 6. on teardown, it drops the database **only** if the marker is there.

---

## 5. The authoritative governance audit evidence

### 5.1 The requirement

> *"The review history alone does not record every successful governance
> mutation."*

**The gap.** `policy_reviews` records only the **review decisions**. It
does **not** record the creation, the edit, the submission, the approval
**invalidation**, the activation, or the supersession. The M15 task
requires an audit trail for **every** successful governance mutation,
in the **Detection** transaction.

### 5.2 The inspection of the existing storage mechanisms

**The Leader asked to inspect whether an existing mechanism suffices.**

| The existing mechanism | The database | Why it does **not** suffice |
|---|---|---|
| `audit_logs` | **Core** | a **different database** — it cannot be written in the Detection transaction, so it cannot be atomic with the governance change |
| `detection_logs` | Detection | the `stage` CHECK constraint limits it to `('rule_evaluation','ml_call','scoring','action_sent')`. It is the **detection pipeline** trail. Reusing it would (a) violate its CHECK constraint and (b) corrupt its meaning |
| `alert_timeline` | Detection | the SOC's alert trail. The M15 task explicitly says a client-generated timeline entry must not be authoritative evidence of a review |
| `policy_reviews` | Detection | records only the **decisions** — it is the review history, not the governance event log |

**Conclusion: no existing mechanism satisfies the requirement. A minimal
new table is necessary.**

### 5.3 The proposed `policy_governance_events` table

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
```

**Every column the Leader listed, mapped:**

| The Leader's requirement | The column |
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
**structured** difference, not just the states:

```json
{
  "changed_fields": ["rules", "config"],
  "rules_added": ["impossible_travel"],
  "rules_removed": [],
  "rules_modified": ["multiple_failures"],
  "config_before": {"weights": {"rule": 0.4, "ml": 0.6}},
  "config_after":  {"weights": {"rule": 0.3, "ml": 0.7}},
  "expected_updated_at": "2026-12-08T01:11:22.123456Z",
  "reason": "Raised the rule weight",
  "content_hash_before": "sha256:…",
  "content_hash_after":  "sha256:…",
  "correlation_id": "…"
}
```

> **"Capture enough before/after evidence to establish what actually
> changed."** The `changed_fields` list plus the per-category rule
> diff plus the two hashes is exactly that: a reader can reconstruct
> **what** changed, not merely **that** something changed.

### 5.4 The activation / supersession attribution

> *"The activation and corresponding supersession records must be
> attributable to the same authorized activation operation."*

**The mechanism.** A **`correlation_id`** — a UUID generated by the
activation handler — is carried in the `details` of **both** events:

| The event | `details.correlation_id` |
|---|---|
| `policy.superseded` (the previous active policy) | the activation's correlation id |
| `policy.activated` (the new active policy) | the **same** correlation id |

**The query that proves the attribution:**

```sql
SELECT policy_id, event_type, details->>'correlation_id'
  FROM policy_governance_events
 WHERE details->>'correlation_id' = :correlation_id
 ORDER BY created_at;
```

It returns **both** rows with the same id — the supersession and the
activation are visibly **one operation**.

**The generation point.** The correlation id is generated **inside** the
activation transaction, so it is the same value in both rows and it is
committed atomically with them.

### 5.5 The scope discipline — this is **not** an outbox

> *"This is local governance audit persistence, not an outbox, event
> bus, background worker or new event-delivery architecture."*

**What M15 builds:**

* one table;
* one ORM model;
* one helper that appends an event row **in the same transaction** as
  the mutation it describes.

**What M15 does NOT build:**

| Not built | Why |
|---|---|
| an **outbox** table with a poller | there is no delivery — the events are read directly by the governance history endpoint |
| an **event bus** / broker | no new infrastructure |
| a **background worker** | no asynchronous processing |
| a **retry** mechanism | the events are in the same transaction; if the transaction rolls back, the events roll back with it — which is **correct** |
| a **new cross-context transaction** | the Core audit write stays a separate, best-effort step (§6) |

> **The defining property.** The governance events are written by the
> **same transaction** as the mutation they describe. They are not a
> *delivery* mechanism — they are the *record*. That is the whole
> difference from an outbox, and it is what makes the audit evidence
> **atomic with the governance state**.

### 5.6 The impact of the new table

| Artefact | The change |
|---|---|
| `infra/postgres/schema-detection-v3.4.sql` | the new table + its constraints + indexes |
| `infra/postgres/migrations/v3.4/002-policy-governance.sql` | the new table + the migration's DDL step |
| `app/models.py` | the `PolicyGovernanceEvent` model |
| `app/detection.py` | the `_governance_event(...)` helper + a call in each mutation |
| `scripts/ci_bootstrap_postgres.sh` | the Detection table count **7 → 9 → 10** |
| the legacy single-database count | **23 → 26** |
| the ERD | a new entity and its relationships |
| the existing `detection_logs` | **untouched** — the new table is separate |

### 5.7 The governance history endpoint

**The Leader's task lists ten endpoints.** The governance history is
served by the existing planned endpoint **`GET /policies/{id}/reviews`**,
extended — it returns both the review decisions **and** the governance
events, in one chronological stream.

**Why not an eleventh endpoint.** The M15 task says *"Implement or
extend"* the listed endpoints, and the review history and the governance
history are the same history from the reader's point of view: *"what
happened to this policy, and who did it."* Splitting them into two
endpoints would make the reader join them by timestamp, which is exactly
the kind of client-side reconstruction the M14 one-table discipline
exists to prevent.

**The response:**

```json
{
  "policy_id": "…",
  "reviews": [ … the review decisions … ],
  "events":   [ … the governance events … ]
}
```

Both arrays are chronological. The `events` array is the **complete**
authoritative governance record for the policy.

---

## 6. The cross-context audit failure semantics

### 6.1 The corrected sequence

```
1.  BEGIN                       — the Detection transaction
2.  take the locks (L0/L1/L2/L3)
3.  re-read the authoritative state under the locks
4.  perform the governance mutation
5.  INSERT the policy_governance_events row(s)
6.  COMMIT                      — the authoritative evidence is committed
7.  attempt the Core audit write — a SEPARATE transaction, NO locks held
8.  if it fails: record a structured error; the response still reports
    the committed governance mutation
```

**Step 7 happens after the COMMIT**, so **no policy lock is held during
the cross-context call** — one of the Leader's explicit rules.

### 6.2 What happens when the Core audit write fails

| The Leader's requirement | How M15 satisfies it |
|---|---|
| the committed governance mutation **remains committed** | the Detection transaction already committed at step 6; nothing rolls it back |
| **do not return a response falsely implying that the Detection transaction rolled back** | the response reports the **committed** state. It never contains a "rolled back" or "failed" indication for the Detection work |
| **do not claim the Core audit succeeded** | the response contains **no** claim about the Core audit's success. If the response carries an audit indicator at all, it reports the **failure** |
| **record a structured error containing the relevant governance event or correlation identifier** | a structured error is logged with the `correlation_id` and the governance event id |
| **preserve sufficient authoritative Detection evidence for later investigation** | the `policy_governance_events` row is committed and carries the same `correlation_id` — the evidence is in the database, not only in the log |
| **document how audit-copy failure is made observable** | §6.4 |

### 6.3 The corrected claim about recoverability

**The previous claim is withdrawn:**

> ~~"A missing record is recoverable; a false record is not."~~

**That claim was unsupported.** It asserted a recovery property M15
does not implement — there is **no** reconciliation job, **no** retry
and **no** re-delivery mechanism, because the M15 task forbids exactly
those.

**The corrected statement:**

> **A failed Core audit write leaves a committed governance mutation
> whose cross-context audit copy is missing. M15 does not implement any
> mechanism that reconciles the gap.** The authoritative evidence is
> preserved in the Detection context (`policy_governance_events`), and
> the failure is recorded as a structured error. **The gap is real and
> it is observable** — it is not silently swallowed and it is not
> automatically repaired.

### 6.4 How the failure is made observable

| The channel | The content |
|---|---|
| the **structured error log** | the `correlation_id`, the governance event id, the policy id, the action, the exception type and message, and the actor |
| the **governance event row** | the `correlation_id` in `details` — so an investigator can find the committed event from the correlation id, and the failed audit from the same correlation id in the log |
| the **response** | it reports the committed governance outcome and makes **no** claim about the Core audit |
| the **test** | **T16** asserts all of the above |

**The T16 assertions, precisely:**

1. the Detection transaction **committed** — the governance event row
   exists and the policy's state changed;
2. the Core audit write **failed** — the test forces the failure;
3. the response **does not** indicate a rollback;
4. the response **does not** claim the Core audit succeeded;
5. a structured error was recorded containing the `correlation_id`;
6. the committed governance event carries the **same** `correlation_id`.

---

## 7. The confirmed revision and security details

Each item the Leader asked to confirm, and where it is enforced.

| The requirement | Enforced by | The reference |
|---|---|---|
| **revision ownership cannot cross policy boundaries** | `policy_revisions.policy_id` FK + the API check that the submitted revision's `policy_id` matches the path policy (**409**) | `03` §2.3, `04` §4.4, **T17** |
| **at most one final review decision per submitted revision** | `UNIQUE (revision_id)` on `policy_reviews` | `03` §2.4, **T3/T4** |
| **the content hash is computed by the server** with deterministic canonicalization | the canonical serialization (sorted keys, fixed separators, UTF-8) and `hashlib.sha256`; the hash is **not** a request field | `01` §5.2, `03` §2.3 |
| **mutable submission metadata is not confused with the canonical editable content** | the hash covers **only** `version`, `name`, `description`, `rules`, `config`. The change reason and the validation evidence are **separate columns** — the reason is the submitter's statement and the evidence is the server's verdict, neither is part of the reviewed content | `01` §5.2 |
| **activation validates the exact reviewed content, state and revision** | the status check, the revision-identity check, and the server-side hash comparison | `04` §4.6, **T19** |
| **an identical no-op edit does not invalidate the approval** | the canonical hash comparison before and after the edit | `01` §4.2, `04` §4.2 |
| **meaningful changes invalidate the eligible approval pointer without deleting history** | the pointer is **cleared**; the `policy_reviews` row is **never** deleted; a `policy.approval_invalidated` governance event records it | `01` §4.3, `05` §5.3 |
| **the creator and submitter UUID checks prevent self-approval after role changes** | the comparison is on **immutable UUIDs**, never on usernames or role names | `02` §2.7, `04` §4.4 |
| **the privileged-account administrative-independence risk remains documented** | §2.8 above; `06` §5.4; `09` F-06 | — |
| **server-owned governance fields cannot be injected through any supported body or alias** | every body declares the server-owned fields explicitly, so an attempt is **named**; `model_config = ConfigDict(extra="forbid")` rejects an unknown alias | `04` §5.2 |

### 7.1 The injection surface, enumerated

**Every body, and every server-owned field it rejects:**

| The body | The rejected fields |
|---|---|
| `PolicyCreateRequest` | `is_active`, `created_by`, `created_at`, `updated_at`, `activated_at`, `deactivated_at`, `status`, `status_source`, `current_revision_id`, `approved_revision_id`, `approved_at`, `superseded_at` |
| `PolicyUpdateRequest` | the same set |
| `PolicySubmitRequest` | `content_hash`, `validation_evidence`, `revision_number`, `submitted_by_user_id`, `submitted_at`, `comparison_baseline_policy_id`, `status`, `status_source`, `is_active` |
| `PolicyReviewRequest` | `reviewed_by_user_id`, `reviewed_at`, `decision`, `revision_content_hash`, `content_hash`, `status`, `status_source` |
| `PolicyActivateRequest` | `status`, `status_source`, `is_active`, `activated_at`, `approved_revision_id`, `content_hash`, `reviewed_by_user_id`, `actor_user_id` |

**The `extra="forbid"` backstop.** Every body carries
`model_config = ConfigDict(extra="forbid")`, so an **alias** — a field
name M15 did not anticipate — is rejected as an unknown key. The
explicit declarations produce a **better** error (a named field); the
`extra="forbid"` is the **safety net** for everything else.

> **A note on `actor_user_id`.** The Leader listed it among the
> server-owned fields. M15 does not use that field name anywhere in its
> bodies — the actor is always `ctx.user.id` and is never a body field.
> It is listed in the activation body above as **defence in depth**, so
> that a client that tries a plausible alias gets a named rejection
> rather than a generic 422.

---

## 8. The documentation changes made by this milestone

| The document | The change |
|---|---|
| **`00-leader-design-decisions.md`** *(this file)* | **created** — B-01…B-08, the concurrency corrections, the audit design, the isolation requirements |
| `00-baseline-and-scope.md` | §6 and §8 are superseded by this document; the pointer is added |
| `01-policy-business-rules.md` | B-01 (no mandatory re-review), B-05 (the 400/422 map), B-08 (the provenance labels) |
| `02-state-machine-and-rbac.md` | the corrected lock ordering (L0), the removal of the "deadlock is impossible" claim, the governance-event evidence |
| `03-database-and-migration.md` | B-03 (the mandatory CHECK constraints), **B-04 (the triggers are REMOVED)**, the new `policy_governance_events` table, the table counts 9 → 10, the ERD |
| `04-api-contract.md` | B-05 (the status-code map), B-06 (`approval_state`), the governance events in the reviews response, the audit-failure semantics |
| `05-frontend-workflow.md` | B-08 (the three provenance labels), B-06 (`approval_state`), the no-re-review consequence |
| `06-concurrency-and-security.md` | the whole §1–§4 rewritten: L0, the READ COMMITTED defect, the identity-map correction, T1…T20, the harness correction, the isolation |
| `09-open-findings-and-decisions.md` | B-01…B-08 become **closed**; the new open item **M15-F-11** (the direct-SQL immutability limitation) is recorded |

---

## 9. The M15 implementation gate — the state

| Item | Status |
|---|---|
| the M15 implementation | **NOT STARTED** |
| the application source | **byte-identical to the pre-M15 baseline** |
| the migrations | **not created, not executed** |
| the ORM models | **not changed** |
| the endpoints | **not written** |
| the frontend | **not changed** |
| the tests | **not written** — every test in these documents is a **plan** |
| `07-test-report.md` | **NOT WRITTEN** — it requires an executed test run |
| `08-implementation-handoff.md` | **NOT WRITTEN** — it requires implemented code |
| commit / push / merge / deploy | **NOT DONE** |
| M16–M20 | **NOT STARTED** |

**The gate stays closed until the Project Leader completes the M14
source-level acceptance and explicitly authorises the M15
implementation.**
