# M15 — 01 — Policy Business Rules

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Date:** 2026-12-08
> **Phase:** **DESIGN** — written before any source modification
> **Status:** proposed for the Project Leader's approval; the gate (§00 §1) is still closed
>
> **This document defines WHAT the policy lifecycle must do. It does not
> say HOW it is implemented — that is `03-database-and-migration.md` and
> `04-api-contract.md`.**

---

## 1. The problem M15 solves

M14 closed the **account** side of the governance gap: privileged roles
are mutually exclusive, the last active admin is protected, and the audit
trail is readable by the right roles. It left the **policy** side open.

**M14 F-09 — the direct Admin activation path still exists.** Before M15:

```
Admin  →  PUT /policies/{id}      (edits the content)
       →  POST /policies/{id}/activate   (activates it, immediately)
```

There is **no independent review** in that path. The person who writes
the policy is the person who puts it into production, and the person who
puts it into production is the person who decides what counts as a
suspicious login. For a detection policy — the thing that decides whether
a user is challenged, blocked or let through — that is the classic
"one person holds two keys" defect.

**M15's answer:** split the lifecycle so that **writing** and
**approving** are different acts, performed by different accounts, and
**activating** can only happen on content that a reviewer has actually
approved.

---

## 2. The vocabulary

### 2.1 The six states

| State | Meaning | Who can see it | Editable? |
|---|---|---|---|
| `draft` | being written; no reviewer has looked at it | Admin, Manager, SOC (read) | **Yes** — Admin |
| `pending_review` | submitted; frozen; waiting for a Manager's decision | Admin, Manager, SOC (read) | **No** |
| `changes_requested` | a Manager asked for changes; frozen until the Admin edits it | Admin, Manager, SOC (read) | **No** until it becomes `draft` again |
| `approved` | a Manager approved a specific revision; it may be activated | Admin, Manager, SOC (read) | **No** |
| `active` | the one policy in force | everyone | **No** |
| `superseded` | was in force, replaced by a newer policy | everyone | **No** |

### 2.2 The three concepts that must not be conflated

| Concept | What it is | Where it lives |
|---|---|---|
| **Policy** | the identity — a `version` string and a row | `policies` |
| **Revision** | an immutable snapshot of the policy content at a point in time, with a hash | `policy_revisions` |
| **Review** | a Manager's decision about **one specific revision** | `policy_reviews` |

> **The distinction that matters:** the approval attaches to a
> **revision**, not to the policy. "Policy P is approved" is not a fact;
> "revision R3 of policy P is approved by Manager M" is. When the Admin
> edits the policy afterwards, revision R3 is still approved — but it is
> no longer *the* content of the policy, and therefore it cannot be
> activated.

### 2.3 The provenance marker

Every policy carries a `status_source`:

| Value | Meaning |
|---|---|
| `lifecycle` | the state was reached through the normal M15 lifecycle |
| `legacy_active` | classified by the M15 migration from a pre-existing **active** policy |
| `bootstrap` | created by the install/bootstrap seed — **no human review exists** |

> **`bootstrap` and `legacy_active` are not reviews.** They are explicit
> provenance labels. The M15 migration creates **no** `policy_reviews`
> row and **no** reviewer identity for any legacy policy, and the
> bootstrap seed creates **no** review row either. A Manager's approval
> must never be implied by the existence of an active policy.

---

## 3. The allowed transitions

### 3.1 The complete table

| # | From | To | Actor | Rule | Reason / condition |
|---|---|---|---|---|---|
| T1 | *(none)* | `draft` | Admin | create | the policy is created **inactive** and **unreviewed** |
| T2 | `draft` | `draft` | Admin | edit | an edit that **does not change** the content keeps the approval (if any) |
| T3 | `draft` | `draft` | Admin | edit | an edit that **does change** the content **invalidates** the approval and returns the policy to `draft` |
| T4 | `draft` | `pending_review` | Admin | submit | a **non-empty change reason** and a **valid** policy are required; an immutable revision is created |
| T5 | `pending_review` | `approved` | Manager | approve | the request names the **expected revision**; the reviewer is not the submitter |
| T6 | `pending_review` | `changes_requested` | Manager | request changes | the request names the expected revision; the **comment is mandatory** |
| T7 | `changes_requested` | `draft` | Admin | edit | the Admin edits the content; the policy returns to `draft` |
| T8 | `approved` | `draft` | Admin | edit | the content changed, so the approval no longer covers it |
| T9 | `approved` | `active` | Admin | activate | the request names the expected revision; the content hash must still match |
| T10 | `active` | `superseded` | **system** | automatic | a replacement policy is activated |

### 3.2 Every unsupported transition is rejected

The complete set of rejected transitions — anything not in T1–T10:

| From | Attempted to | Why it is refused |
|---|---|---|
| `pending_review` | `draft` (edit) | **a pending-review policy cannot be edited** — the reviewer's decision would be made against content that moved under them |
| `pending_review` | `active` | no approval exists |
| `pending_review` | `approved` → then activate without the revision | stale / wrong revision |
| `approved` | `pending_review` | the approval is already there; re-submitting would needlessly discard it |
| `approved` | `changes_requested` | only a Manager reviewing a **pending** revision can request changes; an approved revision is not under review |
| `active` | `draft` / `pending_review` / `approved` | **an active policy cannot be edited or re-reviewed** — historical assessments reference it |
| `superseded` | `active` | **a superseded policy cannot be directly reactivated** |
| `superseded` | `draft` / `pending_review` | reuse requires a **new policy version** and the full review process |
| `changes_requested` | `approved` | the Manager's decision was negative; only a **new** review round can approve |
| `changes_requested` | `active` | no approval |
| `changes_requested` | `superseded` | never activated, so it cannot be superseded |
| `draft` | `active` | **no approval exists** — this is the F-09 path M15 closes |
| `draft` | `superseded` | never activated |
| `draft` | `changes_requested` | only a Manager can produce that state, and only from `pending_review` |

**Rejection status:** **409** — "invalid lifecycle transition". The
response names the current state and the attempted transition.

### 3.3 There is no generic status-mutation endpoint

**No `PATCH /policies/{id}/status`, no `PUT /policies/{id}/state`, no
generic transition route.** Each transition has its own route, its own
authorization guard, its own request body and its own validation. A
client cannot ask the server to "set the status to X"; it can only ask
the server to perform a specific governed action.

> This is the same discipline M14 applied to the role grants: one route
> per action, so the guard is unambiguous and no route can be a
> general-purpose state writer.

---

## 4. The editing rules, precisely

### 4.1 Who may edit what

| Policy state | Admin | Manager | SOC | USER |
|---|---|---|---|---|
| `draft` | ✔ edit | ✘ | ✘ | ✘ |
| `changes_requested` | ✔ edit (→ `draft`) | ✘ | ✘ | ✘ |
| `pending_review` | ✘ | ✘ | ✘ | ✘ |
| `approved` | ✘ | ✘ | ✘ | ✘ |
| `active` | ✘ | ✘ | ✘ | ✘ |
| `superseded` | ✘ | ✘ | ✘ | ✘ |

> **Note the asymmetry with §3.1 T7.** The `changes_requested → draft`
> transition is an **edit**, and it is the Admin's. The Manager's
> `request changes` does not itself move the policy back to `draft`; it
> records a decision and freezes the policy in `changes_requested`. The
> Admin's next edit moves it to `draft`. This keeps the state
> transitions attributable to a single actor each.

### 4.2 The no-op edit

> *"An identical no-op edit must not unnecessarily invalidate an
> approval."*

**Rule.** The edit endpoint computes the **canonical content hash** of
the policy **after** applying the edit, and compares it with the
canonical content hash of the policy **before** the edit.

| Before | After | Result |
|---|---|---|
| hash **unchanged** | the content is identical | the approval is **preserved**; the policy stays `approved`; `updated_at` is still bumped (the write happened) |
| hash **changed** | the content differs | the approval is **invalidated**; the policy returns to `draft`; `approved_revision_id` and `approved_at` are cleared |

**What counts as "identical"?** The same canonical serialization the
hash is defined over — `version`, `name`, `description`, `rules`,
`config` — with sorted keys and a fixed separator. Two requests that
differ only in JSON key order, whitespace, or a `description` of `null`
vs `""`... are a judgement call:

> **Proposal, offered for the Leader's decision.** The canonical
> serialization **normalizes** `null` and `""` as *different* values
> (they are different JSON values), and it **preserves** the JSON key
> order irrelevance (sorted keys). A whitespace-only difference inside a
> rule `description` string is a **real** difference and invalidates the
> approval. This is the strict, defensible reading: *any* byte-level
> difference in the reviewed content invalidates the approval, because
> the approval covers the exact content.
>
> A looser reading — "compare the *semantic* content, ignoring
> description formatting" — would need a **second** normalization
> grammar, and M15 must not create a second rule grammar (the same
> argument that keeps one policy validator, `§7`).

### 4.3 The meaningful change

> *"A meaningful content change must invalidate it."*

Covered by §4.2: the hash changes → the approval is cleared, the policy
returns to `draft`, and the Admin must **submit again** and obtain a
**new** approval. The **old review record stays in the history** —
it is never deleted (§6).

### 4.4 Immutability of what has been in force

> *"An active or previously activated policy cannot be edited."*

This is the **existing** v3.3 rule and M15 **preserves** it — the reason
is unchanged and remains correct: the historical `risk_assessments`
reference the policy by id, so changing its rules would rewrite history.

| The policy | Editable? | Why |
|---|---|---|
| never activated, `draft` | ✔ | no history depends on it |
| never activated, `approved` | ✘ | it is frozen under review |
| **currently active** | ✘ | it is in force right now |
| **previously activated** (`activated_at IS NOT NULL`, not active now) | ✘ | historical assessments reference it |

**How it is detected:** `is_active = TRUE` **or** `activated_at IS NOT
NULL` — exactly the existing check in `app/detection.py:1619-1643`. The
existing `409` response is preserved.

### 4.5 Superseded policies

> *"A superseded policy cannot be directly reactivated. Reuse requires
> creating a new policy version and completing the full review process."*

**Rule.** Once a policy is `superseded`:
* it cannot be activated (T10's target is reached only from `active`);
* it cannot be edited;
* it cannot be re-submitted for review.

The **supported** path is:

```
create a NEW policy (new version string)  →  draft
  → edit           →  draft
  → submit         →  pending_review  (+ an immutable revision)
  → approve        →  approved         (+ a review record)
  → activate       →  active
  → (the old one)  →  superseded
```

**Why a new version and not a reactivation.** The superseded policy's
content is referenced by the `risk_assessments` it produced while it was
active. Reactivating it would mean the same policy id carries two
different periods of operational meaning, and the `version` string — which
is **immutable** and **unique** today (`schema-detection-v3.3.sql:37`) —
would no longer identify one content.

---

## 5. The submission rule

### 5.1 What a submission requires

| Requirement | Enforced by | Failure |
|---|---|---|
| the policy is in `draft` | state check | **409** |
| a **non-empty change reason** | body validation | **422** |
| the policy content is **valid** | the canonical validator | **422** |
| the Admin is not the submitter of an *active* review | — | — |

**"Non-empty"** means: not `None`, not `""`, and **not whitespace-only**.
A reason of `"   \n\t "` is rejected. The rule is stated explicitly
because the M15 task requires the request-changes comment to reject
whitespace-only values, and the same strictness is applied to the change
reason for consistency — a change reason that is only whitespace carries
no information for the reviewer.

### 5.2 What a submission creates

Every successful submission creates **exactly one immutable revision**:

| Field | Content |
|---|---|
| `policy_id` | the policy |
| `revision_number` | 1, 2, 3, … **per policy**, unique |
| `content_snapshot` | the exact reviewable content: `version`, `name`, `description`, `rules`, `config` |
| `content_hash` | the server-computed hash of the canonical serialization of that content |
| `change_reason` | the Admin's mandatory statement |
| `validation_evidence` | the **server's** validation result: the problems list (empty = valid) and the resolved config/thresholds actually used |
| `submitted_by_user_id` | the Admin's **immutable** user id |
| `submitted_at` | the server timestamp |

**The client never supplies the hash, the validation evidence, the
revision number, the submitter or the timestamp.** All five are
server-generated. The extended server-owned field set (§9.2) names them
explicitly, so an injection attempt gets a named error instead of a
silent acceptance.

### 5.3 The validation evidence is real

> *"Record real validation results. Do not fabricate simulation,
> replay, precision, recall or false-positive statistics."*

**`validation_evidence` contains exactly two things:**

```json
{
  "valid": true,
  "problems": [],
  "resolved_config": { "weights": {"rule": 0.4, "ml": 0.6},
                       "thresholds": {"low": 0.25, "medium": 0.5, "high": 0.75} }
}
```

* `problems` — the **actual** output of the canonical validator
  (`_policy_validation_problems`), which is empty because the submission
  only succeeds on a valid policy.
* `resolved_config` — the **actual** output of `resolve_config`, i.e.
  the thresholds and weights the policy will really be scored with,
  **including the fallback defaults** when the stored config is
  incomplete. This is what a reviewer needs to see: the config that will
  actually be used, not the config that was submitted.

**There is no simulation, no replay, no precision/recall, no
false-positive rate.** The M15 **Policy Simulation Engine** is explicitly
out of scope (§17), and M15 will not report a number it did not compute.
The **only** statistics M15 reports are the counts that are literally
true: the number of rules, the number of revisions, the number of
reviews.

### 5.4 The revision number

`revision_number` starts at **1** for the first submission of a policy
and increments by one for each subsequent submission of the **same**
policy. The `UNIQUE (policy_id, revision_number)` constraint is the
arbiter; a duplicate is a **409**.

The counter is derived from the existing rows (`MAX(revision_number)` for
the policy) inside the same transaction that holds the policy's row
lock, so two concurrent submissions of the same policy cannot produce the
same number — and the unique constraint is the final backstop.

---

## 6. The review rules

### 6.1 What a Manager may decide

| Decision | Effect | Comment |
|---|---|---|
| `approved` | the policy becomes `approved`; `approved_revision_id` = the reviewed revision; `approved_at` = now | **optional** |
| `changes_requested` | the policy becomes `changes_requested`; the reviewed revision keeps its `changes_requested` decision | **mandatory, non-whitespace** |

### 6.2 The expected revision is mandatory

> *"Require the expected revision identity for review requests. Reject
> stale revision requests."*

Every review request carries `expected_revision_id` — the revision the
Manager believes they are reviewing.

| Situation | Result |
|---|---|
| `expected_revision_id` == the policy's `current_revision_id` | the review proceeds |
| `expected_revision_id` is a **different** revision of the **same** policy | **409** — stale; the policy has moved on since the Manager read it |
| `expected_revision_id` belongs to a **different** policy | **409** — "an approval must not authorize … another policy" |
| `expected_revision_id` does not exist | **404** |
| `expected_revision_id` is missing from the body | **422** |

### 6.3 Self-approval is refused

> *"Enforce self-approval restrictions using immutable user IDs, not
> usernames or current role names."*

**Rule.** The review is refused with **403** when the authenticated
**user id** equals either:

* the policy's `created_by`, **or**
* the revision's `submitted_by_user_id`.

**Why both.** The `created_by` check covers the original author; the
`submitted_by_user_id` check covers the case where a *different* Admin
submitted a revision of a policy the reviewer originally created. Either
way the reviewer is not independent of the content.

**Why user ids and not names.** A username can be changed; a role name
can be re-granted. The **UUID** is immutable, so the restriction survives:

* a rename of the account,
* a **role change** — an account that was the submitter and *later* became
  a `SECURITY_MANAGER` is still the submitter and is still refused,
* the deletion and re-creation of an account under the same username
  (which yields a **new** UUID and therefore is **not** caught — this is
  a deliberate, documented limitation; see §10).

### 6.4 At most one final decision per revision

> *"At most one final review decision per submitted revision."*

**Enforced by the database:** `UNIQUE (revision_id)` on `policy_reviews`.
A second decision on the same revision is a unique violation, converted
to a **409** — "this revision has already been reviewed".

The application also refuses it earlier: once a revision has a review
record, the policy is no longer in `pending_review`, so the review
route's state check rejects the request before it reaches the insert.
**Both layers exist**; the database is the arbiter under concurrency.

### 6.5 The review history is never pruned

> *"Old reviews must remain in history when their approval is no longer
> eligible for activation. Do not delete historical approval records as
> a means of invalidating an approval."*

**Rule.** The approval is invalidated by **clearing the pointer**
(`approved_revision_id = NULL`, `approved_at = NULL`, status → `draft`),
**never** by deleting the `policy_reviews` row.

The consequence: a revision that was approved and then invalidated by an
edit keeps its `approved` review record **forever**, and the API shows
it as a historical approval that is **no longer eligible for
activation**. The API distinguishes the two:

```json
{
  "revision_id": "…",
  "decision": "approved",
  "reviewed_by_user_id": "…",
  "reviewed_at": "…",
  "eligible_for_activation": false,
  "ineligible_reason": "the policy content changed after this revision was approved"
}
```

### 6.6 Repeated review rounds

> *"Repeated review rounds."*

The supported cycle, and it is **unbounded**:

```
draft ──submit──▶ pending_review ──request changes──▶ changes_requested
                        ▲                                    │
                        │                            Admin edit│
                        └────────────────────────────────────┘

draft ──submit──▶ pending_review ──approve──▶ approved ──activate──▶ active
```

Each round creates a **new revision** (`revision_number` 1, 2, 3, …) and
a **new review record**. The revision numbers and the review records are
therefore a complete, append-only history of the policy's governance.

**After a `changes_requested` decision, the old revision is closed.**
The policy's `current_revision_id` moves to the **new** revision at the
next submission. The old revision and its `changes_requested` decision
remain in the history, permanently.

### 6.7 The comparison baseline — BINDING (B-01)

> **Leader decision B-01 is binding: there is NO mandatory re-review
> solely because the active policy changes.**

**The rule.**

| Aspect | The behaviour |
|---|---|
| what is recorded | at submission, the currently active policy is recorded as the revision's `comparison_baseline_policy_id` |
| what the reviewer sees | the diff against that baseline |
| when the active policy changes while the revision is pending | the revision's approval is **unaffected** |
| the activation | **succeeds** — a baseline change never blocks it |
| the exposure | the API returns `comparison_baseline_changed: true` when the baseline differs from the current active policy |

**What M15 must NOT build.**

* an invalidation of `approved_revision_id` caused by a baseline change;
* a rejection of an activation caused by a baseline change;
* a "re-review required" flag that blocks anything.

> **The correction to the earlier draft.** The earlier design surfaced
> the baseline change but left the re-review question open. **B-01 now
> settles it**, and the implementation must not build a mechanism that
> could later be read as such a requirement.

---

## 7. The validation rules

### 7.1 One validator, not two

> *"Reuse the canonical policy validators in app/detection.py. Do not
> create a parallel validator with different semantics."*

**M15 reuses, unmodified:**

| Validator | Location | Used at |
|---|---|---|
| `validate_rule(rule)` | `app/detection.py` | create, edit, submit, activate |
| `resolve_config(config)` | `app/detection.py:139-180` | create, edit, submit, activate |
| `_policy_validation_problems(rules, config)` | `app/detection.py:1285-1319` | create, edit, submit, activate |

**M15 adds no new rule grammar.** The frontend's
`frontend/src/features/policies/policyValidation.ts` remains a
**usability layer** (it helps the Admin while typing); the **server**
remains the authority, and it keeps using the same validator it always
used.

### 7.2 Where validation happens

| Boundary | Validated? | Failure |
|---|---|---|
| create (`POST /policies`) | ✔ | **422** (new bodies) / **400** (existing body — see §9.3) |
| edit (`PUT /policies/{id}`) | ✔ — only when `rules` or `config` is sent | same |
| **submit** | ✔ — **mandatory** | **422** |
| review (approve / request changes) | ✔ — the revision was validated at submit time; re-validated on activation | — |
| **activate** | ✔ — **mandatory, re-validated at activation time** | **422** |

**Why re-validate at activation.** The policy content can only change
through the edit endpoint, and the edit endpoint validates too — but the
activation path is the last gate before the content reaches the scoring
engine, and the existing activation endpoint **already re-validates**
(`app/detection.py:1414-1433`). M15 preserves that behaviour. It is
cheap and it is the last line of defence.

### 7.3 What is NOT silently changed

M15 changes **none** of the following. They are verified unchanged by
hash comparison against the pre-M15 baseline (`00-baseline-and-scope.md`
§5):

| Item | Where | Status in M15 |
|---|---|---|
| allowed feature names (the six) | `app/detection.py` | **unchanged** |
| rule operators | `app/detection.py::compare` | **unchanged** |
| rule normalization | `app/detection.py::evaluate_rules` | **unchanged** |
| score contributions | `app/detection.py::evaluate_rules` | **unchanged** |
| weight interpretation | `app/detection.py::resolve_config` | **unchanged** |
| risk level boundaries | `app/detection.py` | **unchanged** |
| detection decisions | `app/detection.py` | **unchanged** |
| ML fallback behaviour | `app/detection.py:643-663` | **unchanged** |

> **M15 introduces no separately approved defect correction.** The M15
> task's condition — *"Preserve existing accepted policy field semantics
> unless a separately approved defect correction exists"* — is satisfied
> by changing **nothing** in the validator semantics.

---

## 8. The activation rules

### 8.1 The preconditions

Activation is refused unless **all** of these hold:

| # | Precondition | Failure |
|---|---|---|
| 1 | the caller is a `SECURITY_ADMIN` | **403** |
| 2 | the policy's status is `approved` | **409** |
| 3 | `expected_revision_id` is present in the body | **422** |
| 4 | `expected_revision_id` == the policy's `approved_revision_id` | **409** (stale) |
| 5 | `expected_revision_id` == the policy's `current_revision_id` | **409** (stale) |
| 6 | the revision's `policy_id` == this policy | **409** |
| 7 | the revision has an `approved` review record | **409** |
| 8 | the revision's `content_hash` == the hash of the **current** policy content | **409** |
| 9 | the policy content is valid **right now** | **422** |

> **Precondition 8 is the heart of the rule.** The approval covers a
> **specific content**. If the policy's content has changed since the
> approval, the approval does not cover what would be activated. The
> hash comparison is done **server-side** on the canonical
> serialization — the client never supplies the hash, so it cannot lie
> about it.

### 8.2 The activation sequence

All of it in **one transaction**:

```
1. acquire the locks (§5 of 00-baseline-and-scope.md — D-07)
2. read the authoritative current state (the policy row, re-read under lock)
3. verify the approval and the exact revision        (preconditions 2-7)
4. verify the approved content matches the current content   (precondition 8)
5. revalidate the policy configuration               (precondition 9)
6. supersede the previous active policy   (is_active = FALSE, status = 'superseded')
7. activate the approved policy            (is_active = TRUE,  status = 'active')
8. persist the audit evidence
```

> **Step 6 before step 7** is not cosmetic. The partial unique index
> `idx_policies_single_active` allows exactly one active policy, so the
> UPDATE that **releases** the slot must reach the database **before** the
> UPDATE that **claims** it. The existing code already documents this
> and already flushes for it (`app/detection.py:1440-1452` — *"the UPDATE
> that releases the slot has to reach the database first"*). M15 keeps
> that behaviour.

### 8.3 If activation fails

> *"If activation fails, the previous active policy must remain active."*

Because the whole sequence is **one transaction**, a failure at any step
rolls the whole thing back: the previous active policy keeps
`is_active = TRUE` and `status = 'active'`, and no partial state is
visible.

**There is no committed interval with no active policy** during an
ordinary replacement, because the supersede and the activate are in the
same transaction.

> **The legacy fallback is retained.** `get_active_policy` returning
> `None` still produces the documented no-policy behaviour — allow,
> `risk_level="low"`, `ml_status="unavailable"`
> (`app/detection.py:643-663`). That path exists for **unrelated legacy
> conditions** (a database with no active policy at all) and M15 does not
> remove it. It is not a path M15 *reaches* through an ordinary
> replacement, because the replacement is atomic.

### 8.4 The runtime consumer

> *"Detection must consume only the policy that is currently active."*

`get_active_policy` (`app/detection.py:182-184`) selects
`Policy.is_active.is_(True)`. M15 changes **neither** the function nor
its call site (`app/detection.py:641`), and the status column is **not**
consulted by the scoring path.

**Why `is_active` and not `status`.** The scoring path is protected by a
mechanism that already exists and is already proven — the partial unique
index plus the row lock. Introducing a *second* selection predicate
(`status = 'active'`) would create two sources of truth that could
disagree. The status column is the **governance** view; `is_active` is
the **runtime** view; the consistency invariant (`00-baseline-and-scope.md`
D-01) guarantees they agree, and the database CHECK constraint makes
them unable to disagree.

---

## 9. The server-owned field rule

### 9.1 The rule

> *"Never accept client-supplied: reviewer identity, server-generated
> approval timestamps, approval status, active status, content hash as
> authoritative truth, system-generated audit identity."*

### 9.2 The extended set

The existing `SERVER_OWNED_POLICY_FIELDS` (`app/schemas.py:413-419`) is
**extended**, not replaced:

| Field | On which body |
|---|---|
| `is_active`, `created_by`, `created_at`, `updated_at`, `activated_at`, `deactivated_at` | create, update |
| `status`, `status_source`, `current_revision_id`, `approved_revision_id`, `approved_at`, `superseded_at` | create, update |
| `content_hash`, `validation_evidence`, `revision_number`, `submitted_by_user_id`, `submitted_at`, `comparison_baseline_policy_id` | submit |
| `reviewed_by_user_id`, `reviewed_at`, `decision`, `revision_content_hash` | approve, request-changes |

**Each body declares these fields explicitly** — the same technique the
existing code uses — so the client gets an error that **names** the
offending field instead of a generic "unexpected key".

### 9.3 The status-code map — BINDING (B-05)

> **Leader decision B-05 is binding.** The existing HTTP validation
> contracts are **preserved**, including the intentional legacy **400**
> responses.

| The condition | The status | Which routes |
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

**The reasoning.** The existing policy endpoints answer **400** for an
invalid policy (`app/detection.py:1521-1530`, `1595-1604`). Changing
that would break the existing clients and the existing tests, and M15
must not weaken them. The **new** M15 bodies have no legacy contract to
preserve, so they use **422** — the semantically correct code for a
well-formed request with invalid content.

> **The consequence.** A client that already handles 400 for an invalid
> policy keeps working. The new endpoints are unambiguous.

---

## 10. The known limitations of these rules

| # | Limitation | Why it is not fixed in M15 |
|---|---|---|
| 1 | **The administrative-independence risk (M14 R-01) remains.** One administrator can create a second account, grant it a privileged role and act through it. M15's self-approval rule prevents *one account* from approving its own work; it does not prevent *one administrator* from doing so **by proxy**. | M15 must not redesign privileged-account provisioning (§17). The second-approver control is the M14 **E-06** open item and remains for the M15/M16 review. **Documented in M15 as `09-open-findings-and-decisions.md`.** |
| 2 | **A deleted-and-recreated account escapes the self-approval check.** The check compares UUIDs; a new account with the same username has a new UUID. | Closing it needs a person-level identity, which is a larger design than M15's scope. Documented, not silently ignored. |
| 3 | **The Manager could approve a policy the Admin wrote, if the two are different people but the same organisation.** M15 enforces *account* independence, not *organisational* independence. | The organisational rule is a business decision; M15 does not invent it. |
| 4 | **The audit trail is split across two databases.** The authoritative review history is in the Detection context; the Core `audit_logs` copy is a separate transaction. | M15 must not introduce a cross-context transaction or an event-delivery architecture (§10). The atomicity limit is documented in `06-concurrency-and-security.md`. |
| 5 | **The review history is not tamper-evident.** Rows can be changed by anyone with database write access. | A hash chain over the review history is a design beyond M15's stated scope; noted for a later milestone. |
| 6 | **A privileged direct-SQL actor can still mutate a submitted revision or a review row.** M15 installs **no immutability triggers** (Leader decision **B-04**), so immutability is enforced by the supported application operations plus the database constraints — **not** against a direct `UPDATE`. | **B-04 explicitly declines the triggers.** The Detection database is not reachable by ordinary API callers; only the application's service account writes to it. The residual risk is documented as open item **M15-F-11**. See `00-leader-design-decisions.md` §2.5. |

---

## 11. Rule → test traceability

Every rule in this document has a test. The identifiers are the ones the
M15 test report (`07-test-report.md`) uses.

| Rule | Section | Test IDs |
|---|---|---|
| create → `draft`, inactive | §3.1 T1 | POL-01, POL-11 |
| edit in `draft` | §3.1 T2/T3 | POL-12 |
| submit → `pending_review` + a revision | §3.1 T4, §5 | POL-13, POL-14 |
| approve → `approved` | §3.1 T5, §6 | POL-15, POL-16 |
| request changes → `changes_requested` | §3.1 T6, §6.1 | POL-17 |
| `changes_requested` → `draft` on edit | §3.1 T7, §4.1 | POL-18 |
| a content change invalidates the approval | §4.2, §4.3 | POL-19 |
| a no-op edit preserves the approval | §4.2 | POL-20 |
| activate → `active`, superseding the old one | §3.1 T9/T10, §8 | POL-06, POL-07, POL-08, POL-09 |
| every unsupported transition is refused | §3.2 | POL-10 |
| the mandatory change reason | §5.1 | POL-14 |
| the mandatory review comment | §6.1 | POL-17 |
| a stale revision is refused | §6.2, §8.1 | POL-09, POL-20 |
| self-approval is refused, including after a role change | §6.3 | POL-03, POL-04 |
| one final decision per revision | §6.4 | POL-09 |
| the review history is never pruned | §6.5 | POL-20 |
| repeated review rounds | §6.6 | POL-10 |
| the runtime consumes only the active policy | §8.4 | POL-06, POL-07 |
| the canonical validators are reused | §7 | POL-11, POL-13 |
| the server-owned fields are rejected | §9 | POL-11, POL-14, POL-15 |
| the legacy policies are classified | §2.3 | POL-02 |
