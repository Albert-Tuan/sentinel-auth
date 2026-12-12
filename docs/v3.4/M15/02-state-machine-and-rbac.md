# M15 — 02 — State Machine and RBAC

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Date:** 2026-12-08
> **Phase:** **DESIGN** — written before any source modification
> **Status:** proposed for the Project Leader's approval; the gate (`00-baseline-and-scope.md` §1) is still closed
>
> **This document defines the state machine formally and the authorization
> matrix that enforces it. It does not implement anything.**

---

## 1. The state machine

### 1.1 The formal definition

**Alphabet.**

```
Σ = { draft, pending_review, changes_requested, approved, active, superseded }
```

**Initial state.** Every policy is created in `draft`.

**Terminal state.** `superseded` is terminal — no outgoing transition
exists from it.

**Transition function.**

| Symbol | From | To | Action | Actor |
|---|---|---|---|---|
| `τ₁` | `∅` | `draft` | create | `SECURITY_ADMIN` |
| `τ₂` | `draft` | `draft` | edit (content changed) | `SECURITY_ADMIN` |
| `τ₃` | `draft` | `draft` | edit (content identical) | `SECURITY_ADMIN` |
| `τ₄` | `draft` | `pending_review` | submit | `SECURITY_ADMIN` |
| `τ₅` | `pending_review` | `approved` | approve | `SECURITY_MANAGER` |
| `τ₆` | `pending_review` | `changes_requested` | request changes | `SECURITY_MANAGER` |
| `τ₇` | `changes_requested` | `draft` | edit | `SECURITY_ADMIN` |
| `τ₈` | `approved` | `draft` | edit (content changed) | `SECURITY_ADMIN` |
| `τ₉` | `approved` | `active` | activate | `SECURITY_ADMIN` |
| `τ₁₀` | `active` | `superseded` | superseded by an activation | **system** |

**The transition relation** is exactly:

```
δ = { (∅,draft), (draft,draft), (draft,pending_review),
      (pending_review,approved), (pending_review,changes_requested),
      (changes_requested,draft), (approved,draft), (approved,active),
      (active,superseded) }
```

**Any pair not in δ is rejected with 409.**

### 1.2 The diagram

```
                        ┌──────────────────────────┐
                        │  (create)                │
                        └────────────┬─────────────┘
                                     ▼
   ┌─────────┐  edit (content changed)   ┌────────────────┐
   │ active  │◄──────────────────────────┤     draft      │◄────┐
   │         │                           └───────┬────────┘     │
   └────┬────┘                                   │              │
        │ τ₁₀ (system, on a replacement        │ τ₄ submit    │ τ₇ edit
        │ activation)                          ▼              │
        ▼                        ┌───────────────────────┐      │
┌─────────────┐                 │    pending_review     │      │
│ superseded  │◄──── τ₁₀        └───────┬───────────────┘      │
│ (terminal)  │                         │                      │
└─────────────┘          ┌──────────────┴──────────────┐       │
                         │ τ₅ approve                   │ τ₆    │
                         ▼                              │ request│
                ┌────────────────┐                      │ changes│
                │    approved    │───── τ₈ edit ─────────┼──►┐   │
                │  (+approved_   │                      │  │   │
                │  revision_id)  │                      │  ▼   │
                └───────┬────────┘                      │ ┌────┴──────────┐
                        │ τ₉ activate                   │ │changes_requested│
                        ▼                              │ └───────────────┘
                ┌────────────────┐                      │
                │     active     │◄─────────────────────┘
                │ (one at a time)│        (never — τ₉ needs approved)
                └────────────────┘
```

### 1.3 The properties the machine must have

| Property | Statement | Enforced by |
|---|---|---|
| **P1 — single active** | at most one policy is in `active` at any time | the existing partial unique index `idx_policies_single_active` + the row lock + the ordering in §4.4 |
| **P2 — status/is_active consistency** | `status = 'active'` ⟺ `is_active = TRUE` | the application + a database CHECK constraint |
| **P3 — no edit under review** | a policy in `pending_review` or `approved` cannot be edited | the state check in the edit route + the editability predicate §2.4 |
| **P4 — no edit of what was in force** | a policy that is active or was ever active cannot be edited | the existing check (`is_active` or `activated_at IS NOT NULL`) |
| **P5 — approval covers a content** | an approval is valid only while the policy's canonical content hash equals the approved revision's hash | the hash comparison at activation |
| **P6 — one decision per revision** | a submitted revision receives at most one final decision | `UNIQUE (revision_id)` |
| **P7 — independence** | the reviewer is not the author and not the submitter | the UUID comparison in the review route |
| **P8 — history is append-only** | no review record is ever deleted or altered | no API path writes to `policy_reviews`; the immutable-content trigger on `policy_revisions` |
| **P9 — no gap in service** | an ordinary replacement never leaves the service with no active policy | the supersede and the activate are in one transaction |
| **P10 — no bypass** | there is no route that sets the status directly | one route per transition; no generic state endpoint |

### 1.4 Why `approved → draft` exists

`τ₈` is the only transition **out of** `approved` that the Admin can
perform. It exists because an approval covers a **content**, not a
policy. The moment the content changes, the approval no longer applies
(P5), and the honest state of the policy is "a draft that needs a new
review".

**The alternative** — keeping the policy in `approved` and silently
ignoring the stale approval — would make the `approved` state mean two
different things, and the activation route would have to re-derive the
invalidation at activation time instead. Moving to `draft` makes the
state **honest at all times**, and the activation route's hash check
(P5) remains as the second line of defence.

---

## 2. The authorization matrix

### 2.1 The operation set

| # | Operation | Route | Method |
|---|---|---|---|
| O1 | list policies | `/api/v1/policies` | GET |
| O2 | read a policy | `/api/v1/policies/{id}` | GET |
| O3 | create a policy | `/api/v1/policies` | POST |
| O4 | edit a policy | `/api/v1/policies/{id}` | PUT |
| O5 | submit for review | `/api/v1/policies/{id}/submit` | POST |
| O6 | approve | `/api/v1/policies/{id}/approve` | POST |
| O7 | request changes | `/api/v1/policies/{id}/request-changes` | POST |
| O8 | activate | `/api/v1/policies/{id}/activate` | POST |
| O9 | read the revisions | `/api/v1/policies/{id}/revisions` | GET |
| O10 | read the review history | `/api/v1/policies/{id}/reviews` | GET |

### 2.2 The matrix

**✔ = permitted, ✘ = 403.**

| # | Operation | `SECURITY_ADMIN` | `SECURITY_MANAGER` | `SOC_ANALYST` | `USER` |
|---|---|---|---|---|---|
| O1 | list | ✔ | ✔ | ✔ | **✘** |
| O2 | read | ✔ | ✔ | ✔ | **✘** |
| O3 | create | ✔ | **✘** | **✘** | **✘** |
| O4 | edit | ✔ | **✘** | **✘** | **✘** |
| O5 | submit | ✔ | **✘** | **✘** | **✘** |
| O6 | approve | **✘** | ✔ | **✘** | **✘** |
| O7 | request changes | **✘** | ✔ | **✘** | **✘** |
| O8 | activate | ✔ | **✘** | **✘** | **✘** |
| O9 | revisions | ✔ | ✔ | ✔ | **✘** |
| O10 | reviews | ✔ | ✔ | ✔ | **✘** |

### 2.3 Reading the matrix

| Rule | Source |
|---|---|
| **R-A** — every policy endpoint requires at least one of `SECURITY_ADMIN`, `SECURITY_MANAGER`, `SOC_ANALYST` | the existing guard on O1/O2 (`app/detection.py:1348`, `1377`) — **preserved** |
| **R-B** — `SECURITY_MANAGER` may read the policy list, the detail, the revisions and the reviews | the M15 task §5 — the Manager reads the *governance* material |
| **R-C** — `SOC_ANALYST` may read the same | the M14 D09 decision — the analyst must know which rules produced the alert in front of them |
| **R-D** — `USER` may not access any privileged policy API | the M15 task §5 — **403** |
| **R-E** — `SECURITY_ADMIN` may create, edit, submit and activate, and **may not** approve or request changes | the M15 task §5 — *"Cannot approve or request changes as a reviewer"* |
| **R-F** — `SECURITY_MANAGER` may approve and request changes, and **may not** create, edit or activate | the M15 task §5 |
| **R-G** — `SOC_ANALYST` may not perform any policy mutation | the M15 task §5 |

> **R-E is the Separation-of-Duties core of M15.** The Admin who writes
> the policy cannot approve it. This is not merely "the Admin has fewer
> powers" — it is the specific property that makes the governance
> meaningful: **the author and the approver are different roles.**

### 2.4 The editability predicate

The edit route's state check, spelled out:

```python
EDITABLE_FROM = frozenset({"draft", "changes_requested"})
```

| `status` | Editable? | The resulting state |
|---|---|---|
| `draft` | ✔ | `draft` (τ₂/τ₃) |
| `changes_requested` | ✔ | `draft` (τ₇) |
| `pending_review` | ✘ | — |
| `approved` | ✘ | — |
| `active` | ✘ | — |
| `superseded` | ✘ | — |

**Plus the immutability predicate** (P4), which is checked **before** the
state check, exactly as the existing code does
(`app/detection.py:1613-1643` — *"Immutability is checked FIRST … It is
a property of the policy itself"*):

```python
if policy.is_active or policy.activated_at is not None:
    → 409 "Policy is immutable"
```

**Why the order is preserved.** The existing code explains it: reporting
*"immutable"* is actionable ("create a new version"), while reporting
*"modified by someone else"* would send the client looking for a
concurrent writer that may not exist. M15 keeps that reasoning and that
ordering.

### 2.5 The Manager may review without any other privilege

> *"Manager review without IAM or SOC mutation permissions."*

The Manager's authority in M15 is **exactly** the two review routes and
the four read routes. It is **not** accompanied by:

* any IAM permission (no user creation, no role grant, no session
  revocation) — M14 already keeps `/admin/users` `SECURITY_ADMIN`-only;
* any SOC mutation permission (no alert acknowledgement, no closure, no
  assignment) — M14 already keeps the alert mutations `SOC_ANALYST`-only
  (`ALERT_MUTATION_ROLES` in `frontend/src/app/router/policy.ts:299`);
* any policy mutation beyond the review.

**The test consequence.** The M15 tests must prove that a Manager who
has just approved a policy still receives **403** on the alert mutation
routes and on the IAM mutation routes, and still receives **403** on the
policy create/edit/activate routes. A Manager's approval must **not**
"unlock" anything.

### 2.6 The actor identity comes from the server

> *"Derive actor identities from authenticated server context."*

Every mutation route takes `ctx: AuthContext = Depends(...)` and uses:

| Value | Source | Never from the body |
|---|---|---|
| the actor's user id | `ctx.user.id` | ✔ |
| the actor's roles | `ctx.roles` | ✔ |
| the actor's role (for the audit) | the role that authorised the operation | ✔ |
| the timestamp | `datetime.now(timezone.utc)` | ✔ |

`AuthContext` (`app/authz.py:77-83`) carries `request`, `session`,
`user` and `roles`, resolved from the **opaque bearer token** by
`get_current_auth_context` (`app/authz.py:89`). The body of a review
request has **no** field for the reviewer — the schema simply does not
declare one, and `extra="forbid"` rejects it.

### 2.7 The self-approval restriction

```python
if ctx.user.id == policy.created_by or ctx.user.id == revision.submitted_by_user_id:
    → 403 "a policy cannot be reviewed by the account that authored or submitted it"
```

**Properties:**

| Property | Statement |
|---|---|
| **Immutable identifiers** | the comparison is on UUIDs — not usernames, not role names |
| **Survives a role change** | the check compares the *submitter*, not the *role*; an account that submitted the revision and later became a `SECURITY_MANAGER` is still refused |
| **Survives a rename** | a rename changes the username, not the UUID |
| **Both authorship roles covered** | `created_by` (the original author) **and** `submitted_by_user_id` (whoever put this revision up for review) |

> **Limitation, stated in `01-policy-business-rules.md` §10 item 2:** a
> deleted-and-recreated account has a new UUID and therefore escapes the
> check. M15 does not close it.

---

## 3. The frontend matrix

### 3.1 The role/state action matrix

The frontend mirrors the backend. The rule is the same one M14 used: the
frontend **never widens** the backend's contract — it only **narrows** it,
and it reflects the **authoritative** backend state.

| State | Admin sees | Manager sees | SOC sees |
|---|---|---|---|
| `draft` | **Create** (list), **Edit**, **Submit for review** | read-only | read-only |
| `pending_review` | read-only (+ the review status) | **Approve**, **Request changes** | read-only |
| `changes_requested` | **Edit** (→ `draft`) | read-only | read-only |
| `approved` | **Activate** | read-only | read-only |
| `active` | read-only | read-only | read-only |
| `superseded` | read-only | read-only | read-only |

### 3.2 The controls the Manager must not see

| Control | Must be hidden from |
|---|---|
| "Create policy" | Manager, SOC, USER |
| "Edit policy" | Manager, SOC, USER |
| "Submit for review" | Manager, SOC, USER |
| **"Activate"** | **Manager**, SOC, USER |
| **"Approve"** | **Admin**, SOC, USER |
| **"Request changes"** | **Admin**, SOC, USER |
| the change-reason input | Manager, SOC, USER |
| the review-comment input | Admin, SOC, USER |

> **"Activation control restricted to eligible approved policies"** — the
> Activate control appears only when the policy's **authoritative**
> status is `approved`. The frontend reads that status from the server
> response; it does **not** compute it from local state.

### 3.3 The frontend helpers

The existing `frontend/src/app/router/policy.ts` keeps its one-table
discipline. M15 **extends** it:

| Helper | Roles | Used by |
|---|---|---|
| `canWritePolicies(roles)` *(existing, unchanged meaning)* | `SECURITY_ADMIN` | the list's Create button, the editor |
| `canReviewPolicies(roles)` *(new)* | `SECURITY_MANAGER` | the Manager's pending-review view, the Approve / Request-changes buttons |
| `canActivatePolicies(roles)` *(new)* | `SECURITY_ADMIN` | the Activate button |

**The new helpers live in the same module** (`policy.ts`), next to the
existing ones — not inside a component — so the M14 invariant
(*"one table is the only place a second copy could appear"*) holds.

### 3.4 The Manager's pending-review filter

The Manager needs a **filter**, not a different screen:

> *"Manager pending-review filtering."*

**Proposal.** The policy list gains a status filter, and the Manager's
landing view defaults to `pending_review`. The filter is **client-side
over the authoritative list** — the server returns every policy the
caller may read (O1), and the list filters it.

**Why client-side.** The list is small (policies, not logins), the server
already returns everything the caller may read, and a server-side filter
would add a query parameter to a route the M15 task says to *reuse*
rather than replace. The filter does **not** change who can read what —
the server's guard is unchanged.

### 3.5 No optimistic approval or activation

> *"Do not optimistically display approval or activation as complete
> before server confirmation."*

**Rule.** The Approve / Request-changes / Activate buttons enter a
**busy** state on click, and the UI shows the result **only** after the
server's response. The existing `PolicyEditor` already has this pattern
(`busy={activateMutation.isPending}` on the confirm dialog,
`PolicyDetailPage.tsx:248`), and M15 reuses it.

**On success, the policy state is re-fetched** — the list and the detail
are refreshed from the server, not patched locally, so the displayed
status is always the authoritative one.

### 3.6 The stale-revision handling

| Situation | What the user sees |
|---|---|
| **409** — stale revision | a message that says the policy changed and the view must be refreshed; the view **re-fetches** and re-enables the action |
| **409** — content hash mismatch | a message that says the approved content no longer matches the policy |
| **409** — invalid transition | a message naming the current state |
| **403** — self-approval | a message saying the account may not review its own work |
| **422** — invalid input | the field-level validation message |

**The stale case is the important one.** The Manager read the policy,
then the Admin edited it, then the Manager clicked Approve. The server
answers **409**; the frontend must **not** show the approval as done, and
must not simply retry — it must refresh, because the correct next action
depends on the **new** state (the policy may have gone back to `draft`,
in which case the Manager simply waits for a new submission).

---

## 4. The concurrency model

### 4.1 The lock ordering

**A single, total order.** Every lock-taking operation acquires its
locks in this sequence, and never out of it:

```
L0  the global policy-activation advisory lock
    SELECT pg_advisory_xact_lock(0x5E0D0002)

L1  the target policy row          SELECT … FOR UPDATE ON policies WHERE id = :policy_id
L2  the current revision row       SELECT … FOR UPDATE ON policy_revisions WHERE id = :revision_id
L3  the currently active row       SELECT … FOR UPDATE ON policies WHERE is_active = TRUE
```

**The corrected design — see `00-leader-design-decisions.md` §3.**

The previous version of this document ordered the locks `L1 → L2 → L3`
with **no lock on the active-policy slot as a whole**, and asserted that
a deadlock was "impossible". **Both were corrected by the Leader:**

* **L0 was added.** A transaction-scoped advisory lock
  (`_POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002`) serialises every
  operation that can modify the active slot. Without it, READ COMMITTED
  lets a waiting `SELECT … FOR UPDATE … WHERE is_active = TRUE` return
  **no row** after the row it waited on was superseded, and there is
  **no lock at all** to take when the slot is empty.
* **The deadlock claim was withdrawn.** M15 documents the lock ordering,
  the relevant database exceptions, the rollback behaviour and the
  controlled conflict handling — it does **not** claim that deadlocks
  are impossible.

**Why the order is safe.** The lock order is a **total order on the
lock classes** (`L0 < L1 < L2 < L3`), and every operation acquires its
locks **monotonically** in that order:

* two operations on the **same** policy both want `L1` first — one waits
  for the other, and neither has taken anything else yet;
* the revision is always **subordinate** to the policy, so `L2` is never
  wanted by an operation that does not already hold `L1`;
* `L3` is always taken **last**, so an operation waiting for the active
  row cannot be waiting for a lock the other operation holds.

This makes a deadlock **unlikely**. It does not make one **impossible**,
and PostgreSQL's deadlock detector remains the backstop.

**The M14 advisory-lock namespace is preserved, not extended.** (Leader
decision **B-07** also keeps the **one-approver** model — M15 does not
introduce a quorum or a second approver. See §2.7 and
`09-open-findings-and-decisions.md` F-06.) The M14
advisory lock (`pg_advisory_xact_lock`, `_LAST_ADMIN_LOCK_KEY` in
`app/iam.py`) protects the *last active admin* in the **Core** context.
M15 adds a **separate** key for the **Detection** context:

| Lock | Key | Database |
|---|---|---|
| `_LAST_ADMIN_LOCK_KEY` | `0x5E0D0001` | Core |
| `_POLICY_ACTIVATION_LOCK_KEY` | `0x5E0D0002` | Detection |

The keys are distinct **and** advisory locks are scoped per-database, so
the two namespaces are disjoint on two independent grounds. The Core key
is never reused for a Detection purpose.

### 4.2 The transaction boundaries

| Operation | Transaction | Rows locked | Notes |
|---|---|---|---|
| create | 1 | — (the unique index arbitrates) | a duplicate version is a 409 |
| edit | 1 | `L1` | the optimistic token is checked inside the lock |
| submit | 1 | `L1` | the revision number is derived inside the lock |
| approve / request changes | 1 | `L1`, `L2` | the review row is inserted in the same transaction |
| **activate** | 1 | **`L0`**, `L1`, `L2`, `L3` | supersede + activate + the governance events, all in one transaction |

**No operation spans two transactions for its business effect.** The
Cross-context audit copy is the documented exception (§4.5).

### 4.2a The stale identity map

**Every state read that matters after a lock is acquired must be an
explicit refresh.** SQLAlchemy's identity map caches a loaded object per
identity key; a `SELECT … FOR UPDATE` that returns an already-loaded row
does **not** refresh the Python object unless the ORM is told to. Without
the refresh, the row lock would be held and protecting nothing.

The correction is `populate_existing()` alongside `with_for_update()`.

See `00-leader-design-decisions.md` §3.5 and `06-concurrency-and-security.md` §1.7.

### 4.3 The mandatory concurrency cases

| # | Case | The expected serial outcome |
|---|---|---|
| C1 | **edit vs submit** | one of them wins; the other sees the new `updated_at` (edit) or the new state (submit) and is refused with a 409. **Never** both succeed. |
| C2 | **edit vs activation** | the activation's hash check fails if the edit committed first (409); the edit fails if the activation committed first (the policy becomes immutable — 409). |
| C3 | **approve vs request changes** | exactly one decision is recorded. The loser hits `UNIQUE (revision_id)` → 409. |
| C4 | **two Managers approve the same revision** | exactly one `policy_reviews` row is inserted. The loser hits the unique constraint → 409. |
| C5 | **two Admins activate different approved policies** | **both may commit, in order** — serialised by `L0`. The supersession history, the governance records and the final active policy are asserted. |
| C6 | **approval of a stale revision** | the `expected_revision_id` check → 409. Tested **independently** of the stale-activation case. |
| C7 | **activation after approval invalidation** | the hash check → 409; the approval pointer was cleared. |
| C8 | **activation after an active-policy replacement** | **another valid approved activation can supersede it** — both commit, in order. |

> **The requirement — "the outcome must be equivalent to an allowed
> serial execution" — is met by construction.** Each operation takes the
> policy row's lock **first** and reads its state **under** that lock.
> Therefore each operation's decision is taken from a state that no
> concurrent operation could have changed, and the set of committed
> operations is a serial order that respects the transition relation.

### 4.4 The activation ordering constraint

Within the activation transaction:

```
1. L0                       <- the advisory lock, FIRST
2. L1, L2, L3               <- take the row locks, L3 as a FRESH query
3. re-read the policy under L1 with populate_existing()  (the authoritative state)
4. verify the approval and the exact revision
5. verify the approved content hash == the current content hash
6. revalidate the policy configuration
7. UPDATE the previously active row: is_active = FALSE, status = 'superseded'
8. FLUSH                                    ← the slot must be released first
9. UPDATE the approved row: is_active = TRUE, status = 'active'
10. insert the governance events (activation + supersession, same correlation_id)
11. COMMIT
```

> **Step 1 is not optional.** Without the advisory lock, READ COMMITTED
> allows a waiting `SELECT ... FOR UPDATE ... WHERE is_active = TRUE` to
> return **no row** after the row it waited on was superseded — and there
> is **no lock at all** when the slot is empty. `L0` guarantees that the
> second activation's statements run against a snapshot taken **after**
> the first transaction ended.
>
> **Step 2, the fresh query.** The active row is queried **after** `L0`
> is held, so the query reflects the preceding transaction's commit. It
> is never computed before the lock.
>
> **Step 8 is not optional either.** The partial unique index
> `idx_policies_single_active` allows exactly one active policy. The
> UPDATE that **releases** the slot must reach the database **before**
> the UPDATE that **claims** it, or the constraint rejects the
> activation. The existing code already flushes for exactly this reason
> (`app/detection.py:1440-1452`) and M15 preserves the mechanism.
>
> **Step 10 is authoritative.** The governance events are written in the
> **same** transaction as the mutation — they are the record, not a
> delivery mechanism. See `00-leader-design-decisions.md` §5.

### 4.5 The audit atomicity limit

> *"Document audit atomicity limits where existing cross-context audit
> delivery cannot share the Detection transaction."*

| Aspect | Behaviour |
|---|---|
| **The authoritative governance events** (`policy_governance_events`, Detection) | committed **in the same transaction** as the mutation they describe. **Atomic.** This covers creation, editing, submission, approval, request-changes, approval invalidation, activation **and** supersession. |
| **The authoritative review history** (`policy_reviews`, Detection) | committed **in the same transaction** as the state transition it authorises. **Atomic.** |
| **The Cross-context copy** (`audit_logs`, Core) | written to a **different database**. It **cannot** share the Detection transaction. It is attempted **after** the Detection COMMIT, at which point **no** lock is held. |
| **Consequence** | if the Core insert fails after the Detection commit, the governance change is committed but its cross-context audit copy is missing. The **authoritative** history is unaffected — it lives in the Detection context and is complete. |
| **The failure is observable** | a structured error is recorded with the `correlation_id`, the governance event id, the policy id, the action and the exception. The committed governance event carries the **same** `correlation_id`, so an investigator can join the two. |
| **What M15 does NOT do** | it does **not** introduce a distributed transaction, an outbox, a message broker or an event-delivery architecture. §17 forbids it and the existing architecture does not have it. The `policy_governance_events` table is a **local record**, not a delivery mechanism. |
| **What M15 does NOT claim** | it does **not** claim that a missing Core audit record is recoverable. There is no reconciliation job, no retry and no re-delivery. The gap is real and observable. See `00-leader-design-decisions.md` §6.3. |

**The existing audit mechanism is reused**: the `_audit(...)` helper
(`app/iam.py:49-74`) writes an `AuditLog` with `actor_id`, `actor_type`,
`action`, `resource`, `resource_id`, `before_state`, `after_state`,
`change_reason`, `ip_address` and `user_agent` — the exact field set the
M15 audit requirement asks for. The Core `audit_logs` table exists
(`schema-core-v3.4.sql:254`).

**What is recorded on every successful governance mutation:**

| Field | Value |
|---|---|
| actor user id | `ctx.user.id` |
| actor role | the role that authorised the operation |
| policy id | the policy |
| policy version | `policy.version` |
| revision id | the revision involved |
| action | `policy.create` / `policy.edit` / `policy.submit` / `policy.approve` / `policy.request_changes` / `policy.activate` / `policy.supersede` |
| previous state | the `status` before the transition |
| new state | the `status` after the transition |
| server timestamp | `datetime.now(timezone.utc)` |
| reason | the change reason or the review comment |
| content hash | the canonical hash of the relevant content |

> **A client-generated timeline entry is never authoritative.** The
> `alert_timeline` mechanism (`app/alerts.py:867`) is the SOC's own
> trail; it is **not** used for policy governance, and M15 does not
> write policy events into it. The authoritative review evidence is
> `policy_reviews`, and it is server-written.

---

## 5. The state machine in the database

### 5.1 The constraints

| Constraint | Where | What it prevents |
|---|---|---|
| `chk_policies_status` — `status IN ('draft','pending_review','changes_requested','approved','active','superseded')` | the `policies` table | an unknown state |
| `chk_policies_status_active` — `(status = 'active') = is_active` | the `policies` table | **P2** — the status and the flag disagreeing |
| `chk_policy_reviews_decision` — `decision IN ('approved','changes_requested')` | `policy_reviews` | an unknown decision |
| `uq_policy_revisions_number` — `UNIQUE (policy_id, revision_number)` | `policy_revisions` | two revisions with the same number |
| `uq_policy_reviews_revision` — `UNIQUE (revision_id)` | `policy_reviews` | **P6** — two decisions on one revision |
| `idx_policies_single_active` *(existing)* — `UNIQUE … WHERE is_active = TRUE` | `policies` | **P1** — two active policies |
| `policies.version` `UNIQUE` *(existing)* | `policies` | two policies with the same version string |

### 5.2 What the database cannot enforce

| Property | Why the database cannot enforce it | What enforces it instead |
|---|---|---|
| **P3** — no edit under review | the database cannot know that a write is an *edit* | the state check in the edit route |
| **P4** — no edit of what was in force | ditto | the immutability check in the edit route |
| **P5** — the approval covers a content | the hash lives in a JSONB snapshot; a CHECK constraint cannot compare it against the live row | the hash comparison at activation |
| **P7** — independence | the reviewer id lives in the Core context; there is **no FK** across contexts | the UUID comparison in the review route |
| **P9** — no gap in service | a transaction property, not a row property | the single transaction |
| **P10** — no bypass | a property of the API surface, not of the data | one route per transition |

> **This distinction is the same one M14-R1 had to draw** for the base
> role (`docs/v3.4/M14/review/03-invariants-and-concurrency.md` §1.1):
> *what the database guarantees* and *what the application guarantees*.
> M15 states it explicitly rather than leaving it implied.

### 5.3 The immutability of a revision — where it is enforced

| Layer | Mechanism | Strength |
|---|---|---|
| **Application** | no API route updates or deletes a `policy_revisions` row; the submit path only INSERTs | complete for every **supported** operation |
| **Database — deletion** | `ON DELETE RESTRICT` on `policy_revisions.policy_id` and `policy_reviews.revision_id` | a referenced revision cannot be deleted |
| **Database — update** | a `BEFORE UPDATE` trigger on `policy_revisions` that refuses any change to `content_snapshot`, `content_hash`, `policy_id`, `revision_number`, `submitted_by_user_id`, `submitted_at` | **closes the in-place UPDATE hole** |
| **Database — review rows** | no API path writes to `policy_reviews`; a `BEFORE UPDATE OR DELETE` trigger refuses both | the history is append-only |

> **The trigger is a proposal, listed as an open decision** in
> `00-baseline-and-scope.md` §8 items 2 and 3. Without it, "immutable"
> is an application-level convention only. The same reasoning M14-R1
> applied to the base-role invariant applies here: a property that the
> database *can* enforce should be enforced there, so a future code path
> cannot break it by accident.

---

## 6. The RBAC matrix — a compact reference

### 6.1 Backend

```
                       ADMIN   MANAGER   SOC   USER
read list/detail        ✔        ✔        ✔     ✘
read revisions/reviews  ✔        ✔        ✔     ✘
create / edit           ✔        ✘        ✘     ✘
submit                  ✔        ✘        ✘     ✘
approve                 ✘        ✔        ✘     ✘
request changes         ✘        ✔        ✘     ✘
activate                ✔        ✘        ✘     ✘
```

### 6.2 Frontend

| Control | ADMIN | MANAGER | SOC |
|---|---|---|---|
| Create | ✔ | ✘ | ✘ |
| Edit | ✔ (draft / changes_requested only) | ✘ | ✘ |
| Submit for review | ✔ (draft only) | ✘ | ✘ |
| Approve | ✘ | ✔ (pending_review only) | ✘ |
| Request changes | ✘ | ✔ (pending_review only) | ✘ |
| Activate | ✔ (approved only) | ✘ | ✘ |
| Review history | ✔ | ✔ | ✔ |
| Revision history | ✔ | ✔ | ✔ |
| Comparison | ✔ | ✔ | ✔ |

### 6.3 The two matrices must agree

> **The frontend mirrors the backend and never widens it.** Every cell of
> §6.2 is the corresponding cell of §6.1, narrowed by the state
> condition. A control that the backend would answer 403 for must not be
> rendered as available — and the M15 frontend tests assert the matrix
> cell by cell, so a divergence is a test failure, not a visual detail.
