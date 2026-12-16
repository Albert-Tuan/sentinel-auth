# M15 — 09 — Open Findings and Decisions

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Date:** 2026-12-08
> **Phase:** **DESIGN** — corrected by the M15-D1 Leader review
> **Status:** the M15 implementation gate is **OPEN** — the implementation
> was completed on `feature/v3.4-m15-policy-governance` on 2026-12-15.
> See `07-test-report.md` and `08-implementation-handoff.md`.
>
> **Update 2026-12-15 (implementation).** F-01 … F-05 are closed in the
> branch. F-06, F-07, F-08, F-11 remain **open by design**, exactly as
> classified below; nothing in the implementation claims otherwise.
>
> **Update 2026-12-16 (M15-R1).** The review of head `28ce979` raised six
> findings (F-M15-01 … F-M15-06). Their disposition is in §10.
>
> **Nothing in this document is presented as implemented when it was not.**
> M15's implementation has not started; every entry below is either a
> confirmed defect M15 will close, a deliberate trade-off, or an open
> business decision.
>
> **The Leader's binding decisions B-01 through B-08 have settled the eight
> open business questions that the previous version of this document
> listed.** They are recorded in `00-leader-design-decisions.md` §2 and
> are **no longer open** — see §7.

---

## 1. How the findings are classified

The same classification the M14 findings document uses
(`docs/v3.4/M14/07-open-findings-and-decisions.md` §1):

| Class | Meaning |
|---|---|
| **CONFIRMED DEFECT** | reproduced, with a source reference, and either fixed in M15 or explicitly left open |
| **HYPOTHESIS** | plausible from the code, but **not** reproduced — needs a live investigation |
| **ARCHITECTURAL TRADE-OFF** | a deliberate choice with a real cost, not a defect |
| **DEFERRED ENHANCEMENT** | belongs to M16+ or to a later review |

---

## 2. The confirmed defects M15 closes

### F-01 — A policy could be activated with no independent review

**Class:** CONFIRMED DEFECT · **Status:** to be FIXED in M15
**Origin:** M14 **F-09** (deferred to M15 by design)

`app/detection.py:1403-1457` (`activate_policy`) activated whatever the
policy currently held. The guard was `require_roles("SECURITY_ADMIN")` —
the **author** activated the policy. There was no review step anywhere in
the codebase: no review endpoint, no review state, no approval column, no
reviewer identity.

The consequence: the person who writes the detection rules — the rules
that decide whether a user is challenged or blocked — is also the person
who puts them into production. For a detection policy that is the
classic "one person holds two keys" defect.

**Fix:** the activation route is modified in place to require an
approved revision. The policy state machine, the immutable revisions and
the Manager review routes are added. The route, the method, the guard
and the two existing response keys (`status`, `version`) are preserved —
only the **precondition** changes.

**Proof (planned):** POL-06, POL-07, POL-08, POL-09, POL-10.

### F-02 — A submitted policy could be edited while it was under review

**Class:** CONFIRMED DEFECT · **Status:** to be FIXED in M15

Before M15 there was no "under review" state at all, so the question did
not arise. The M15 task requires it explicitly: *"A pending-review
policy cannot be edited."*

Without it, the review would be worthless: a Manager could approve a
revision and the Admin could change the content **afterwards**, so the
approved content and the activated content would differ — and nothing in
the system would have noticed.

**Fix:** `pending_review` (and `active`/`superseded`) are not editable
(`02-state-machine-and-rbac.md` §2.4); the edit route returns **409**. An
`approved` policy **is** editable (M15-R1, F-M15-01): a no-op edit preserves
the approval, and a meaningful content edit returns it to `draft`, clears
`approved_revision_id`/`approved_at`, keeps the immutable history and
records a `policy.approval_invalidated` governance event. Activation of the
invalidated revision is refused with **409**.

**Proof:** POL-10, POL-10b, POL-10c, POL-11, POL-11a, POL-11b, T7 (and the
browser E2E approved-edit scenario).

### F-03 — An approval would have been attached to a policy rather than to a content

**Class:** CONFIRMED DEFECT (by omission — a design gap M15 must not
repeat) · **Status:** to be FIXED in M15

The M15 task requires: *"Approval must reference the specific revision
and its content hash"*, *"An approval must not authorize a modified
draft or another policy"*, *"Require the expected revision identity for
review requests. Reject stale revision requests."*

The M14 model has no revision concept, so there was nothing to attach an
approval to. A boolean "approved" on the policy would be exactly the
defect M15 exists to fix — it would say "this policy is fine" when the
truth is "this *content* was fine".

**Fix:** `policy_revisions` with an immutable `content_snapshot` and a
server-computed `content_hash`; the approval points at a revision; the
activation re-computes the hash of the current content and compares it
with the approved hash.

**Proof (planned):** POL-09, POL-19, POL-20.

### F-04 — The Manager role had no governance write path at all

**Class:** CONFIRMED DEFECT (M14 **R-02**) · **Status:** to be FIXED in M15

M14's finding R-02: *"The `SECURITY_MANAGER` is a read-only role with no
governance write at all."* The Manager could read the audit trail and
the dashboards and could do nothing else.

That is not acceptable for a security manager, and it is exactly the gap
M15 fills: the Manager's write is **the review**. It is a narrow,
separated, independently-audited write — not the SOC's operational
rights and not the Admin's authoring rights.

**Fix:** the two review routes, `SECURITY_MANAGER`-only.

**Proof (planned):** POL-03, POL-04, POL-15, POL-16, POL-17.

### F-05 — Nothing prevented a policy from being reviewed by its own author

**Class:** CONFIRMED DEFECT (by omission) · **Status:** to be FIXED in M15

Without a review step there is no self-approval risk. Creating one
without the restriction would have created a new one.

**Fix:** the review route refuses when the authenticated user id equals
the policy's `created_by` or the revision's `submitted_by_user_id` —
**403**, on **immutable UUIDs**, so it survives a role change and a
rename.

**Proof (planned):** POL-03, POL-04.

---

## 3. The confirmed defects M15 deliberately does **not** fix

### F-06 — The administrative-independence risk survives M15

**Class:** ARCHITECTURAL TRADE-OFF · **Status:** **OPEN** — reported, not solved
**Origin:** M14 **R-01** / **E-06**

M15's self-approval rule prevents **one account** from approving its own
work. It does **not** prevent **one administrator** from approving their
own work **by proxy**:

```
Admin A creates a policy P
Admin A provisions a second account B with SECURITY_MANAGER
Admin B approves P          <- the UUID check passes
Admin A activates P
```

**Why M15 does not fix it.** Closing it requires either a second-approver
workflow for privileged-role grants, a quorum for the activation, or a
technical separation in the role-grant path. All three are outside the
M15 scope — the M15 task explicitly forbids *"Manager
account-provisioning redesign"* and *"Do not redesign privileged-account
provisioning"* (§5, §17).

**The honest statement.** M15 closes the **per-account** half of the
governance gap. The **per-administrator** half remains open.

**The options, for the M15/M16 review:**

| Option | Cost |
|---|---|
| a second-approver requirement for a privileged-role grant | a new workflow; a second Manager must approve a role grant |
| a quorum for a policy activation | a bigger change to the M15 state machine — the current design has one approver by design |
| a technical separation in the role-grant path | touches the M14 role-grant path, which M15 must not |
| a periodic review of the privileged-account list | an operational control, not a technical one |

**Detailed analysis:** `06-concurrency-and-security.md` §5.4.

### F-07 — A deleted-and-recreated account escapes the self-approval check

**Class:** ARCHITECTURAL TRADE-OFF · **Status:** **OPEN**

The check compares **UUIDs**. An account that is deleted and recreated
under the same username has a **new** UUID and is therefore a different
identity to the check.

**Why M15 does not fix it.** A person-level identity (a stable employee
id, a verified email, a hardware key) is a larger design than M15's
scope, and M15 must not introduce a new identity provider or an external
dependency.

**The mitigation M15 does provide.** The check covers **both** the
original author (`created_by`) **and** the submitter
(`submitted_by_user_id`), so the *normal* re-provisioning path — an
Admin creates the policy, a different account submits it — is covered.
Only the delete-and-recreate-the-author case escapes.

### F-08 — The cross-context audit copy is not atomic with the governance change

**Class:** ARCHITECTURAL TRADE-OFF · **Status:** **OPEN** — documented

The authoritative review history (`policy_reviews`, Detection context) is
committed **in the same transaction** as the state transition it
authorises. The cross-context copy (`audit_logs`, Core context) is a
**different database** and therefore a **different transaction**.

**The consequence.** If the Detection transaction commits and the Core
audit insert then fails, the governance change is committed but its
cross-context audit copy is missing. The **authoritative** record is
unaffected.

**Why M15 does not fix it.** Closing the gap properly needs an outbox
table drained by a worker, or a distributed transaction. The M15 task
forbids *"a new cross-context transaction or event-delivery
architecture"* (§10) and *"Do not introduce new services, authorization
frameworks, external dependencies or infrastructure"* (§3).

**The mitigation.** The write order is **Detection first, Core second**,
so the failure mode is a **missing** record rather than a **false** one.
The Core attempt happens **after** the Detection COMMIT, so **no policy
lock is held** during the cross-context call.

**The corrected claim.** The earlier draft of this document asserted that
*"a missing record is recoverable; a false record is not."* **That claim
was unsupported** — it asserted a recovery property M15 does not
implement. There is **no** reconciliation job, **no** retry and **no**
re-delivery, because the M15 task forbids exactly those.

> **The accurate statement.** A failed Core audit write leaves a
> committed governance mutation whose cross-context audit copy is
> missing. **M15 implements no mechanism that reconciles the gap.** The
> authoritative evidence is preserved in the Detection context
> (`policy_governance_events`), and the failure is recorded as a
> structured error with the `correlation_id`. **The gap is real and it is
> observable** — it is neither silently swallowed nor automatically
> repaired.

**The observability.** The structured error carries the `correlation_id`,
the governance event id, the policy id, the action and the exception. The
committed governance event carries the **same** `correlation_id`, so an
investigator can join the two.

Detailed analysis: `06-concurrency-and-security.md` §5 and
`00-leader-design-decisions.md` §6.

### F-09 — The legacy SOC direct-closure path remains open

**Class:** DEFERRED ENHANCEMENT · **Status:** **OPEN** — **M16**'s scope
**Origin:** M14 **F-10**

`POST /api/v1/alerts/{alert_id}/resolve` is still `SOC_ANALYST`-only
(`app/alerts.py:582-586`). A SOC analyst can close an alert directly,
with no independent review.

**Why M15 does not fix it.** The Alert Review Workflow is explicitly
**M16**'s scope, and M15 must not implement it (§17: *"Alert Review
Workflow"*, *"Escalation endpoints"*).

**The release caveat — this is important.**

> **M15 must NOT be deployed as the final governance release while the
> legacy SOC direct-closure path remains open.** M15 closes the
> **policy** side of the governance gap (F-09 of M14); the **alert**
> side stays open until M16. Shipping M15 alone would leave a system
> where the *policy* requires independent approval but the *alert
> closure* does not — an inconsistent governance posture that is worse
> than either extreme, because it looks governed.

**The interim posture.** Until M16 lands, the residual risk is:
a SOC analyst can close an alert without an independent review, and the
policy that produced the alert was, from M15 onwards, approved by a
Manager. The two halves of the governance model are therefore **not
symmetric** — and that asymmetry is **documented**, not hidden.

### F-10 — The CI bootstrap asserts a hard-coded Detection table count

**Class:** CONFIRMED DEFECT (by drift risk) · **Status:** to be FIXED in M15

`scripts/ci_bootstrap_postgres.sh:196` asserts
`[ "${detection_tables}" -eq 7 ]`. M15 adds **three** Detection tables —
`policy_revisions`, `policy_reviews` and `policy_governance_events` — so
the count becomes **10**.

**Why it is a finding rather than a note.** The assertion is a
**drift detector** — the script's own comment says *"CI fails loudly when
a schema file drifts instead of silently running against an incomplete
database"*. If M15 changed the schema and not the assertion, the CI
bootstrap would fail; if someone "fixed" the failure by weakening the
assertion, the drift detector would be destroyed.

**Fix:** the count is updated **in the same change** as the schema, and
the legacy-database count goes from **23** to **26**. The schema file the
bootstrap loads changes from `schema-detection-v3.3.sql` to
`schema-detection-v3.4.sql` in all three places.

**The drift check must NOT be relaxed.** The assertion is a *drift
detector*; weakening it to make a failure go away would destroy the very
mechanism the script exists to provide.

**Proof (planned):** POL-02 (the bootstrap test asserts the new counts).

---

### F-11 — A privileged direct-SQL actor can still mutate a submitted revision or a review row

**Class:** ARCHITECTURAL TRADE-OFF · **Status:** **OPEN** — by explicit Leader decision **B-04**
**Origin:** the M15-D1 Leader review

**What the earlier design proposed.** Two database triggers — a
`BEFORE UPDATE` trigger on `policy_revisions` guarding the immutable
columns, and a `BEFORE UPDATE OR DELETE` trigger on `policy_reviews`
enforcing append-only — would have made immutability a **database
property** rather than an application convention.

**The Leader's decision.** B-04 declines the triggers: *"Do not
introduce immutability triggers in M15. Enforce immutable revisions,
reviews and authoritative governance events through supported
application operations and appropriate database constraints. Document
direct-SQL limitations honestly."*

**What M15 enforces instead.**

| The mechanism | The level |
|---|---|
| no application UPDATE or DELETE path for `policy_revisions` | application |
| no application UPDATE or DELETE path for `policy_reviews` | application |
| `ON DELETE RESTRICT` on the revision and review FKs | **database** |
| `UNIQUE (revision_id)` on `policy_reviews` | **database** |
| `chk_policy_reviews_decision`, `chk_policy_revisions_change_reason`, `uq_policy_revisions_number` | **database** |
| the approval-invalidation mechanism (clear the pointer, never delete the row) | application |

**The honest limitation.**

> **A direct SQL `UPDATE` against the Detection database can still
> modify a submitted revision's `content_snapshot`, `content_hash`, or a
> review row's `decision`, and can still delete a revision or a review
> row where the `ON DELETE RESTRICT` FKs do not block it.** M15 installs
> no trigger to prevent this.

**What protects the data is the trust boundary.** The Detection database
is not reachable by ordinary API callers; only the application's own
service account writes to it. The immutability M15 claims is therefore a
property of **the supported application operations** plus the **database
constraints** — and it is **not** a property of the database against a
privileged direct-SQL actor.

**Why it is recorded rather than accepted silently.** The M15 task asks
explicitly to *"Document what immutability is enforced at the database
level versus through supported application operations."* A reader who
assumed the triggers were in place would draw a **wrong** conclusion
about the strength of the guarantee. This entry makes the boundary
explicit.

**The cost, stated.** M15 trades a database-level guarantee for a
simpler schema and a smaller change surface. If a future milestone needs
the guarantee — for example if the Detection database becomes reachable
by a reporting role or an analytics pipeline — the triggers must be
added then.

---

## 4. The hypotheses — plausible, **not** reproduced

### H-01 — A policy edit and a policy submission may both succeed

**Class:** HYPOTHESIS · **Status:** to be TESTED in M15

**Why it is plausible.** The existing edit route takes the policy's row
lock (`app/detection.py:1605-1610`) and checks the `expected_updated_at`
token, so the two writers are serialised **at the row level**. But the
**submit** route does not exist yet, and the interaction between a
row-locked edit and a state-transitioning submit has never been
exercised.

**The hypothesis.** A submit that does not take the same row lock could
read a `draft` policy, and an edit that commits in between could leave
the submitted revision out of sync with the policy's live content — a
revision that captures content the policy no longer holds.

**The planned test.** T1 in `06-concurrency-and-security.md` §4.2 — two
threads, two connections, a real race.

**The planned mitigation.** M15's submit route takes the **same** row
lock (`L1`) and re-reads the policy under it before creating the
revision, so the revision always captures the content the policy holds
at commit time.

### H-02 — Two concurrent activations may both believe they succeeded

**Class:** HYPOTHESIS · **Status:** to be TESTED in M15

**Why it is plausible.** The existing activation route takes the row
lock of the policy being activated (`app/detection.py:1412-1418`) — but
**not** the row lock of the policy it is deactivating. Two concurrent
activations of two *different* policies could therefore interleave.

**The mitigation already in the code** is the partial unique index
`idx_policies_single_active`: the second activation is rejected by the
database. But the code's own flush comment
(`app/detection.py:1440-1452`) shows the sequence is delicate, and it has
never been exercised concurrently.

**The planned test.** T5 and T8 in `06-concurrency-and-security.md`
§4.2 — including **T11**, which asserts that a concurrent reader
**never** observes a moment with no active policy.

**The planned mitigation.** M15 adds `L3` (the active row's lock) to the
activation's lock set, so the two activations are serialised at the
application level and the index is only the backstop.

---

## 5. The deferred enhancements

| # | Enhancement | Why it is deferred |
|---|---|---|
| D-01 | The **Alert Review Workflow** | M16's scope (§17) |
| D-02 | The **escalation endpoints** | M16's scope (§17) |
| D-03 | The **explainable Detection** output | §17 |
| D-04 | The **User Risk Profile** | §17 |
| D-05 | The **Policy Simulation Engine** | §17 — and M15 fabricates **no** simulation, replay, precision, recall or false-positive statistics |
| D-06 | A **second approver** for a policy activation | the per-administrator risk (F-06); a business decision |
| D-07 | A **hash chain** over the review history (tamper-evident reviews) | beyond M15's stated scope; noted in `01-policy-business-rules.md` §10 item 5 |
| D-08 | **Person-level identity** for the self-approval check | F-07 |
| D-09 | An **outbox** for the cross-context audit | F-08; needs an event-delivery architecture, which §3 forbids |
| D-10 | The **manager's analytics** live verification (M14 **E-08** / **H-03**) | M14 deferred E-08 to *"the M15 live pass"*. M15's live pass is a **policy-governance** pass — it exercises the policy lifecycle, the review routes and the activation path — and does **not** exercise the Manager's analytics screens. E-08 therefore remains open. It is closable whenever a live pass does exercise the analytics read paths with a `SECURITY_MANAGER` token. |

---

## 6. The scope confirmation

| Item | M15 | Status |
|---|---|---|
| the policy lifecycle | 6 states, 10 allowed transitions | **in scope** |
| the immutable submitted revisions | `policy_revisions` | **in scope** |
| the independent Manager review | `policy_reviews`, 2 review routes | **in scope** |
| the Admin activation of the exact approved revision | the modified activate route | **in scope** |
| the review history and auditability | the revisions + reviews endpoints, the audit payload | **in scope** |
| the PostgreSQL migrations | `002-policy-governance.sql` + `schema-detection-v3.4.sql` | **in scope** |
| the backend and frontend integration | 10 endpoints, 3 new panels, 2 new helpers | **in scope** |
| the regression and acceptance tests | POL-01..POL-20 + T1..T12 + F1..F12 | **in scope** |
| the Alert Review Workflow | — | **NOT implemented** |
| the escalation endpoints | — | **NOT implemented** |
| the explainable Detection | — | **NOT implemented** |
| the User Risk Profile | — | **NOT implemented** |
| the new ML models or training | — | **NOT implemented** — `app/ml.py` is byte-identical |
| the risk scoring changes | — | **NOT implemented** |
| the new feature semantics | — | **NOT implemented** |
| the automatic account blocking | — | **NOT implemented** |
| the new MFA methods | — | **NOT implemented** |
| the new privileged roles | — | **NOT implemented** — `ALL_ROLES` is unchanged |
| the Manager account-provisioning redesign | — | **NOT implemented** |
| the Policy Simulation Engine | — | **NOT implemented** |
| the new deployment infrastructure | — | **NOT implemented** |
| **M16–M20** | — | **NOT started** |

---

## 7. The business decisions — CLOSED by the Leader (B-01 … B-08)

**The Leader's M15-D1 review settled all eight business questions.** They
are **no longer open**. The full reasoning is in
`00-leader-design-decisions.md` §2.

| # | The decision | The Leader's answer | The effect |
|---|---|---|---|
| **B-01** | Is a mandatory re-review required when the active policy changes under a pending or approved revision? | **No.** Preserve and expose the comparison baseline; indicate when it differs from the current active policy. | The approval is **not** invalidated by a baseline change. `comparison_baseline_changed` is exposed. **No re-review mechanism is built.** |
| **B-02** | Should the bootstrap seed exist at all? | **Yes — preserve the existing default-policy bootstrap behaviour.** Allow narrowly scoped bootstrap and legacy migration exceptions. Ordinary API callers must never create or assign them. Never fabricate human approvals. | The bootstrap stays, with `status_source = 'bootstrap'`; the legacy exemption stays, with `status_source = 'legacy_active'`. `status_source` is **server-owned** — no API route can assign it. No `policy_reviews` row is ever fabricated. |
| **B-03** | Should the status / is_active consistency be enforced by a CHECK constraint? | **Yes.** Implement CHECK constraints for the allowed lifecycle states **and** for the status / is_active consistency. Both fields **NOT NULL**. Preserve the single-active partial unique index. | `chk_policies_status`, `chk_policies_status_active` are **mandatory**. `is_active` was already `NOT NULL` and stays so. `idx_policies_single_active` is preserved unchanged. |
| **B-04** | Should the immutability triggers be added? | **No.** Enforce immutability through supported application operations and appropriate database constraints. Document direct-SQL limitations honestly. | The two proposed triggers are **REMOVED**. Immutability rests on the absence of UPDATE/DELETE paths, `ON DELETE RESTRICT`, `UNIQUE (revision_id)` and the CHECK constraints. The direct-SQL limitation is documented — see **F-11** below. |
| **B-05** | Should the invalid policy status be 400 or 422? | **Preserve the existing HTTP contracts**, including the intentional legacy **400** responses. Use **422** for new request-schema validation, **409** for lifecycle and concurrency conflicts, **403** for authorization and self-approval. | The existing create/edit bodies keep **400**. The new M15 bodies use **422**. The full map is in `04-api-contract.md` §1.4. |
| **B-06** | Should the `status_source` provenance be exposed in the API? | **Yes.** Expose read-only provenance. **Distinguish origin from approval state.** | `status_source` is read-only and exposed. `approval_state` is a **separate** field, derived from the **review history** — never from `status`. The `never_reviewed` value makes the distinction verifiable. |
| **B-07** | Should the M15 review require a second approver? | **No.** One independent Manager account is sufficient. No quorum, no second approver, no privileged-account provisioning changes. | The state machine keeps **one** approver. The administrative-independence risk (F-06) **remains open by explicit decision**. |
| **B-08** | Should the legacy active policy's provenance be visible in the UI? | **Yes.** Display accurate bootstrap, legacy and reviewed provenance in the **existing** policy UI. Never present a bootstrap or migrated policy as human-approved without actual evidence. | The UI gains the three provenance labels. The badge is driven by `approval_state`, **not** by `status`. |

---

## 8. The decisions taken during the design phase

These are **design** decisions, taken before any source modification, and
they are recorded so the Leader can reverse them before the gate opens.

| # | The decision | The rationale |
|---|---|---|
| **I-01** | The **lifecycle state lives in the Detection context** (`policies.status`) | the policy and its revisions live there; the runtime consumer is there; a cross-context state would need a join on every scoring request |
| **I-02** | **Two revision pointers** (`current_revision_id` + `approved_revision_id`) | they answer different questions; a single column cannot represent "approved, but the content has since changed" |
| **I-03** | **No FK** from `policies.current_revision_id` to `policy_revisions.id` | it would be a circular FK; the integrity comes from `policy_revisions.policy_id` plus the application |
| **I-04** | The **runtime keeps using `is_active`**, not `status` | one source of truth for the scoring path; the status column is the governance view; the CHECK constraint makes them agree |
| **I-05** | **One canonical serialization** — JSON, sorted keys, fixed separators — for both the hash and the diff | the server's hash and the frontend's diff must always agree |
| **I-06** | The **client never supplies the hash, the evidence, the revision number, the reviewer or the timestamps** | the M15 task's explicit list; enforced by declaring the fields so the error names them |
| **I-07** | **One route per transition**, no generic status endpoint | one guard per action; no route can become a general-purpose state writer |
| **I-08** | The **lock order is `L0` advisory → `L1` policy → `L2` revision → `L3` active row** | a total order on the lock classes. **Corrected by the Leader**: `L0` was added because READ COMMITTED lets a waiting `SELECT … FOR UPDATE … WHERE is_active = TRUE` return **no row**, and because there is **no lock at all** when the active slot is empty |
| **I-09** | A **separate** Detection advisory lock key `0x5E0D0002`; the Core key `0x5E0D0001` is never reused | the keys are distinct **and** advisory locks are per-database — disjoint on two independent grounds |
| **I-10** | The **Detection transaction commits first**, the Core audit second — and **no lock is held** during the cross-context call | the failure mode is a missing record rather than a false one. **Corrected**: the earlier "always recoverable" claim was withdrawn — M15 implements no reconciliation |
| **I-11** | The **migration follows the M14 structure** — pre-flight → DDL → catalogue verification → COMMIT → rollback note | one convention for the whole v3.4 series; the M14-R1 Step 3 pattern is reused |
| **I-12** | The **pre-flight refuses** on four incompatible-data conditions rather than guessing | the M15 task's explicit requirement; the M14 pre-flight's precedent |
| **I-13** | The **historical v3.3 Detection schema is untouched**; the v3.4 schema is a **new file** | the same treatment M14 gave `schema-core-v3.3.sql` |
| **I-14** | The **migration creates no `policy_reviews` row** and the bootstrap creates none | *"Do not fabricate historical Manager approvals"*, *"Do not invent reviewer identities or approval timestamps"* |
| **I-15** | The **existing `canWritePolicies` keeps its name and meaning**; two new helpers are added beside it | the M14 one-table discipline; the M14 callers and tests are unaffected |
| **I-16** | The **Manager's pending-review view is a filter on the existing policy screen**, not a new route | a new screen would duplicate the policy screen and the authorization table |
| **I-17** | The **frontend never computes the lifecycle** — it reads `policy.status` | the old derivation cannot express six states and would offer the editor to a frozen policy |
| **I-18** | **No optimistic approval or activation** | the server confirmation is the only authority |
| **I-19** | The **M15 concurrency tests use their own disposable database** (`<POSTGRES_DB>_m15`) | the M14-R1 isolation pattern; the shared test database is never touched |
| **I-20** | The **`docs/v3.4/M15/` set** is `00`–`09`, and the v3.3 documentation is preserved | the M15 task's required file list |
| **I-21** | **No immutability triggers** in M15 (B-04) | the Leader's binding decision; the direct-SQL limitation is documented as **F-11** |
| **I-22** | A **`policy_governance_events`** table — the authoritative governance audit | the review history alone does not record every successful governance mutation. It is a **local record**, not an outbox — no poller, no broker, no worker, no retry |
| **I-23** | The **Detection table count** becomes 7 → **10**; the legacy count 23 → **26** | two new tables plus the governance events. **The drift check is updated, never relaxed** |
| **I-24** | **No mandatory re-review** on a baseline change (B-01) | the comparison baseline is **preserved and exposed**, and nothing blocks |
| **I-25** | The **`approval_state`** field is derived from the **review history**, never from `status` | B-06's requirement to distinguish origin from approval state |
| **I-26** | The **deadlock claim is withdrawn** | M15 documents the ordering, the exceptions, the rollback and the conflict handling — it does not claim deadlocks are impossible |

---

## 9. The summary for the reviewer

| | |
|---|---|
| **Confirmed defects M15 closes** | **5** (F-01 … F-05) |
| **Confirmed defects M15 does not close** | **6** (F-06 … F-10, **F-11**) — 5 remain open by design, 1 is a bootstrap drift risk |
| **Hypotheses to test** | **2** (H-01, H-02) |
| **Deferred enhancements** | **10** (D-01 … D-10) |
| **Business decisions** | **8** (B-01 … B-08) — **all CLOSED by the Leader** |
| **Design decisions taken** | **20** (I-01 … I-20) |
| **Concurrency tests planned** | **20** (T1 … T20, with T12-A and T12-B) |
| **Source modifications so far** | **NONE** — the M14 acceptance gate is still closed |

---

## 10. M15-R1 dispositions (review of head `28ce979`)

| Finding | Disposition | Evidence |
|---|---|---|
| **F-M15-01** approved edit / approval invalidation | **FIXED** — `approved` is editable; a meaningful edit invalidates the approval, a no-op preserves it | `test_pol10b_approved_policy_is_editable_and_a_noop_keeps_the_approval`, `test_pol11_meaningful_edit_invalidates_approval`, `test_pol11a_invalidation_is_recorded_as_governance_evidence`, `test_t7_activation_after_invalidation_is_refused` |
| **F-M15-02** edit/submit optimistic concurrency | **FIXED** — mandatory `expected_updated_at` in `PolicySubmitRequest`, validated under the policy row lock with the canonical comparison; 409 stale / 422 missing | `test_t1_edit_and_submit_exactly_one_succeeds`, `test_t1_real_race_exactly_one_wins`, `test_pol04_submit_error_matrix` |
| **F-M15-03** PostgreSQL concurrency matrix | **FIXED** — T1 … T20 (with T6b, T12-A, T12-B) through the production paths; T5 now requires both activations to succeed | `tests/test_m15_concurrency_acceptance.py` (24 passed) |
| **F-M15-04** migration execution and parity | **FIXED** — real migration on owned databases, normalised catalogue comparison | `tests/test_m15_migration_acceptance.py` (10 passed) |
| **F-M15-05** governance evidence and safe errors | **FIXED** — canonical `content_diff`, full event evidence, Core audit after the Detection commit, classified DB errors | `test_t16_core_audit_failure_does_not_roll_back_detection`, `test_pol11a_invalidation_is_recorded_as_governance_evidence`, `test_t9_failed_activation_rolls_back_the_whole_transaction` |
| **F-M15-06** review accuracy and frontend evidence | **FIXED** — modified rules in `PolicyComparison`, accurate approval state, corrected `comparison_baseline_changed`, completed E2E | `frontend/src/features/policies/policyContentComparison.test.ts`, `frontend/e2e/e2e-07-rbac.spec.ts`, `frontend/e2e/e2e-11-policy-editor.spec.ts` |

### Final gate (M15 closure)

| Item | Disposition |
|---|---|
| Arbitrary `Exception` → 409 on activation | **FIXED** — SQLSTATE classification; unexpected failures are safe 5xx |
| First submission reported as `never_reviewed` | **FIXED** — `pending` is checked first |
| Baseline change hidden when `comparison_baseline` is null | **FIXED** (frontend) |
| T5 order from worker completion; T6/T6b/T17 random UUID; T14 sleep; T18 post-commit read; T16 manual mutation | **FIXED** — see `07-test-report.md` §3 |
| Core audit failure log without the event id | **FIXED** — the actual persisted event id(s) and correlation id are logged |
| `test_postgres_policy_governance.py` on the shared database | **FIXED** — moved to an owned disposable database |
| POL matrix redefined to match easier tests | **FIXED** — the original meanings are restored in `07-test-report.md` §2 |

Still open by design (unchanged): F-06, F-07, F-08, F-11.

### Residual patch

- Unique/exclusion conflicts are now classified by the **actual violated
  constraint**, not by SQLSTATE alone; serialization and deadlock failures
  remain controlled 409s; unexpected violations are safe 5xx.
- A superseded policy keeps its historical approval evidence (it is never
  re-presented as approval_invalidated by supersession alone) while staying
  immutable and ineligible for reactivation. A bootstrap/legacy policy still
  never acquires a fabricated approval (F-06 remains open by design).
