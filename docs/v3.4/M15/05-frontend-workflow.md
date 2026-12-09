# M15 — 05 — Frontend Workflow

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Date:** 2026-12-08
> **Phase:** **DESIGN** — written before any source modification
> **Status:** proposed for the Project Leader's approval; the gate (`00-baseline-and-scope.md` §1) is still closed
>
> **This document defines the frontend behaviour. It does not implement it.**

---

## 1. The design constraints, restated

| Constraint | Source |
|---|---|
| **Preserve the centralized authorization design** | the M15 task §13 — `frontend/src/app/router/policy.ts` |
| **Reuse existing components and design conventions** | the M15 task §13 — no redesign, no unrelated dashboard |
| **All frontend controls reflect the authoritative backend state** | the M15 task §13 |
| **Do not optimistically display approval or activation as complete** | the M15 task §13 |
| **Refresh policy state after successful transitions and stale-revision conflicts** | the M15 task §13 |
| **Manager must not see create, edit or activate controls** | the M15 task §13 |
| **SOC must remain read-only** | the M15 task §13 |
| **Admin must not see Manager review controls** | the M15 task §13 |

---

## 2. What exists today

### 2.1 The files

| File | Current role |
|---|---|
| `frontend/src/app/router/policy.ts` | the **one** authorization table: `SECTIONS`, `ALERT_MUTATION_ROLES`, `POLICY_MUTATION_ROLES`, `PRIVILEGED_ROLES`, `roleGrantConflict`, `canWritePolicies`, `canMutateAlerts` |
| `frontend/src/lib/api/endpoints.ts:53-57` | `policies.list`, `policies.detail`, `policies.activate` |
| `frontend/src/lib/api/policies.api.ts` | `fetchPolicies`, `fetchPolicy`, `createPolicy`, `updatePolicy`, `activatePolicy` |
| `frontend/src/types/api.ts:538-568` | `PolicySummary`, `PolicyDetail` |
| `frontend/src/features/policies/pages/PolicyListPage.tsx` | the list, the search, the lifecycle filter, the cards |
| `frontend/src/features/policies/pages/PolicyDetailPage.tsx` | the detail, the activation control, the frozen banner |
| `frontend/src/features/policies/components/PolicyEditor.tsx` | the editor, with the M14 `readOnly` / `readOnlyNote` props |
| `frontend/src/features/policies/policyValidation.ts` | the frontend usability validator |

### 2.2 The current lifecycle model

The list derives the lifecycle from **two** summary fields
(`PolicyListPage.tsx:62-66`):

```ts
function lifecycleOf(policy: PolicySummary): PolicyLifecycle {
  if (policy.is_active) return 'active'
  if (policy.activated_at) return 'frozen'
  return 'draft'
}
```

**M15 replaces this with the server's authoritative `status`.** The
derived function becomes a *display* concern only — the **decision** of
what is editable must come from the server.

> **Why the derivation must go.** The M14 lifecycle has three states
> because the M14 model has three. M15 has **six**, and they are not
> derivable from `is_active` and `activated_at`: a policy in
> `pending_review` and a policy in `approved` both have
> `is_active = false` and `activated_at = null` — the old function would
> call both "draft" and would offer the **editor** to a policy that is
> frozen under review. **The frontend must not compute the lifecycle.**

### 2.3 The current activation control

`PolicyDetailPage.tsx:148-152`:

```ts
const activatable =
  mayWrite && !policy.is_active && policy.activated_at === null
```

> **M15 changes this to `mayActivate && policy.status === 'approved'`.**
> The old rule would offer activation for a policy that was never
> approved — exactly the F-09 path M15 closes. The frontend must not
> offer a control the server would refuse with a 409.

---

## 3. The new frontend surface

### 3.1 The endpoint table

`frontend/src/lib/api/endpoints.ts` — the `policies` block is extended:

```ts
policies: {
  list: '/policies',
  detail: (policyId: string) => `/policies/${policyId}`,
  activate: (policyId: string) => `/policies/${policyId}/activate`,
  submit: (policyId: string) => `/policies/${policyId}/submit`,
  approve: (policyId: string) => `/policies/${policyId}/approve`,
  requestChanges: (policyId: string) => `/policies/${policyId}/request-changes`,
  revisions: (policyId: string) => `/policies/${policyId}/revisions`,
  reviews: (policyId: string) => `/policies/${policyId}/reviews`,
},
```

**The existing three entries are unchanged** — the prefix and the paths
are the same as the backend's.

### 3.2 The API client

`frontend/src/lib/api/policies.api.ts` — five new functions:

```ts
export async function submitPolicy(
  policyId: string,
  payload: PolicySubmitRequest,
): Promise<PolicySubmitResponse> { … }

export async function approvePolicy(
  policyId: string,
  payload: PolicyReviewRequest,
): Promise<PolicyReviewResponse> { … }

export async function requestPolicyChanges(
  policyId: string,
  payload: PolicyReviewRequest,
): Promise<PolicyReviewResponse> { … }

export async function fetchPolicyRevisions(
  policyId: string,
): Promise<PolicyRevisionsResponse> { … }

export async function fetchPolicyReviews(
  policyId: string,
): Promise<PolicyReviewsResponse> { … }
```

**`activatePolicy` changes its signature** — it now takes the body:

```ts
export async function activatePolicy(
  policyId: string,
  payload: PolicyActivateRequest,
): Promise<PolicyActivateResponse> { … }
```

> **This is a breaking change to the client function** — the existing
> call site is updated in the same change. It is **not** a breaking
> change to the HTTP contract: the route, the method and the guard are
> unchanged, and the two existing response keys are preserved
> (`04-api-contract.md` §4.6).

### 3.3 The types

`frontend/src/types/api.ts`:

```ts
export type PolicyStatus =
  | 'draft'
  | 'pending_review'
  | 'changes_requested'
  | 'approved'
  | 'active'
  | 'superseded'

export type PolicyStatusSource = 'lifecycle' | 'legacy_active' | 'bootstrap'

/**
 * The approval state — derived from the REVIEW HISTORY, never from
 * `status`.  A bootstrap or legacy policy is 'active' but was NEVER
 * reviewed, and the UI must not present it as human-approved.
 * (Leader decision B-06 / B-08.)
 */
export type PolicyApprovalState =
  | 'never_reviewed'
  | 'pending'
  | 'approved'
  | 'changes_requested'
  | 'approval_invalidated'

export interface PolicySummary {
  // … the existing eight fields, unchanged …
  status: PolicyStatus
  status_source: PolicyStatusSource
  approval_state: PolicyApprovalState
  revision_number: number
  review_state: 'none' | 'pending' | 'approved' | 'changes_requested'
  approved: boolean
  pending_review: boolean
}

export interface PolicyDetail {
  // … the existing twelve fields, unchanged …
  status: PolicyStatus
  status_source: PolicyStatusSource
  approval_state: PolicyApprovalState
  current_revision: RevisionSummary | null
  approved_revision: RevisionSummary | null
  approved_at: string | null
  superseded_at: string | null
  comparison_baseline: ComparisonBaseline | null
}
```

**The existing fields keep their names, types and meaning.** The new
fields are added, so the existing fixtures
(`frontend/src/test/fixtures.ts`) need the new keys — and the M14
fixture change is a **test-fixture** change, not a contract break.

### 3.4 The authorization helpers

`frontend/src/app/router/policy.ts` — the module gains two helpers
**next to the existing ones**, so the one-table discipline holds:

```ts
/** The roles that may approve or request changes to a pending revision. */
export const POLICY_REVIEW_ROLES: UserRole[] = [UserRole.SECURITY_MANAGER]

/** The roles that may activate an approved policy. */
export const POLICY_ACTIVATION_ROLES: UserRole[] = [UserRole.SECURITY_ADMIN]

export function canReviewPolicies(roles: UserRole[]): boolean {
  return POLICY_REVIEW_ROLES.some((role) => roles.includes(role))
}

export function canActivatePolicies(roles: UserRole[]): boolean {
  return POLICY_ACTIVATION_ROLES.some((role) => roles.includes(role))
}
```

**`canWritePolicies` is unchanged** — it keeps its name, its meaning
(`SECURITY_ADMIN`) and its callers. The M14 tests that assert on it keep
passing.

> **The new helpers are in `policy.ts`, not in a component.** The M14
> module's own comment states the rule: *"one table is the only place a
> second copy could appear."* A helper inside `PolicyDetailPage.tsx`
> would be exactly that second copy.

---

## 4. The screens

### 4.1 The policy list — `PolicyListPage.tsx`

**What is added:**

| Addition | Detail |
|---|---|
| **the status badge** | the six states, each with its own label and tone |
| **the status filter** | the existing `lifecycle` filter becomes a `status` filter over the six states |
| **the Manager's pending-review filter** | the Manager's default view is filtered to `pending_review` |
| **the provenance badge** | a `legacy_active` or `bootstrap` policy is visibly marked |
| **the Submit control** | on a `draft` policy, for the Admin |
| **the revision number** | shown on the card |

**The status badge** — the existing `Badge` component, the existing
tone vocabulary (`success` / `warning` / `neutral` / `info`):

| `status` | Vietnamese label | Tone |
|---|---|---|
| `draft` | `BẢN NHÁP` | `neutral` |
| `pending_review` | `CHỜ DUYỆT` | `info` |
| `changes_requested` | `CẦN CHỈNH SỬA` | `warning` |
| `approved` | `ĐÃ DUYỆT` | `success` |
| `active` | `ĐANG ÁP DỤNG` | `success` |
| `superseded` | `ĐÃ BỊ THAY THẾ` | `neutral` |

**The provenance badge** — a second, smaller badge:

| `status_source` | Label | Meaning shown to the user |
|---|---|---|
| `lifecycle` | *(no badge)* | the state was reached normally |
| `legacy_active` | `KẾ THỪA` | this policy was in force before the governance workflow existed — **it was never reviewed** |
| `bootstrap` | `KHỞI TẠO` | this policy was installed by the bootstrap — **it was never reviewed** |

> **The provenance label is the visible expression of the "must not
> pretend to have been approved by a human Manager" requirement.** A
> policy that is `active` because it was seeded must not look identical
> to a policy that is `active` because a Manager approved it and an
> Admin activated it.

**The Manager's filter.** The Manager's list defaults to
`pending_review` and offers the other states as filters. The SOC sees
everything with no lifecycle control, exactly as today.

**The filter is client-side.** The list already fetches the whole array
(`PolicyListPage.tsx:82-85`) and already filters client-side by design
(*"It does not filter on the server"*, the file's own header comment).
M15 extends that filter to the six states; it does **not** add a query
parameter to the listing route.

### 4.2 The policy detail — `PolicyDetailPage.tsx`

**What is added:**

| Addition | Detail |
|---|---|
| **the status badge** | the same six-state vocabulary |
| **the provenance badge** | the same |
| **the Submit control** | the Admin, on a `draft` |
| **the Approve / Request-changes controls** | the Manager, on a `pending_review` |
| **the Activate control** | the Admin, on an `approved` policy |
| **the revision history panel** | the list of revisions with their decisions |
| **the review history panel** | the list of reviews with their comments |
| **the comparison panel** | the diff against the comparison baseline |

**What changes:**

| Change | From | To |
|---|---|---|
| the activation condition | `mayWrite && !policy.is_active && policy.activated_at === null` | `canActivatePolicies(roles) && policy.status === 'approved'` |
| the editable condition | `!frozen` | `canWritePolicies(roles) && (policy.status === 'draft' \|\| policy.status === 'changes_requested')` |
| the lifecycle badge | derived from `is_active`/`activated_at` | `policy.status` |

**The read-only mode** — the M14 `readOnlyNote` mechanism is reused
**as it is**:

```tsx
<PolicyEditor
  policy={policy}
  readOnly={!editable}
  readOnlyNote={…}
/>
```

The note text is **role- and state-aware**, and it stays in Vietnamese,
matching the existing convention
(`PolicyDetailPage.tsx:257-262`):

| Situation | The note |
|---|---|
| the caller is not an Admin | *"Chế độ chỉ đọc — bạn không có quyền sửa chính sách. Việc tạo, sửa và kích hoạt chính sách thuộc về Security Admin."* — **unchanged** |
| the caller is the Manager | *"Chế độ chỉ đọc — vai trò của bạn là duyệt chính sách, không sửa. Chỉ Security Admin được sửa và kích hoạt chính sách."* |
| the policy is under review | *"Chính sách đang chờ duyệt nên bị đóng băng cho tới khi có quyết định."* |
| the policy is approved | *"Chính sách đã được duyệt nên bị đóng băng. Nếu cần thay đổi nội dung, hãy sửa để hủy phê duyệt và gửi duyệt lại."* |
| the policy is active | the existing frozen banner — **unchanged** |

> **A read-only reason is always given.** The user is never left with a
> disabled editor and no explanation.

### 4.2a The provenance badge — BINDING (B-08)

> **Leader decision B-08 is binding.** The policy UI must display
> **accurate** bootstrap, legacy and reviewed provenance, and must
> **never** present a bootstrap or migrated policy as human-approved
> without actual evidence.

**The rule that drives the badge.** The UI reads the approval state from
`approval_state` — which the server derives from the **review history** —
**not** from `status`. A policy that is `active` because it was seeded
must show *"KHỞI TẠO"*, **not** *"ĐÃ DUYỆT"*.

**The badge matrix.**

| `status_source` | `approval_state` | The badge | The tooltip |
|---|---|---|---|
| `lifecycle` | `approved` | **"ĐÃ DUYỆT"** | reviewed by a Manager and activated |
| `lifecycle` | `pending` | **"CHỜ DUYỆT"** | a revision is awaiting a decision |
| `lifecycle` | `changes_requested` | **"CẦN SỬA"** | the reviewer asked for changes |
| `lifecycle` | `never_reviewed` | **"NHÁP"** | not yet submitted |
| `lifecycle` | `approval_invalidated` | **"DUYỆT ĐÃ HỦY"** | an approval exists but the content changed |
| `legacy_active` | any | **"KẾ THỪA"** | was in force before the governance workflow — **never reviewed** |
| `bootstrap` | any | **"KHỞI TẠO"** | installed by the bootstrap — **never reviewed** |

**The invariant to test.** A policy whose `status_source` is `bootstrap`
or `legacy_active` must **never** render the *"ĐÃ DUYỆT"* badge — and
must never render the *"ĐÃ DUYỆT"* badge based on `status === 'active'`
alone.

**Where it appears.** The list card (`PolicyListPage.tsx`) and the detail
header (`PolicyDetailPage.tsx`). The badge is **read-only** — it carries
no action.

**The frontend does not compute the badge from the status.** It reads
`status_source` and `approval_state` from the server and maps them
through the table. The frontend never infers an approval from `status`.

---

### 4.3 The Manager's review panel — a new component

**`frontend/src/features/policies/components/PolicyReviewPanel.tsx`**

**Shown only to a Manager on a `pending_review` policy.**

| Element | Behaviour |
|---|---|
| the revision under review | the version, the change reason, the submitter, the submitted-at, the content hash |
| **Approve** | opens a confirm; an **optional** comment field |
| **Request changes** | opens a confirm; a **mandatory** comment field |
| the validation | the comment must not be whitespace-only — the button stays disabled and the field shows the error |

**The comment field is mandatory for request-changes and the UI says so**
before the request is sent — the server enforces it too, but the UI
should not let the user discover it by failing.

### 4.4 The revision history panel — a new component

**`frontend/src/features/policies/components/PolicyRevisionHistory.tsx`**

| Column | Content |
|---|---|
| the revision number | `REV 1`, `REV 2`, … |
| the state | a badge: *"hiện hành"* (current), *"đã duyệt"*, *"cần chỉnh sửa"*, *"lịch sử"* |
| the change reason | the submitter's statement |
| the submitter / the timestamp | who and when |
| the content hash | the short hash — it is the evidence of *what* was approved |
| the decision | the review decision, if any |
| the eligibility | *"đủ điều kiện kích hoạt"* or the reason it is not |

**The panel is read-only for every role.** It is evidence, not a control.

### 4.5 The review history panel — a new component

**`frontend/src/features/policies/components/PolicyReviewHistory.tsx`**

| Column | Content |
|---|---|
| the decision | `approved` / `changes_requested` |
| the reviewer | the reviewer id |
| the timestamp | when |
| the comment | the reviewer's comment |
| the reviewed hash | the hash of the content that was reviewed |
| the eligibility | whether it is still eligible for activation |

**The panel is read-only for every role**, and it **shows the
ineligibility** — an approval that was invalidated by a later edit stays
visible with the reason it is no longer eligible. **Nothing is hidden.**

### 4.6 The comparison panel — a new component

**`frontend/src/features/policies/components/PolicyComparison.tsx`**

The diff between the proposed revision and the relevant active policy.

| Element | Behaviour |
|---|---|
| the baseline | which policy it is compared against — the one active when the revision was submitted |
| the baseline-changed flag | when the active policy changed under the revision, the panel says so **explicitly** |
| the diff | field-by-field for `name` / `description` / `config`, rule-by-rule for `rules` — added, removed, changed |
| the re-review note | when the baseline changed, the panel states that the revision was approved against the **previous** baseline |

> **The panel shows the difference; it does not decide whether a
> re-review is required.** The mandatory-re-review question is a
> **business decision** (`01-policy-business-rules.md` §10 / the M15
> open items) and M15 must not add that requirement on its own. The
> panel therefore says *"the active policy changed after this revision
> was approved"* — a **fact** — and not *"you must re-review this"*.

**The diff is deterministic.** The same canonical serialization the
server hashes is used for the comparison, so the panel's diff and the
server's hash comparison always agree.

---

## 5. The workflows

### 5.1 The Admin's workflow

```
  create  →  draft
              │
              │  edit (any number of times)
              ▼
            draft
              │
              │  "Gửi duyệt" + a change reason
              ▼
        pending_review        ← frozen; the Admin waits
              │
              │  the Manager approves
              ▼
          approved
              │
              │  "Kích hoạt" (the Admin)
              ▼
            active
              │
              │  another policy is activated
              ▼
         superseded
```

**The invalidation branch:**

```
          approved
              │
              │  the Admin edits the content
              ▼
            draft          ← the approval is cleared; a new review is required
```

### 5.2 The Manager's workflow

```
  open /policies  →  the list, filtered to "CHỜ DUYỆT"
              │
              │  open a policy
              ▼
  read the revision under review
              │
      ┌───────┴───────┐
      ▼               ▼
  "Duyệt"      "Yêu cầu chỉnh sửa"  (+ a mandatory comment)
      │               │
      ▼               ▼
  approved    changes_requested
                    │
                    │  the Admin edits
                    ▼
                  draft
```

**The Manager sees no Create, no Edit and no Activate control.** The
policy editor is in read-only mode with the Manager-specific note.

### 5.3 The SOC's workflow

```
  open /policies  →  the list, read-only
  open a policy    →  the detail, read-only
                      the revision history, read-only
                      the review history, read-only
                      the comparison, read-only
```

**No mutation control of any kind.** The SOC's only change is that it
can now *read* the review history — which the M15 task explicitly
requires.

### 5.4 The `USER`'s workflow

The `USER` cannot reach the policy screens at all — the route guard
(`policy.ts::SECTIONS`) excludes it, and the backend answers **403**.
**M15 changes nothing here.**

---

## 6. The interaction details

### 6.1 The mandatory fields

| Field | Where | Behaviour |
|---|---|---|
| the change reason | the Submit dialog | **mandatory**; the button is disabled until the field is non-whitespace |
| the review comment | the Request-changes dialog | **mandatory**; the button is disabled until the field is non-whitespace |
| the review comment | the Approve dialog | optional |
| the `expected_revision_id` | every review / activation request | **taken from the loaded policy**, never typed by the user |

**The whitespace rule, in the UI.** The check is
`value.trim().length > 0` — the same rule the server applies. The UI
**disables the button** and shows the message; the server **rejects**
the request. Two layers, and the UI layer is a convenience, not the
enforcement.

### 6.2 The refresh after a successful transition

**The rule.** After **every** successful governance mutation, the
affected queries are invalidated:

```ts
await queryClient.invalidateQueries({ queryKey: ['policies'] })
await queryClient.invalidateQueries({ queryKey: ['policy', policyId] })
await queryClient.invalidateQueries({ queryKey: ['policy-revisions', policyId] })
await queryClient.invalidateQueries({ queryKey: ['policy-reviews', policyId] })
```

**The existing pattern is reused.** `PolicyDetailPage.tsx:95-100`
already invalidates `['policies']` after an activation; M15 extends it
to the detail, the revisions and the reviews.

> **The state is never patched locally.** The response is used to show
> the outcome, but the **displayed status** comes from the re-fetched
> policy. A local `setPolicy({...policy, status: 'approved'})` would
> display a state the server might not have accepted.

### 6.3 The stale-revision conflict

**The detection.** The API client returns the error; the error carries
the status code. The M15 code checks for **409** and reads the
`detail.message`.

**What the user sees:**

| The message | The screen does |
|---|---|
| *"The revision is stale"* | a toast/alert: *"Chính sách đã thay đổi kể từ lúc bạn mở nó. Hãy tải lại rồi thử lại."* — then it **re-fetches** the policy, the revisions and the reviews |
| *"The approved content no longer matches the policy"* | *"Nội dung đã thay đổi sau khi được duyệt. Phê duyệt cũ không còn hiệu lực."* — then re-fetch |
| *"Invalid lifecycle transition"* | *"Trạng thái chính sách đã thay đổi (…→…). Hãy tải lại."* — then re-fetch |
| *"a policy cannot be reviewed by the account that authored or submitted it"* | *"Bạn không thể duyệt chính sách do chính mình tạo hoặc gửi duyệt."* — **no** re-fetch needed |

> **The re-fetch is mandatory on a 409.** The whole point of a stale
> revision is that the client's copy is out of date. The correct next
> action depends on the **new** state — the policy may have gone back
> to `draft`, in which case the Manager simply waits for a new
> submission. **The frontend must not retry the request**: a blind retry
> of a stale approval would either fail again or, worse, approve
> something the Manager never read.

### 6.4 No optimistic approval or activation

| Interaction | The rule |
|---|---|
| the Approve button | the dialog closes on click, the button enters `busy`, and **nothing** changes on the screen until the server answers |
| the Activate button | the same — the existing `busy={activateMutation.isPending}` pattern is reused (`PolicyDetailPage.tsx:248`) |
| the Submit button | the same |
| on success | the queries are invalidated and the screen shows the **new** server state |
| on failure | the error is shown; the screen shows the **unchanged** server state |

> **The consequence.** There is a brief moment where the user clicked
> "Approve" and the badge still says "CHỜ DUYỆT". That is **correct** —
> the server has not confirmed the approval yet, and showing "ĐÃ DUYỆT"
> before the server said so would be a lie.

### 6.5 The `expected_revision_id` — where it comes from

| Request | The value |
|---|---|
| approve / request-changes | `policy.current_revision.id` — the revision the screen loaded |
| activate | `policy.approved_revision.id` — the approved revision the screen loaded |

**The user never types it.** It is a concurrency token, exactly like
`expected_updated_at` — and the existing code's comment about it
applies verbatim: *"The value must stay a STRING — the backend compares
microsecond-precision instants and a `Date` round-trip would trigger
spurious conflicts."* The revision id is a UUID, so there is no
precision issue, but the value is still carried as a string.

---

## 7. The accessibility and the conventions

| Aspect | The rule |
|---|---|
| the status badge | the existing `Badge` component, the existing tone vocabulary |
| the buttons | the existing `Button` component, the existing `busy` prop |
| the dialogs | the existing confirm-dialog pattern (`PolicyDetailPage.tsx:243-251`) |
| the form fields | the existing `Input` component, with a `label` and an `id` |
| the error surfaces | the existing `ErrorState` component and `toApiError(...).userMessage` (`PolicyDetailPage.tsx:218-222`) |
| the empty states | the existing `EmptyState` component |
| the language | **Vietnamese**, matching every existing string in these files |
| the keyboard | the existing focus and dialog behaviour is reused; the new panels are plain sections, not new interaction primitives |

> **No new shared component is introduced.** The three new panels use
> the existing `Badge`, `Button`, `Input` and `Card`-style markup that
> the policy screens already use. That is what *"reuse existing
> components and design conventions"* means in practice.

---

## 8. The frontend test plan

The M15 task requires: *"Role and state action matrix, Manager review
controls, SOC read-only screens, Admin activation availability,
Validation errors, Stale revision handling, Review history."*

| # | Test | What it asserts |
|---|---|---|
| F1 | **the role/action matrix** | for each of the four roles and each of the six states, the exact set of controls that is rendered — a table-driven test, one assertion per cell |
| F2 | **the Manager's review controls** | on a `pending_review` policy, the Manager sees Approve and Request-changes; the Admin does **not**; the SOC does **not** |
| F3 | **the SOC is read-only** | the SOC sees no Create, no Edit, no Submit, no Approve, no Request-changes, no Activate — on every state |
| F4 | **the Admin's activation availability** | the Activate control appears **only** on an `approved` policy — and on no other state, including `draft` and `active` |
| F5 | **the validation errors** | the Submit button is disabled without a reason; the Request-changes button is disabled without a comment; a whitespace-only value does not enable it |
| F6 | **the stale-revision handling** | a 409 shows the stale message and triggers a re-fetch; **no** optimistic state change is displayed |
| F7 | **the review history** | the history renders the decision, the reviewer, the timestamp, the comment and the eligibility |
| F8 | **the revision history** | the revisions render in descending order with their decisions |
| F9 | **the comparison panel** | the baseline is named; a changed baseline is flagged; the diff lists the changed rules |
| F10 | **the provenance badge** | a `legacy_active` and a `bootstrap` policy are visibly distinguished from a lifecycle-approved one |
| F11 | **the Manager's pending-review filter** | the Manager's default list is filtered to `pending_review` |
| F12 | **no optimistic approval** | the badge does **not** change to "ĐÃ DUYỆT" before the server's response |

> **The frontend tests are run against the existing harness.**
> `frontend/src/test/renderApp.tsx` and `frontend/src/test/fixtures.ts`
> are the M14-modified files; M15 extends the fixtures with the new
> fields and adds the new cases. The existing 295 frontend tests must
> keep passing — M15 does not weaken any of them.

---

## 9. What M15 does not change in the frontend

| Item | Why |
|---|---|
| the route table, the sections, the guard | the M14 design is preserved; only the **policy** section's contents grow |
| the alerts screens | M16's scope |
| the admin screens | M14's scope |
| the manager screens | M16's scope |
| the shared components | reused, not modified |
| the navigation | the policy entry already exists for the three roles |
| the design tokens, the layout, the typography | *"Do not redesign the entire application"* |

> **A deliberate omission.** The M15 task says *"Manager pending-review
> filtering"* — M15 implements it as a **filter on the existing policy
> screen**, not as a new Manager-specific screen. The Manager reads the
> policy list and reviews within it. A separate `/manager/policies`
> route would duplicate the policy screen, duplicate the authorization
> table and drift — the exact failure mode M14 fixed.
