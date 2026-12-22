# M15 — 04 — API Contract

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Date:** 2026-12-08
> **Phase:** **DESIGN** — written before any source modification
> **Status:** proposed for the Project Leader's approval; the gate (`00-baseline-and-scope.md` §1) is still closed
>
> **This document defines the HTTP contract. It does not implement it.**

---

## 1. The conventions being preserved

### 1.1 The prefix and the router

**The prefix does not change.** `app/detection.py:58`:

```python
policy_router = APIRouter(prefix="/api/v1/policies", tags=["policies"])
```

and `app/main.py:119` registers it with `app.include_router(policy_router)`.

**Every M15 route lives on `policy_router`.** No new router, no new
prefix, no new tag.

### 1.2 The existing routes

| Method | Path | Handler | Line |
|---|---|---|---|
| GET | `/api/v1/policies` | `list_policies` | 1347 |
| GET | `/api/v1/policies/{policy_id}` | `get_policy` | 1376 |
| POST | `/api/v1/policies/{policy_id}/activate` | `activate_policy` | 1403 |
| POST | `/api/v1/policies` | `create_policy` | 1502 |
| PUT | `/api/v1/policies/{policy_id}` | `edit_policy` | 1575 |

### 1.3 The conventions

| Convention | How it is expressed today | M15 |
|---|---|---|
| **The guard** | `ctx: AuthContext = Depends(require_roles("A","B"))` (`app/authz.py:172-195`) | **unchanged** |
| **The database** | `db=Depends(get_detection_db)` | **unchanged** |
| **The error** | `raise HTTPException(status_code=…, detail=…)` | **unchanged** |
| **The error body** | `detail={"message": …, "problems": [...]}` for a multi-problem validation failure | **extended** — the same shape for the new routes |
| **The response model** | a Pydantic model in `app/schemas.py` | **extended** |
| **The body model** | `model_config = ConfigDict(extra="forbid")` | **unchanged** — this is what rejects an unknown field |
| **The concurrency token** | `expected_updated_at` on the edit body | **extended** — `expected_revision_id` on the review and activation bodies |
| **The server-owned fields** | declared explicitly so the client gets a *named* error | **extended** |
| **The openapi tag** | `tags=["policies"]` | **unchanged** |

### 1.4 The status codes

| Code | Meaning | Used for |
|---|---|---|
| **200** | OK | every successful read and every successful mutation |
| **201** | Created | `POST /api/v1/policies` (the existing convention) |
| **401** | unauthenticated | no token, an expired token, a revoked session, an inactive account |
| **403** | unauthorized | the role is not permitted, **or** the prohibited self-approval, **or** a `USER` reaching a privileged endpoint |
| **404** | not found | the policy / revision does not exist |
| **409** | conflict | an invalid lifecycle transition, a stale revision, a hash mismatch, a duplicate version, a concurrent conflict |
| **422** | invalid input | a **new** request-schema validation failure, an invalid policy on the **new** bodies, a missing/whitespace-only reason, an injected server-owned field |
| **400** | invalid input *(legacy, preserved)* | an invalid policy on the **existing** create/edit bodies |

> **BINDING — Leader decision B-05.** The existing HTTP validation
> contracts are **preserved**, including the intentional legacy **400**
> responses on the existing create/edit bodies
> (`app/detection.py:1521-1530`, `1595-1604`). The **new** M15 bodies
> use **422**. Changing an existing status code would break the
> existing clients and the existing tests.

---

## 2. The endpoint inventory

### 2.1 The summary

| # | Method | Path | Roles | New? |
|---|---|---|---|---|
| 1 | GET | `/api/v1/policies` | ADMIN, MANAGER, SOC | **extended** |
| 2 | GET | `/api/v1/policies/{policy_id}` | ADMIN, MANAGER, SOC | **extended** |
| 3 | POST | `/api/v1/policies` | ADMIN | **extended** |
| 4 | PUT | `/api/v1/policies/{policy_id}` | ADMIN | **extended** |
| 5 | POST | `/api/v1/policies/{policy_id}/submit` | ADMIN | **new** |
| 6 | POST | `/api/v1/policies/{policy_id}/approve` | MANAGER | **new** |
| 7 | POST | `/api/v1/policies/{policy_id}/request-changes` | MANAGER | **new** |
| 8 | POST | `/api/v1/policies/{policy_id}/activate` | ADMIN | **modified** |
| 9 | GET | `/api/v1/policies/{policy_id}/revisions` | ADMIN, MANAGER, SOC | **new** |
| 10 | GET | `/api/v1/policies/{policy_id}/reviews` | ADMIN, MANAGER, SOC | **new** |

**No endpoint is removed.** The two that change shape — the activate
route and the two read routes — keep their path, their method and their
guard.

---

## 3. The read endpoints

### 3.1 `GET /api/v1/policies`

**Guard:** `SECURITY_ADMIN`, `SECURITY_MANAGER`, `SOC_ANALYST`.
**Reuses the existing route and the existing guard.**

**The response** — the existing `list` shape, extended:

```json
[
  {
    "id": "…",
    "version": "v1.0",
    "name": "…",
    "description": "…",
    "rule_count": 6,
    "is_active": true,
    "created_at": "…",
    "activated_at": "…",

    "status": "active",
    "status_source": "legacy_active",
    "revision_number": 3,
    "review_state": "approved",
    "approved": true,
    "pending_review": false
  }
]
```

| Field | Type | Meaning |
|---|---|---|
| `status` | str | the lifecycle state |
| `status_source` | str | `lifecycle` / `legacy_active` / `bootstrap` — the provenance |
| `revision_number` | int | the current revision number (0 when never submitted) |
| `review_state` | str | a convenience: `none` / `pending` / `approved` / `changes_requested` |
| `approved` | bool | whether there is a live approval |
| `pending_review` | bool | whether the policy is awaiting a decision |

**Why the convenience fields.** The frontend must render a status badge
and must know which buttons to enable. Deriving that from `status` alone
is possible, but `approved` and `pending_review` remove the need for the
frontend to re-implement the state logic — which is exactly the drift
the M14 one-table discipline exists to prevent.

**The existing fields are unchanged.** `id`, `version`, `name`,
`description`, `rule_count`, `is_active`, `created_at`, `activated_at`
keep their names, types and meaning. **No existing client breaks.**

### 3.2 `GET /api/v1/policies/{policy_id}`

**Guard:** the same three roles.
**Reuses the existing route and the existing guard.**

**The response** — the existing `PolicyDetail`, extended:

```json
{
  "id": "…",
  "version": "v1.0",
  "name": "…",
  "description": "…",
  "rules": [ … ],
  "config": { … },
  "is_active": false,
  "created_by": "…",
  "created_at": "…",
  "updated_at": "…",
  "activated_at": null,
  "deactivated_at": null,

  "status": "pending_review",
  "status_source": "lifecycle",
  "current_revision": {
    "id": "…",
    "revision_number": 2,
    "content_hash": "sha256:…",
    "change_reason": "…",
    "submitted_by_user_id": "…",
    "submitted_at": "…"
  },
  "approved_revision": null,
  "approved_at": null,
  "superseded_at": null,
  "comparison_baseline": {
    "policy_id": "…",
    "version": "v1.0",
    "changed": true
  }
}
```

**`current_revision`** — a *summary*, not the full snapshot. The full
snapshot is at `/revisions/{n}` or in the revisions list. Keeping the
summary small means the detail page does not have to load a full copy of
the policy content twice.

**`comparison_baseline`** — the policy that was active when the current
revision was submitted, and whether it has changed since. This is the
"expose the comparison-baseline change clearly" requirement
(`01-policy-business-rules.md` §6.6 of the M15 baseline / D-06).

### 3.3 `GET /api/v1/policies/{policy_id}/revisions`

**Guard:** the three read roles.
**New.**

```json
{
  "policy_id": "…",
  "revisions": [
    {
      "id": "…",
      "revision_number": 2,
      "content_hash": "sha256:…",
      "change_reason": "Added the impossible-travel rule",
      "validation_evidence": { "valid": true, "problems": [] },
      "submitted_by_user_id": "…",
      "submitted_at": "…",
      "is_current": true,
      "is_approved": false,
      "eligible_for_activation": false,
      "ineligible_reason": null,
      "decision": null,
      "reviewed_by_user_id": null,
      "reviewed_at": null
    }
  ]
}
```

**The ordering** is `revision_number DESC` — newest first, matching the
policy list's `created_at DESC` ordering.

**`eligible_for_activation`** — the per-revision answer to *"can this
revision still be activated?"*. It is `false` when the revision is not
the approved one, or when the policy's content has changed since. The
`ineligible_reason` names which.

### 3.4 `GET /api/v1/policies/{policy_id}/reviews`

**Guard:** the three read roles.
**New.**

```json
{
  "policy_id": "…",
  "reviews": [
    {
      "id": "…",
      "revision_id": "…",
      "revision_number": 2,
      "decision": "approved",
      "review_comment": "Reviewed against the detection rules; the thresholds are correct.",
      "reviewed_by_user_id": "…",
      "reviewed_at": "…",
      "revision_content_hash": "sha256:…",
      "eligible_for_activation": true,
      "ineligible_reason": null
    },
    {
      "id": "…",
      "revision_id": "…",
      "revision_number": 1,
      "decision": "changes_requested",
      "review_comment": "The weight on the device rule is too high; please reduce it.",
      "reviewed_by_user_id": "…",
      "reviewed_at": "…",
      "revision_content_hash": "sha256:…",
      "eligible_for_activation": false,
      "ineligible_reason": "the review decision was 'changes_requested'"
    }
  ]
}
```

**The ordering** is `reviewed_at DESC` — the most recent decision first.

**The history is never pruned.** A review whose approval was invalidated
by a later edit **stays in the list**, with `eligible_for_activation:
false` and an `ineligible_reason` that says why. This is the visible
expression of *"do not delete historical approval records as a means of
invalidating an approval"*.

#### 3.4a The governance events in the same response

> **Added by the M15-D1 Leader review.** The review history alone does
> not record every successful governance mutation. The endpoint returns
> **both** the review decisions **and** the authoritative governance
> events.

**Why one endpoint.** The review history and the governance history are
the same history from the reader's point of view: *"what happened to
this policy, and who did it."* Splitting them would make the reader
reconstruct the chronology by hand — exactly what the M14 one-table
discipline exists to prevent.

```json
{
  "policy_id": "…",
  "approval_state": "approved",
  "approved": true,
  "reviews": [ … the review decisions … ],
  "events": [
    {
      "id": "…",
      "policy_id": "…",
      "revision_id": "…",
      "actor_user_id": "…",
      "actor_role": "SECURITY_MANAGER",
      "event_type": "policy.approved",
      "previous_state": "pending_review",
      "new_state": "approved",
      "content_hash": "sha256:…",
      "details": { "…": "…" },
      "created_at": "…"
    },
    {
      "id": "…",
      "event_type": "policy.activated",
      "actor_role": "SECURITY_ADMIN",
      "previous_state": "approved",
      "new_state": "active",
      "details": { "correlation_id": "…" }
    },
    {
      "id": "…",
      "event_type": "policy.superseded",
      "actor_role": "SECURITY_ADMIN",
      "previous_state": "active",
      "new_state": "superseded",
      "details": { "correlation_id": "…" }
    }
  ]
}
```

**The activation and supersession share a `correlation_id`** — they are
attributable to the **same** authorized activation operation.

**The `events` array is the complete authoritative governance record**
for the policy: creation, editing, submission, approval, request-changes,
approval invalidation, activation and supersession.

---

## 4. The write endpoints

### 4.1 `POST /api/v1/policies` — create

**Guard:** `SECURITY_ADMIN`.
**Extended.** The existing route, the existing body, the existing guard.

**The body** — the existing `PolicyCreateRequest`, unchanged in its
accepted fields:

```json
{
  "version": "v2.0",
  "name": "…",
  "description": "…",
  "rules": [ … ],
  "config": { … }
}
```

**The response** — the existing `PolicyDetail`, extended with the
lifecycle fields. The new policy is `status: "draft"`,
`status_source: "lifecycle"`, `is_active: false`.

**The server-owned injection attempt** — the existing
`_server_owned_problems` mechanism, extended with the new fields:

```json
{ "version": "v2.0", "rules": [ … ], "status": "active" }
```

→ **422** (or **400** on the existing body — see §1.4):

```json
{
  "detail": {
    "message": "Policy is invalid",
    "problems": ["status is managed by the server and cannot be set by the client"]
  }
}
```

### 4.2 `PUT /api/v1/policies/{policy_id}` — edit

**Guard:** `SECURITY_ADMIN`.
**Extended.** The existing route, the existing body, the existing guard.

**The body** — the existing `PolicyUpdateRequest`:

```json
{
  "name": "…",
  "description": "…",
  "rules": [ … ],
  "config": { … },
  "expected_updated_at": "2026-12-08T01:11:22.123456Z"
}
```

**What M15 adds to this route's behaviour** (the route itself is not
new):

| Rule | Response when it applies |
|---|---|
| the policy is in `pending_review` or `approved` | **409** — *"a policy under review cannot be edited"* |
| the policy is active or was ever activated | **409** — *"Policy is immutable"* (the existing behaviour, unchanged) |
| the content is **unchanged** | 200; the approval is **preserved**; the status stays `approved` |
| the content **changed** and the policy was `approved` | 200; the approval is **invalidated**; the status becomes `draft`; `approved_revision_id` and `approved_at` are cleared |

**The response** — the existing `PolicyDetail`, extended with
`status`/`status_source`/`approved_revision` so the client sees the
invalidation it just caused without a second round-trip.

### 4.3 `POST /api/v1/policies/{policy_id}/submit` — submit for review

**Guard:** `SECURITY_ADMIN`.
**New.**

**The body:**

```json
{
  "change_reason": "Added the impossible-travel rule and raised the device weight"
}
```

**The body model:**

| Field | Type | Required | Server-owned? |
|---|---|---|---|
| `change_reason` | str | ✔ | no — the client supplies it |
| `current_revision_id` | UUID | ✘ | no — optional concurrency token |
| `content_hash` | — | — | **YES — rejected** |
| `validation_evidence` | — | — | **YES — rejected** |
| `revision_number` | — | — | **YES — rejected** |
| `submitted_by_user_id` | — | — | **YES — rejected** |
| `submitted_at` | — | — | **YES — rejected** |
| `comparison_baseline_policy_id` | — | — | **YES — rejected** |

**The response** — **201**:

```json
{
  "policy_id": "…",
  "status": "pending_review",
  "current_revision": {
    "id": "…",
    "revision_number": 1,
    "content_hash": "sha256:…",
    "change_reason": "…",
    "validation_evidence": { "valid": true, "problems": [], "resolved_config": { … } },
    "submitted_by_user_id": "…",
    "submitted_at": "…"
  }
}
```

**The failures:**

| Condition | Status | Body |
|---|---|---|
| the caller is not an Admin | **403** | *"Insufficient permissions"* |
| the policy does not exist | **404** | *"Policy not found"* |
| the policy is not in `draft` | **409** | *"Invalid lifecycle transition"* + the current state |
| the change reason is missing or whitespace-only | **422** | the field-level message |
| the policy is invalid | **422** | *"Policy is invalid"* + the problems list |
| a server-owned field was supplied | **422** | the offending field is **named** |
| the concurrent token does not match | **409** | *"Policy was modified by someone else"* |

### 4.4 `POST /api/v1/policies/{policy_id}/approve`

**Guard:** `SECURITY_MANAGER` — **and only the Manager.**
**New.**

**The body:**

```json
{
  "expected_revision_id": "…",
  "review_comment": "Reviewed against the detection rules; the thresholds are correct."
}
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `expected_revision_id` | UUID | **✔** | the revision the Manager believes they are reviewing |
| `review_comment` | str | ✘ | optional for an approval; **mandatory** for a request-changes |

**The body model** declares the server-owned fields explicitly, so they
are rejected by name: `reviewed_by_user_id`, `reviewed_at`, `decision`,
`revision_content_hash`, `content_hash`.

**The response** — **200**:

```json
{
  "policy_id": "…",
  "status": "approved",
  "approved_revision": {
    "id": "…",
    "revision_number": 1,
    "content_hash": "sha256:…"
  },
  "approved_at": "2026-12-08T01:20:00Z",
  "review": {
    "id": "…",
    "decision": "approved",
    "review_comment": "…",
    "reviewed_by_user_id": "…",
    "reviewed_at": "2026-12-08T01:20:00Z"
  }
}
```

**The failures:**

| Condition | Status |
|---|---|
| the caller is not a Manager (**including an Admin**) | **403** |
| the policy does not exist | **404** |
| the policy is not in `pending_review` | **409** — *"Invalid lifecycle transition"* |
| `expected_revision_id` is missing | **422** |
| `expected_revision_id` is a stale revision of this policy | **409** — *"the revision is stale"* |
| `expected_revision_id` belongs to **another** policy | **409** |
| `expected_revision_id` does not exist | **404** |
| **the reviewer is the author or the submitter** | **403** — *"a policy cannot be reviewed by the account that authored or submitted it"* |
| the revision already has a decision (concurrent Manager) | **409** — *"this revision has already been reviewed"* |

### 4.5 `POST /api/v1/policies/{policy_id}/request-changes`

**Guard:** `SECURITY_MANAGER`.
**New.**

**The body:**

```json
{
  "expected_revision_id": "…",
  "review_comment": "The weight on the device rule is too high; please reduce it to 0.2."
}
```

| Field | Type | Required |
|---|---|---|
| `expected_revision_id` | UUID | **✔** |
| `review_comment` | str | **✔ — and it must not be whitespace-only** |

**The whitespace rule is explicit** and is enforced in three places:

1. the Pydantic field has a validator that strips and rejects an empty
   result — the response is a **422**;
2. the route rejects it again with a **422** and a clear message;
3. the **database** enforces it — `chk_policy_reviews_change_reason`
   (`CHECK (btrim(review_comment) <> '')`).

**The response** — **200**, the same shape as the approval, with
`status: "changes_requested"`.

**The failures** are the same as §4.4, plus:

| Condition | Status |
|---|---|
| the comment is missing or whitespace-only | **422** |

### 4.6 `POST /api/v1/policies/{policy_id}/activate`

**Guard:** `SECURITY_ADMIN` — unchanged.
**Modified in place.** This is the route that closes **M14 F-09**.

**The body** — **new**, and it is what makes the activation safe:

```json
{
  "expected_revision_id": "…"
}
```

| Field | Type | Required |
|---|---|---|
| `expected_revision_id` | UUID | **✔** — the exact approved revision to activate |

**The response** — **200**:

```json
{
  "status": "activated",
  "version": "v2.0",
  "policy_id": "…",
  "activated_at": "2026-12-08T01:30:00Z",
  "activated_revision": {
    "id": "…",
    "revision_number": 2,
    "content_hash": "sha256:…"
  },
  "superseded_policy": {
    "id": "…",
    "version": "v1.0",
    "status": "superseded"
  },
  "comparison_baseline_changed": false
}
```

> The existing response was `{"status": "activated", "version": …}`.
> Those two keys are **preserved**; the others are added. An existing
> client that reads `status` and `version` still works.

**The failures:**

| Condition | Status | Notes |
|---|---|---|
| the caller is not an Admin | **403** | unchanged |
| the policy does not exist | **404** | unchanged |
| the policy is not in `approved` | **409** | *"Invalid lifecycle transition"* — **this is the F-09 closure** |
| `expected_revision_id` is missing | **422** | |
| `expected_revision_id` != the approved revision | **409** | stale |
| the revision is not the current one | **409** | stale |
| the revision belongs to another policy | **409** | |
| the revision has no `approved` review | **409** | |
| **the content hash does not match the current content** | **409** | *"the approved content no longer matches the policy"* |
| the policy is invalid right now | **422** | the problems list |

**The critical change.** Before M15, `activate_policy` activated
whatever the policy currently held. After M15, it activates **only** the
revision a Manager approved, and only if the policy's content still
matches that revision byte-for-byte. The legacy direct-activation path
is **closed**.

> **The legacy path is not silently removed — it is *replaced*.** The
> route, the method, the guard and the two response keys are the same.
> What changed is the **precondition**: an activation now requires an
> approval. The M14 F-09 finding is closed by this change, and the
> M14-R1 report's deferred item is now discharged.

### 4.7 `GET /api/v1/policies/{policy_id}/revisions` and `/reviews`

Described in §3.3 and §3.4. Both are read-only and both return **404**
for an unknown policy — they are scoped to the policy in the path, so a
revision id from another policy is never reachable through them.

---

## 5. The complete request/response schemas

### 5.1 The new request models

```python
class PolicySubmitRequest(BaseModel):
    """Body of ``POST /api/v1/policies/{policy_id}/submit``."""

    model_config = ConfigDict(extra="forbid")

    change_reason: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="Why the content changed. Required, and must not be whitespace-only.",
    )
    # Server-owned: rejected by name if supplied.
    content_hash: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")
    validation_evidence: Optional[dict] = Field(default=None, description="Server-managed. Must not be provided.")
    revision_number: Optional[int] = Field(default=None, description="Server-managed. Must not be provided.")
    submitted_by_user_id: Optional[UUID] = Field(default=None, description="Server-managed. Must not be provided.")
    submitted_at: Optional[datetime] = Field(default=None, description="Server-managed. Must not be provided.")
    comparison_baseline_policy_id: Optional[UUID] = Field(default=None, description="Server-managed. Must not be provided.")
```

```python
class PolicyReviewRequest(BaseModel):
    """Body of the approve / request-changes routes."""

    model_config = ConfigDict(extra="forbid")

    expected_revision_id: UUID = Field(
        ..., description="The revision the reviewer read. The server refuses a stale one."
    )
    review_comment: Optional[str] = Field(
        default=None, max_length=4000,
        description="Required for a request-changes; must not be whitespace-only.",
    )
    # Server-owned: rejected by name if supplied.
    reviewed_by_user_id: Optional[UUID] = Field(default=None, description="Server-managed. Must not be provided.")
    reviewed_at: Optional[datetime] = Field(default=None, description="Server-managed. Must not be provided.")
    decision: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")
    revision_content_hash: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")
```

```python
class PolicyActivateRequest(BaseModel):
    """Body of ``POST /api/v1/policies/{policy_id}/activate``."""

    model_config = ConfigDict(extra="forbid")

    expected_revision_id: UUID = Field(
        ..., description="The exact approved revision to activate."
    )
    # Server-owned: rejected by name if supplied.
    status: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")
    is_active: Optional[bool] = Field(default=None, description="Server-managed. Must not be provided.")
    activated_at: Optional[datetime] = Field(default=None, description="Server-managed. Must not be provided.")
    approved_revision_id: Optional[UUID] = Field(default=None, description="Server-managed. Must not be provided.")
    content_hash: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")
```

### 5.2 The extended `SERVER_OWNED_POLICY_FIELDS`

```python
SERVER_OWNED_POLICY_FIELDS = frozenset({
    # the existing six
    "is_active", "created_by", "created_at",
    "updated_at", "activated_at", "deactivated_at",
    # the M15 governance fields
    "status", "status_source", "current_revision_id",
    "approved_revision_id", "approved_at", "superseded_at",
})
```

**And the review-specific set:**

```python
SERVER_OWNED_REVIEW_FIELDS = frozenset({
    "reviewed_by_user_id", "reviewed_at", "decision",
    "revision_content_hash", "content_hash",
})
```

> **Why the fields are declared rather than left to `extra="forbid"`.**
> The existing code explains it (`app/detection.py:1321-1340`): *"the
> request schemas declare those fields (instead of leaving them to
> ``extra="forbid"``) precisely so the client gets a 400 that NAMES the
> offending field rather than a generic 422 about an unexpected key."*
> M15 follows the same technique.

### 5.3 The extended response models

```python
class RevisionSummary(BaseModel):
    id: UUID
    revision_number: int
    content_hash: str
    change_reason: str
    submitted_by_user_id: UUID
    submitted_at: datetime
    is_current: bool = False
    is_approved: bool = False
    eligible_for_activation: bool = False
    ineligible_reason: Optional[str] = None
    decision: Optional[str] = None
    reviewed_by_user_id: Optional[UUID] = None
    reviewed_at: Optional[datetime] = None


class ReviewRecord(BaseModel):
    id: UUID
    revision_id: UUID
    revision_number: int
    decision: str
    review_comment: Optional[str] = None
    reviewed_by_user_id: UUID
    reviewed_at: datetime
    revision_content_hash: str
    eligible_for_activation: bool = False
    ineligible_reason: Optional[str] = None


class PolicyDetail(BaseModel):
    # … the existing twelve fields, unchanged …
    status: str = "draft"
    status_source: str = "lifecycle"
    current_revision: Optional[RevisionSummary] = None
    approved_revision: Optional[RevisionSummary] = None
    approved_at: Optional[datetime] = None
    superseded_at: Optional[datetime] = None
    comparison_baseline: Optional[dict] = None
```

**The existing `PolicyDetail` fields keep their names, types and
meaning.** The new fields have **defaults**, so a response that omits
them is still valid — which keeps the existing frontend tests working.

---

### 5.4 The provenance and approval-state fields — BINDING (B-06)

> **Leader decision B-06 is binding.** The provenance is **read-only**
> and exposed, and it **distinguishes origin from approval state**.

**Two different questions, two different fields.**

| The question | The field | The values |
|---|---|---|
| *"Where did this policy come from?"* | `status_source` | `lifecycle`, `legacy_active`, `bootstrap` |
| *"Where is it in the lifecycle?"* | `status` | the six lifecycle states |
| *"Has a human actually approved it?"* | `approval_state` | see the table below |

**`status_source` — the origin.** Read-only. The only two writers are the
**bootstrap script** and the **migration** — never an API request.

```python
class PolicyStatusSource(str, Enum):
    lifecycle   = "lifecycle"     # created through the M15 API
    legacy_active = "legacy_active"  # was in force before the governance workflow
    bootstrap   = "bootstrap"     # installed by the bootstrap
```

**`approval_state` — the approval.** Derived from the **review history**,
**never** from `status`.

```python
class PolicyApprovalState(str, Enum):
    never_reviewed      = "never_reviewed"        # no policy_reviews row exists
    pending             = "pending"               # a revision awaits a decision
    approved            = "approved"              # a live, valid approval
    changes_requested   = "changes_requested"     # the last decision was "request changes"
    approval_invalidated = "approval_invalidated" # an approval exists but is not eligible
```

**The response shape:**

```json
{
  "id": "…",
  "name": "…",
  "status": "active",
  "status_source": "bootstrap",
  "approval_state": "never_reviewed",
  "approved": false,
  "is_active": true,
  "comparison_baseline_changed": false
}
```

> **The distinction B-06 requires.** A `bootstrap` policy has
> `status = "active"` — it is in force — but its `approval_state` is
> `never_reviewed`, because no `policy_reviews` row exists for it. **The
> API never reports such a policy as "approved".** The approval state is
> computed from the review history, not from `status`.

**`status_source` is in `SERVER_OWNED_POLICY_FIELDS`** — a client that
supplies it gets a **named 422**. The exemption can therefore never be
minted by an ordinary API caller (B-02).

**`comparison_baseline_changed`** — exposed per B-01. It is `true` when
the revision's recorded comparison baseline differs from the current
active policy. It is **informational**: it never blocks anything.

## 6. The error catalogue

### 6.1 The error bodies

**A single problem:**

```json
{ "detail": "Policy not found" }
```

**Multiple problems** — the existing shape
(`app/detection.py:1521-1530`):

```json
{
  "detail": {
    "message": "Policy is invalid",
    "problems": [
      "rule unusual_hour: unknown feature 'hour'",
      "config: weights must sum to 1.0"
    ]
  }
}
```

### 6.2 The full catalogue

| Status | `detail` | When |
|---|---|---|
| 401 | `"Not authenticated"` | no valid session |
| 403 | `"Insufficient permissions"` | the role is not permitted |
| 403 | `"a policy cannot be reviewed by the account that authored or submitted it"` | the self-approval restriction |
| 404 | `"Policy not found"` | an unknown policy |
| 404 | `"Revision not found"` | an unknown revision |
| 409 | `{"message": "Invalid lifecycle transition", "problems": ["cannot go from 'draft' to 'active'"]}` | an unsupported transition |
| 409 | `{"message": "Policy is immutable", "problems": ["…"]}` | an edit of an active or activated policy |
| 409 | `{"message": "Policy was modified by someone else", "problems": ["…"]}` | the optimistic token |
| 409 | `{"message": "The revision is stale", "problems": ["expected_revision_id is not the current revision"]}` | a stale revision |
| 409 | `{"message": "The approved content no longer matches the policy", "problems": ["…"]}` | the hash mismatch |
| 409 | `{"message": "This revision has already been reviewed", "problems": ["…"]}` | a second decision |
| 409 | `{"message": "Policy version already exists", "problems": ["…"]}` | a duplicate version (the existing behaviour) |
| 422 | `{"message": "Policy is invalid", "problems": [...]}` | an invalid policy on a **new** M15 body |
| 400 | `{"message": "Policy is invalid", "problems": [...]}` | an invalid policy on the **existing** create/edit bodies *(legacy, preserved — B-05)* |
| 422 | the Pydantic field error | a missing/whitespace-only reason, a missing `expected_revision_id` |
| 422 | `{"message": "Policy is invalid", "problems": ["status is managed by the server and cannot be set by the client"]}` | a server-owned field |

---

## 7. The audit payload

Every successful governance mutation writes an audit record through the
**existing** `_audit(...)` helper (`app/iam.py:49-74`).

| The audit field | The value |
|---|---|
| `actor_id` | `ctx.user.id` |
| `actor_type` | `"user"` |
| `action` | `policy.create` / `policy.edit` / `policy.submit` / `policy.approve` / `policy.request_changes` / `policy.activate` / `policy.supersede` |
| `resource` | `"policy"` |
| `resource_id` | the policy id |
| `before_state` | `{"status": …, "is_active": …, "approved_revision_id": …}` |
| `after_state` | the same three keys, after the transition |
| `change_reason` | the change reason or the review comment |
| `ip_address`, `user_agent` | from the request |

**The additional M15-specific evidence** — the revision id, the policy
version and the content hash — is recorded in the **authoritative**
Detection context (the `policy_revisions` and `policy_reviews` rows) and
in the `after_state`/`before_state` payload where it applies. The Core
`audit_logs` row is the cross-context copy, and its atomicity limit is
documented in `02-state-machine-and-rbac.md` §4.5.

---

## 8. The endpoint-to-test traceability

| Endpoint | Tests |
|---|---|
| `GET /policies` | POL-01, POL-05 |
| `GET /policies/{id}` | POL-01, POL-05 |
| `POST /policies` | POL-01, POL-11 |
| `PUT /policies/{id}` | POL-12, POL-19, POL-20 |
| `POST /policies/{id}/submit` | POL-13, POL-14 |
| `POST /policies/{id}/approve` | POL-15, POL-16, POL-03, POL-04 |
| `POST /policies/{id}/request-changes` | POL-17, POL-03, POL-04 |
| `POST /policies/{id}/activate` | POL-06, POL-07, POL-08, POL-09 |
| `GET /policies/{id}/revisions` | POL-05, POL-20 |
| `GET /policies/{id}/reviews` | POL-05, POL-15, POL-17 |
