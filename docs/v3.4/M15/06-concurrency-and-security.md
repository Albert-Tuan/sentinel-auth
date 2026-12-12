# M15 — 06 — Concurrency and Security

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Date:** 2026-12-08
> **Phase:** **DESIGN** — corrected by the M15-D1 Leader review
> **Status:** the M15 implementation gate is **CLOSED**; nothing in this document is implemented
> **Supersedes:** the previous version of this document. The corrections are recorded in
> `00-leader-design-decisions.md` §3 and §4.

> **This document defines the concurrency model, the transaction boundaries
> and the security posture. Every test listed here is a PLAN. No test has
> been written and no test has been executed.**

---

## 1. The corrected concurrency model

### 1.1 What changed, and why

The previous design used three row locks — `L1` policy, `L2` revision,
`L3` active policy — and relied on the partial unique index as the
backstop. **The Leader found three defects in that design.**

**(a) READ COMMITTED and the row that vanishes.**

Under PostgreSQL's default `READ COMMITTED`, a statement's snapshot is
taken when the statement *begins*. A `SELECT … FOR UPDATE … WHERE
is_active = TRUE` that waits on a row another transaction has
**superseded** can, after the wait, **return no matching row** — because
the row no longer satisfies the predicate in that statement's snapshot.
The statement does **not** necessarily re-discover the row that became
active in the meantime.

> **The consequence.** A second activation could compute its row set
> *before* the first activation committed, wait, then find nothing —
> and proceed **without having serialised against the first
> activation's changes to the active slot**. The unique index would
> then reject one of them: a **failure**, not the documented "both
> commit serially in order".

**(b) No active row means no lock.**

When the database has **no active policy**, `SELECT … FOR UPDATE WHERE
is_active = TRUE` returns the empty set immediately and takes **no
lock at all**. Two concurrent activations against an empty slot would
not serialise against each other.

**(c) The empty slot is a real state.**

A fresh install, an upgrade where the active policy was deactivated, or
any point between two operations can leave the slot empty. The design
must handle it.

### 1.2 The correction — a transaction-scoped advisory lock

```python
#: The transaction-scoped advisory lock that serialises every operation
#: capable of modifying the active-policy slot.
#:
#: It is a GLOBAL lock for the Detection context, not a per-policy
#: lock: the thing being serialised is THE active slot, which is
#: singular by definition.  A per-policy lock would not help — two
#: activations of DIFFERENT policies contend for the SAME slot.
#:
#: NAMESPACE UNIQUENESS
#:   Core      : _LAST_ADMIN_LOCK_KEY       = 0x5E0D0001
#:   Detection : _POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002
#: The keys are distinct 64-bit values, so they cannot collide.  The
#: two locks also live in DIFFERENT databases (Core vs Detection), and
#: PostgreSQL advisory locks are scoped per-database — so they are
#: disjoint on two independent grounds.
_POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002
```

**The acquisition:**

```python
db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _POLICY_ACTIVATION_LOCK_KEY})
```

**Why `xact` and not the session variant:**

| | `pg_advisory_xact_lock` | `pg_advisory_lock` |
|---|---|---|
| the scope | the **transaction** | the **session** |
| the release | automatic at COMMIT/ROLLBACK | needs an explicit `pg_advisory_unlock` |
| the leak risk | **none** — a crash or a rollback releases it | a leaked lock survives the transaction and wedges every later activation until the session ends |
| the choice | **yes** | no |

**A session-scoped lock is the wrong tool here**, because a leaked one
would block the entire activation path indefinitely.

### 1.3 The corrected lock ordering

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

| The operation | L0 | L1 | L2 | L3 |
|---|---|---|---|---|
| create | — | — | — | — |
| edit | — | yes | — | — |
| submit | — | yes | — | — |
| approve / request changes | — | yes | yes | — |
| **activate** | **yes** | yes | yes | yes |

### 1.4 The ordering rules, and how each is satisfied

| The Leader's rule | How M15 satisfies it |
|---|---|
| **L0 before any policy row lock** | the advisory lock is the **first** statement of the activation transaction |
| **L3 is a fresh query after L0** | the active-row query runs **after** the advisory lock is held, so it sees a snapshot taken after the preceding transaction ended |
| **the same transaction and connection throughout** | one `db` session, one transaction, from the advisory lock to the COMMIT |
| **L0 is never acquired after a policy row lock** | the advisory lock is the first statement; a test asserts the ordering |
| **no policy lock is held during the cross-context audit call** | the Core audit write happens **after** the Detection COMMIT — at which point **no** lock is held |

### 1.5 Why L0 fixes the READ COMMITTED defect

With L0 held:

1. the second activation **cannot begin** its row-locking phase until
   the first has **committed or rolled back**;
2. therefore the second activation's `L3` query runs against a
   snapshot taken **after** the first transaction ended;
3. so it **does** see the newly active row — or the original one, if
   the first rolled back;
4. and if the result is empty, that is **correct**: L0 guarantees no
   other activation can be in flight, so the slot genuinely is empty.

**The general principle.** READ COMMITTED gives each *statement* a fresh
snapshot. The defect was not READ COMMITTED itself — it was that the
contended **statement** was the first thing that noticed the conflict.
L0 moves the conflict detection **before** the statements, to the
transaction boundary, where the isolation level can help.

### 1.6 The isolation level — confirmed, and asserted

**The implementation uses READ COMMITTED**, PostgreSQL's default. It is
**not** changed; no `SERIALIZABLE` or `REPEATABLE READ` is introduced.

| The level | Used? | Why |
|---|---|---|
| READ COMMITTED | **yes** | the default; with L0 the snapshot semantics are sufficient (§1.5) |
| REPEATABLE READ | no | it would make the `L3` fresh query **re-use a stale snapshot** — the opposite of what is needed |
| SERIALIZABLE | no | it would require retry-on-serialization-failure handling, which is a new mechanism |

**The level is asserted, not assumed.** The M15 test suite reads the
effective level from `current_setting('transaction_isolation')` and
**records it in the test report** — the evidence states the level it
actually ran at.

### 1.7 The stale identity-map problem — explicit

**The problem.** SQLAlchemy's identity map caches a loaded object per
identity key for the life of the session. A `SELECT … FOR UPDATE` that
returns a row **already in the identity map** does **not** refresh the
Python object's attributes unless the ORM is told to.

> **The concrete failure.** The activation transaction loads the policy
> `P`, then takes the advisory lock, then re-queries. If the ORM
> returns the **cached** `P` with its **old** `status` and **old**
> `is_active`, the activation would proceed on **stale** state — and
> could activate a policy whose approval was invalidated by a
> transaction that committed in between. **The row lock would be held
> and protecting nothing.**

**The correction.** Every state read that matters **after** a lock is
acquired must be an **explicit refresh**.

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
keeping the stale attributes.

| The read | The mechanism |
|---|---|
| the target policy | `populate_existing()` + `with_for_update()` |
| the revision | the same |
| the active policy | a **fresh query** after L0, with `populate_existing()` |
| the review | the same |

**T15** (§4.2) tests exactly this: a transaction that loads a policy,
another transaction that commits a state change, then the first takes
the lock and re-reads — the first must observe the **new** state.

### 1.8 Every path that modifies the active slot

**The requirement.** *"Serialize all supported runtime paths capable of
modifying the active-policy slot."*

| The path | How it touches the active slot | Takes L0? |
|---|---|---|
| `POST /policies/{id}/activate` | sets `is_active = TRUE` on one policy, `FALSE` on another | **yes** |
| `PUT /policies/{id}` | **cannot** — an edit of an active or ever-activated policy is refused (the existing immutability rule) | n/a |
| `POST /policies` | **cannot** — a new policy is always created with `is_active = FALSE` | n/a |
| `POST /policies/{id}/submit` | **cannot** — does not touch `is_active` | n/a |
| `POST /policies/{id}/approve` | **cannot** — does not touch `is_active` | n/a |
| `POST /policies/{id}/request-changes` | **cannot** — does not touch `is_active` | n/a |
| the **migration** | runs offline, before the service starts | n/a |
| the **bootstrap script** | runs offline, before the service starts | n/a |

**Conclusion: the activation route is the only supported runtime path
that modifies the active slot**, so it takes L0.

**The static check.** A test reads the application source and asserts
that `is_active = True` is assigned in **exactly one** function — the
activation handler — plus the explicit `False` in the creation handler
and the model default. Any new path that sets it must take L0.

### 1.9 The deadlock claim — withdrawn

**The previous design asserted that a deadlock is "impossible". That
claim is removed.** M15 documents instead:

| Aspect | The documentation |
|---|---|
| **the lock ordering** | a total order on the lock classes: `L0 < L1 < L2 < L3`. Every operation acquires its locks monotonically in that order |
| **the likely-deadlock source** | two transactions that acquire the same lock classes in the same order — which the ordering prevents. The residual risk is a transaction that acquires the locks out of order, which M15's code does not do and **T1..T20** exercise |
| **the database exceptions** | `UniqueViolation` on `idx_policies_single_active`; `ForeignKeyViolation` on the review FK; `DeadlockDetected` from PostgreSQL's detector |
| **the rollback behaviour** | each of them rolls back the transaction; the previous active policy stays active; the governance event rows roll back with the transaction |
| **the controlled conflict handling** | each is converted into a **409** with a named reason — **never** a 500 |

> **The honest statement.** A deadlock is **unlikely** — the lock order
> is a total order and every path respects it — but it is **not
> impossible**, and PostgreSQL's deadlock detector remains the backstop.
> M15 will not claim otherwise.

---

## 2. The transaction boundaries

### 2.1 The table

| Operation | Transactions | Locks | The writes | The commit |
|---|---|---|---|---|
| create | 1 | — | `INSERT policies`, `INSERT policy_governance_events` | together |
| edit | 1 | L1 | `UPDATE policies`, `INSERT policy_governance_events` | together |
| submit | 1 | L1 | `INSERT policy_revisions`, `UPDATE policies`, `INSERT policy_governance_events` | together |
| approve | 1 | L1, L2 | `INSERT policy_reviews`, `UPDATE policies`, `INSERT policy_governance_events` | together |
| request changes | 1 | L1, L2 | `INSERT policy_reviews`, `UPDATE policies`, `INSERT policy_governance_events` | together |
| **activate** | 1 | **L0**, L1, L2, L3 | `UPDATE policies` x2, `INSERT policy_governance_events` x2 | together |

**Every business effect is one transaction**, and the authoritative
governance evidence is in that **same** transaction.

### 2.2 The audit exception

The Core `audit_logs` write is a **second database** and therefore a
**second transaction**, attempted **after** the Detection COMMIT. See
§5.

### 2.3 The rollback semantics

| Failure | The rollback |
|---|---|
| a validation failure | rolled back; **nothing** was written, including the governance events |
| a stale revision | rolled back; the policy is untouched |
| a hash mismatch | rolled back; **the previous active policy is still active** |
| `UniqueViolation` on the review row | rolled back; the competing decision stands |
| `UniqueViolation` on `idx_policies_single_active` | rolled back; the previous active policy is still active |
| `DeadlockDetected` | rolled back; PostgreSQL chose one victim; the survivor commits |

> **The critical property.** Because the supersede, the activate and the
> governance events are in **one** transaction, a failure at any step
> leaves the previous active policy **active** and leaves **no** partial
> evidence.

---

## 3. The corrected concurrency scenarios

### 3.1 The eight original cases, corrected

| # | Case | The corrected assertion |
|---|---|---|
| **C1** | edit vs submit | **Both** validate the concurrency token **under the target row lock**. If the edit commits first → the submit rejects the **stale token** (409). If the submit commits first → the edit rejects the **pending state or the stale token** (409). Exactly one succeeds. |
| **C2** | edit vs activation | The activation may be rejected by the **lifecycle-state check** before it reaches the hash comparison. **No specific hash-mismatch error is required** — an earlier authoritative rejection is equally correct. Exactly one succeeds; the outcome is a valid serial execution. |
| **C3** | approve vs request changes | exactly **one** `policy_reviews` row; the policy ends in exactly one of `approved` / `changes_requested` |
| **C4** | two Managers approve the same revision | exactly **one** `policy_reviews` row; the loser gets a **409** |
| **C5** | two valid concurrent activations of **different** approved policies | **Both may commit, in order.** The assertion is on the **committed sequence** — the order, the supersession history, the governance records, the final active policy. |
| **C6** | stale revision | split into **T6** (stale approval) and **T6b** (stale activation), tested **independently** |
| **C7** | activation after approval invalidation | the activation is refused; the previous active policy is **still active** |
| **C8** | activation after an active-policy replacement | after one valid activation replaces the previous policy, **another valid approved activation can supersede it** — both succeed, in order |

### 3.2 C1 — the token must change reliably

The `updated_at` token is the optimistic-concurrency mechanism. Two
risks, and the mitigation for each:

| The risk | The mitigation |
|---|---|
| **timestamp precision loss** | the token is carried as a **string** end-to-end. The existing comparison uses `_same_instant` (`app/detection.py:1340-1342`), which normalises the tzinfo representation instead of relying on string equality |
| **the token does not change on a no-op edit** | M15 ensures the token **changes on every committed edit**, including a no-op edit: the existing code assigns `policy.updated_at = datetime.now(timezone.utc)` unconditionally (`app/detection.py:1675`), and M15 additionally ensures the write is **flushed** so the stored value genuinely differs |

> **The test must not pass vacuously.** A rejection caused by an
> **unchanged** token would look like a correct rejection. **T1**
> therefore asserts that after a committed edit the stored `updated_at`
> **differs** from the value the other transaction read — and only then
> asserts the 409.

### 3.3 C5 — both may commit

The previous T5 asserted "one active row remains", which the unique
index guarantees even when one request **fails**. That is not a
sufficient assertion.

**The corrected T5 asserts the committed sequence:**

1. **both** activations return **200** (absent unrelated failures);
2. the **order** of the two commits is recorded;
3. the first-committed policy is `superseded` in the history;
4. the second-committed policy is the final `active` one;
5. the `policy_governance_events` rows show **both** activations **and**
   the supersession, and the activation plus its supersession carry the
   **same** `correlation_id` (§4.3);
6. exactly one policy is `is_active = TRUE` at the end.

---

## 4. The corrected test matrix — T1 through T20

### 4.1 The full matrix

| ID | Scenario | The assertion |
|---|---|---|
| **T1** | edit vs submit | both validate the token under the row lock; exactly one succeeds; the stored `updated_at` **differs** after the winner commits |
| **T2** | edit vs activation | exactly one succeeds; **any** authoritative rejection is acceptable (the state check or the hash comparison) |
| **T3** | approve vs request-changes | exactly one `policy_reviews` row; one final state |
| **T4** | two Managers approve the same revision | exactly one `policy_reviews` row; the loser gets a 409 |
| **T5** | two valid concurrent activations of **different** policies | **both commit, in order**; the supersession history, the governance records and the final active policy are asserted |
| **T6** | **stale approval** | a review naming a non-current revision → 409; tested **independently** of T6b |
| **T6b** | **stale activation** | an activation naming a non-approved revision → 409; tested **independently** of T6 |
| **T7** | activation after the approval was invalidated | refused; the previous active policy is **still active** |
| **T8** | activation after an active-policy replacement | the second valid activation **succeeds** and supersedes the first; both are committed, in order |
| **T9** | rollback after an activation failure | the transaction rolls back; the previous policy is **still active**; **no** `superseded` governance event is committed |
| **T10** | the single-active constraint | the partial unique index refuses a second active row |
| **T11** | visibility during replacement **and** rollback | **deterministic synchronization** with **independent connections**, observing the committed policy visibility during both paths. **Polling is supporting evidence, not a universal proof.** |
| **T12-A** | two submissions of the **same draft** | exactly **one** success, **one** 409, **one** revision |
| **T12-B** | multiple legitimate review rounds | the revision numbers increase **monotonically** without duplication |
| **T13** | concurrent activation starting with **no active policy** | the empty-slot case — the case the old design could not serialise. Exactly one active policy at the end; both may commit, in order |
| **T14** | a waiting activation continues after the preceding transaction **rolls back** | the waiter proceeds and succeeds against the restored state; the active slot is correct |
| **T15** | **no stale ORM state** after lock acquisition | a transaction that loaded an object before a concurrent commit observes the **new** state after taking the lock |
| **T16** | **Core audit failure after the Detection commit** | the governance mutation **remains committed**; the failure is recorded structurally with the correlation id; the response claims **neither** a rollback **nor** a successful Core audit |
| **T17** | stale **and** cross-policy revision rejection | a stale revision of the same policy → 409; a revision belonging to **another** policy → 409 |
| **T18** | runtime Detection cannot observe uncommitted policy changes | a concurrent Detection read on an independent connection sees the **old** policy while the activation is uncommitted, and the **new** one after it commits |
| **T19** | activation uses **exactly the reviewed content** | the activated content hash equals the approved revision's hash, byte-for-byte |
| **T20** | concurrent activation requests targeting the **same** approved policy | both serialise under L0; exactly one activates; the second gets a **409** (already active) |

### 4.2 T15 — the identity-map test in detail

**The scenario:**

```
connection A:  SELECT policy P            → P is in A's identity map
connection B:  UPDATE policies SET status='draft' ... COMMIT
connection A:  SELECT … FOR UPDATE … (populate_existing)
               → A must observe status = 'draft'
```

**Without `populate_existing()`**, connection A would see the **cached**
`status = 'approved'` and proceed on stale state.

**The assertion.** The re-read object reports the **new** status, and
the activation that follows is **refused**.

### 4.3 T5 / T8 — the governance attribution

**Both activations and the supersession must be attributable to the
same operation.** The activation handler generates a `correlation_id`
**inside** the transaction and carries it in the `details` of both the
`policy.activated` and the `policy.superseded` events.

**The assertion:** the two events share one `correlation_id`, and the
query in `00-leader-design-decisions.md` §5.4 returns both rows.

### 4.4 The test-harness correction

**The previous statement is withdrawn:**

> ~~"the `TestClient` with the thread pool for the concurrency tests —
> the requests would not be genuinely concurrent at the database level"~~

**That was an overreach.** The requirement is **independent, overlapping
database transactions** — not a prohibition on a particular HTTP
harness.

| Allowed | Why |
|---|---|
| the HTTP harness **with genuinely concurrent requests** | it exercises the **production service path**, which the Leader requires |
| the HTTP harness with **separate database connections** | the two requests must not share a connection |
| a direct-ORM harness | acceptable for the fine-grained database assertions, **provided** it drives the **same** production functions |

| Not acceptable | Why |
|---|---|
| a **separate SQL-only implementation** that duplicates the intended algorithm | it tests a different program than the one that ships |
| two **sequential** requests | proves nothing about a race |
| a **single** connection | one connection cannot hold two transactions |

> **The rule M15 follows.** The concurrency tests drive the **real**
> service path — the same handler functions the API calls. Where a test
> observes an intermediate database state, it uses an **independent
> connection** to the same database, never a re-implemented copy of the
> logic.

### 4.5 The deterministic-synchronization requirement

> *"Use deterministic synchronization rather than relying only on thread
> scheduling."*

**The technique.** A **barrier / rendezvous**, not a sleep:

```python
barrier = threading.Barrier(2, timeout=30)
```

plus, where the ordering must be deterministic at the database level, a
**test-only advisory lock** as the release point:

```python
# A dedicated test-only key — distinct from both application keys —
# gives a deterministic release point that does not depend on thread
# scheduling.
```

**Every concurrency test must:**

1. reach a **known** rendezvous before the contended operation;
2. perform the contended operation on an **independent connection**;
3. assert the **outcome** — which state, which rows, which order;
4. use a **timeout**, so a deadlock fails the test rather than hanging
   it.

> **Why `time.sleep` is not an acceptable synchroniser.** A sleep is a
> guess about the other thread's progress. It makes the test
> **flaky** — passing sometimes, failing sometimes — and it never proves
> the two transactions actually overlapped. A barrier **proves** the
> overlap.

### 4.6 The isolation requirements

| The requirement | How M15 satisfies it |
|---|---|
| an **explicitly owned** disposable database | M15 derives the name **and** proves ownership via a marker table |
| **not** relying solely on a name suffix | ownership is proven by the **marker**, not by the name |
| **never drop a pre-existing database whose ownership has not been proven** | the drop is guarded by the marker's presence |
| **document creation, isolation, cleanup and privilege checks** | the test module's docstring records all four; the test report quotes it |
| **NOT RUN kept separate from PASS** | a missing `CREATEDB` privilege → the module **skips** and the report records **NOT RUN**, never PASS |

**The ownership marker — the concrete mechanism.**

```sql
-- The ownership marker.  A database M15 did not create does not have
-- this table, so M15 never drops it.
CREATE TABLE IF NOT EXISTS m15_test_database_ownership (
    owner      TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

**The lifecycle:**

1. connect to the **admin** database;
2. check whether the target database **exists**;
3. if it exists, connect to it and look for the marker with the expected
   owner row;
4. if the marker is **absent**, M15 **refuses to drop it** — it uses a
   **fresh unique name** instead, or skips the module;
5. if it creates the database, it creates the marker table **first
   thing**, before any test runs;
6. on teardown, it drops the database **only** if the marker is there.

> **The improvement over the M14-R1 pattern.** The M14-R1 module derived
> ownership from the **name suffix alone**
> (`_owned_database_name()` → `DROP DATABASE IF EXISTS`). The Leader's
> instruction is that the suffix alone is not sufficient proof of
> ownership. The marker makes it **provable**.

---

## 5. The audit atomicity and the failure semantics

### 5.1 The corrected sequence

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

**Step 7 is after the COMMIT**, so **no policy lock is held during the
cross-context call** — one of the Leader's explicit rules.

### 5.2 What happens when the Core audit write fails

| The requirement | How M15 satisfies it |
|---|---|
| the committed governance mutation **remains committed** | the Detection transaction already committed at step 6 |
| **do not imply a Detection rollback** | the response reports the **committed** state; it never contains a rollback or failure indication for the Detection work |
| **do not claim the Core audit succeeded** | the response makes **no** claim about the Core audit; if it carries an audit indicator at all, it reports the **failure** |
| **record a structured error** with the governance event / correlation id | a structured error is logged with the `correlation_id`, the governance event id, the policy id, the action, the exception type and message, and the actor |
| **preserve the authoritative Detection evidence** | the `policy_governance_events` row is committed and carries the **same** `correlation_id` |
| **document how the failure is made observable** | §5.4 |

### 5.3 The corrected claim about recoverability

**The previous claim is withdrawn:**

> ~~"A missing record is recoverable; a false record is not."~~

**It was unsupported.** It asserted a recovery property M15 does not
implement — there is **no** reconciliation job, **no** retry and **no**
re-delivery, because the M15 task forbids exactly those.

**The corrected statement:**

> **A failed Core audit write leaves a committed governance mutation
> whose cross-context audit copy is missing. M15 implements no mechanism
> that reconciles the gap.** The authoritative evidence is preserved in
> the Detection context (`policy_governance_events`), and the failure
> is recorded as a structured error. **The gap is real and it is
> observable** — it is not silently swallowed and it is not automatically
> repaired.

### 5.4 How the failure is made observable

| The channel | The content |
|---|---|
| the **structured error log** | the `correlation_id`, the governance event id, the policy id, the action, the exception type and message, the actor |
| the **governance event row** | the `correlation_id` in `details` — an investigator finds the committed event from the correlation id, and the failed audit from the same id in the log |
| the **response** | the committed governance outcome; **no** claim about the Core audit |
| **T16** | asserts all of the above |

**The T16 assertions, precisely:**

1. the Detection transaction **committed** — the governance event row
   exists and the policy's state changed;
2. the Core audit write **failed** — the test forces the failure;
3. the response does **not** indicate a rollback;
4. the response does **not** claim the Core audit succeeded;
5. a structured error was recorded containing the `correlation_id`;
6. the committed governance event carries the **same** `correlation_id`.

---

## 6. The security posture

### 6.1 The authorization

**Every M15 route derives the actor from the authenticated server
context.** The `AuthContext` (`app/authz.py:77-83`) is built from the
opaque bearer token by `get_current_auth_context`
(`app/authz.py:89`); a request body can never influence who the actor
is.

| The server-owned value | The source |
|---|---|
| the actor's user id | `ctx.user.id` |
| the actor's roles | `ctx.roles` |
| the reviewer identity | `ctx.user.id` |
| the review timestamp | `datetime.now(timezone.utc)` |
| the decision | the route |
| the content hash | the server's canonical serialization |
| the revision number | the server's counter |
| the validation evidence | the canonical validator's output |
| the status | the route |
| the active flag | the activation route |
| the `status_source` | the bootstrap script or the migration **only** |
| the audit identity | the server |

**The rejection is explicit.** Each body declares the server-owned
fields, so the client gets an error that **names** the offending field
— the existing technique from `app/detection.py:1321-1340`. The
`extra="forbid"` on every body rejects any **alias** M15 did not
anticipate. The full enumeration is in
`00-leader-design-decisions.md` §7.1.

### 6.2 The Separation of Duties

| The property | Enforced by |
|---|---|
| the Admin **cannot** approve | `require_roles("SECURITY_MANAGER")` — the Admin is **not** in the set |
| the Manager **cannot** create, edit or activate | `require_roles("SECURITY_ADMIN")` |
| the SOC **cannot** mutate anything | the SOC is in the read set only |
| the `USER` **cannot** reach any of it | the guard; **403** |
| **the author cannot approve their own work** | the UUID comparison in the review route; **403** |
| the M14 restrictions on unrelated endpoints | **unchanged** — M15 adds routes, it does not loosen guards |

**The M14 guard set is verified as unchanged** by the M15 test run:
the alert mutations remain `SOC_ANALYST`-only
(`app/alerts.py:539`, `586`, `665`, `724`, `871`), the IAM mutations
remain `SECURITY_ADMIN`-only, and the audit-log read remains
`SECURITY_ADMIN | SECURITY_MANAGER`.

### 6.3 The self-approval restriction

```python
if ctx.user.id == policy.created_by or ctx.user.id == revision.submitted_by_user_id:
    raise HTTPException(status_code=403, detail=...)
```

| The property | The statement |
|---|---|
| **immutable identifiers** | UUIDs, never usernames, never role names |
| **survives a role change** | the check compares the *submitter*, not the *role* |
| **survives a rename** | a rename does not change the UUID |
| **covers both roles** | the original author **and** whoever submitted the revision |

**The limitation** — a deleted-and-recreated account has a **new** UUID
and escapes the check (`09-open-findings-and-decisions.md` F-07).

### 6.4 The residual administrative-independence risk

**M14 R-01 / E-06, restated. B-07 explicitly declines to close it.**

M15's self-approval rule prevents **one account** from approving its own
work. It does **not** prevent **one administrator** from approving
their own work **by proxy**:

```
Admin A creates a policy P
Admin A provisions a second account B with SECURITY_MANAGER
Admin B approves P          <- the UUID check passes: B is not A
Admin A activates P
```

**What M15 does about it:**

| The measure | Present? |
|---|---|
| a **per-account** restriction on self-approval | **yes** — M15 |
| a restriction on **how many** privileged accounts may exist | no — the M14 partial unique index constrains one account at a time, not one administrator at a time |
| a restriction on **who may grant** a privileged role | no — M14 leaves the grant path to the Admin |
| a **second approver** / quorum | no — **B-07 explicitly declines** |
| a technical separation in the role-grant path | no — out of scope |

**The honest statement.** M15 closes the **per-account** half of the
governance gap. The **per-administrator** half remains **open**.

**The options for a future milestone** — recorded, not decided:

| The option | The cost |
|---|---|
| a second-approver requirement for a privileged-role grant | a new workflow; a second Manager must approve a role grant |
| a quorum for a policy activation | a bigger change to the M15 state machine — the current design has one approver by design, per B-07 |
| a technical separation in the role-grant path | touches the M14 role-grant path, which M15 must not |
| a periodic review of the privileged-account list | an operational control, not a technical one |

### 6.5 The rejection of the unsupported

> *"Do not silently accept an unsupported request."*

| The rejection | The status |
|---|---|
| an unsupported lifecycle transition | **409**, with the current state named |
| a stale revision | **409** |
| a content-hash mismatch | **409** |
| a client-supplied server-owned field | **422**, the field **named** |
| a whitespace-only reason | **422** |
| an invalid policy on the **existing** create/edit bodies | **400** *(legacy, preserved — B-05)* |
| an invalid policy on the **new** M15 bodies | **422** |
| a role that is not permitted | **403** |
| a self-approval | **403** |
| an unknown resource | **404** |
| an unauthenticated caller | **401** |

---

## 7. The security properties M15 preserves

| The property | How | Verified by |
|---|---|---|
| opaque-token authentication | `require_roles` → `get_current_auth_context` | the existing auth tests |
| the M14 RBAC on unrelated endpoints | **no guard is loosened** | the M14 test suite |
| the M14 advisory lock | preserved, not extended | the M14-R1 tests |
| the namespace disjointness | `0x5E0D0001` ≠ `0x5E0D0002`, and different databases | a new M15 assertion |
| the M14 migration corrections | preserved | the M14-R1 migration tests |
| bounded-context isolation | **no cross-database FK**; the user references stay logical | the topology tests |
| the existing six-feature ML contract | `app/ml.py` byte-identical | the hash comparison + the ML tests |
| the scoring semantics | `evaluate_rules`, `resolve_config`, `build_features` unchanged | the hash comparison + the detection tests |
| the no-active-policy fallback | `app/detection.py:643-663` unchanged | the hash comparison |
| the historical policy ids | M15 never deletes a policy | the migration tests |
| the single-active-policy index | preserved | the catalogue tests + **T10** |

---

## 8. The open items this document carries forward

| # | The item | The status |
|---|---|---|
| 1 | The **second-approver control** (M14 E-06 / R-01) | **OPEN** — §6.4; B-07 explicitly declines to close it |
| 2 | The **per-administrator** restriction | **OPEN** — would touch the M14 role-grant path |
| 3 | The **deleted-and-recreated account** escaping the self-approval check | **OPEN** — would need a person-level identity |
| 4 | The **cross-context audit gap** | **OPEN** — §5.3; closing it needs an outbox, which is forbidden |
| 5 | The **direct-SQL immutability limitation** (B-04) | **OPEN** — new item; see `00-leader-design-decisions.md` §2.5 |
| 6 | Whether the **audit-copy failure** should be surfaced to the caller | **OPEN** — a design choice; M15's proposal is to log it structurally and to make **no** claim in the response |
