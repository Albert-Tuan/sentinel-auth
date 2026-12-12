# M14 — Open Findings and Decisions

> **Milestone:** M14 — Baseline Audit, RBAC Hardening & Separation of Duties
> **Date:** 2026-12-07

---

## 1. How the findings are classified

| Class | Meaning |
|---|---|
| **CONFIRMED DEFECT** | reproduced, with a source reference, and either fixed in M14 or explicitly left open |
| **HYPOTHESIS** | plausible from the code, but **not** reproduced — needs a live investigation |
| **ARCHITECTURAL TRADE-OFF** | a deliberate choice with a real cost, not a defect |
| **DEFERRED ENHANCEMENT** | belongs to M15+ or to a later review |

Nothing in this document is presented as implemented when it was not.

---

## 2. The confirmed defects M14 fixed

### F-01 — The `SECURITY_MANAGER` held the full operational write rights of the SOC

**Class:** CONFIRMED DEFECT · **Status:** FIXED in M14

`app/alerts.py` granted `require_roles("SOC_ANALYST", "SECURITY_MANAGER")` on
**all five** operational write routes — acknowledge, resolve, assign,
protective action and timeline note — as well as on the four read routes.
The Manager could therefore do the SOC's work, which contradicts D01.

**Fix:** the five write routes now require `SOC_ANALYST` only
(`app/alerts.py:539, 586, 665, 724, 871`). The read routes are unchanged.

**Proof:** `tests/test_m14_rbac.py::TestRbac01ManagerForbiddenMutations`
(8 tests) and the updated `tests/test_rbac.py::test_acknowledge_security_manager_forbidden`.

### F-02 — Nothing prevented an account from holding two privileged roles

**Class:** CONFIRMED DEFECT · **Status:** FIXED in M14

Neither the application nor the schema constrained this.
`infra/postgres/schema-core-v3.3.sql:91-99` declared only
`CONSTRAINT uq_user_role UNIQUE (user_id, role_id)` — which permits
`SOC_ANALYST` + `SECURITY_MANAGER` on the same account. An administrator
could grant any combination, so D03's mutual exclusivity was not enforced
anywhere.

**Fix:** the application check (`app/iam.py:276-280`) plus the partial unique
index (`app/iam.py:282-293` handles the loss of the race).

**Proof:** `tests/test_m14_rbac.py::TestRbac05SeparationOfDuties` and
`tests/test_m14_separation_of_duties_postgres.py::TestRbac07DatabaseConstraint`.

### F-03 — An administrator could grant a privileged role to themselves

**Class:** CONFIRMED DEFECT · **Status:** FIXED in M14

`app/iam.py::assign_role` had no self-grant check. A single `SECURITY_ADMIN`
could approve themselves into a second privileged role.

**Fix:** `app/iam.py:256-265` → HTTP 403.

**Proof:** `tests/test_m14_rbac.py::TestRbac08NoSelfGrant`.

### F-04 — A client could forge any timeline lifecycle event

**Class:** CONFIRMED DEFECT · **Status:** FIXED in M14

`POST /api/v1/alerts/{id}/timeline` accepted **any** of the nine event types
in `TIMELINE_EVENT_TYPES` — including `created`, `assigned`, `acknowledged`,
`resolved`, `false_positive` and `status_changed`. A client could therefore
make the timeline claim an alert was resolved when it was not. The endpoint
also accepted an empty `comment`.

**Fix:** `CLIENT_TIMELINE_EVENT_TYPES = {note_added}`
(`app/alerts.py:114-116`); the server-owned set is the explicit complement
(`app/alerts.py:122-124`); the endpoint rejects a server-owned type with a
400 (`app/alerts.py:907-916`) and an empty note with a 422
(`app/alerts.py:918-923`); the actor is taken from the context at
`app/alerts.py:925`.

**Proof:** `tests/test_m14_rbac.py::TestRbac12TimelineIntegrity` — the
server-owned test is parametrized over **all eight** server-owned types.

### F-05 — The `SOC_ANALYST` could not read the policies

**Class:** CONFIRMED DEFECT · **Status:** FIXED in M14

`app/detection.py` restricted both policy read routes to
`require_roles("SECURITY_ADMIN", "SECURITY_MANAGER")`. An analyst had to
work from an alert without being able to see the rule that produced it —
which D09 explicitly resolves.

**Fix:** `SOC_ANALYST` added to both read routes
(`app/detection.py:1349, 1379`). The write routes are untouched
(`:1406, :1505, :1579`).

**Proof:** `tests/test_m14_rbac.py::TestRbac03SocPolicyAccess`.

### F-06 — The `SECURITY_MANAGER` could not read the administrative audit logs

**Class:** CONFIRMED DEFECT · **Status:** FIXED in M14

`app/iam.py::list_audit_logs` required `SECURITY_ADMIN` only, so the Manager
— whose whole job is governance review — could not read the trail.

**Fix:** `require_roles("SECURITY_ADMIN", "SECURITY_MANAGER")`
(`app/iam.py:444`). Every other `/api/v1/admin/*` route stays
`SECURITY_ADMIN`-only.

**Proof:** `tests/test_m14_rbac.py::TestRbac02ManagerReads::test_manager_reads_the_audit_logs`.

### F-07 — The frontend admin area was one indivisible section

**Class:** CONFIRMED DEFECT · **Status:** FIXED in M14

`frontend/src/app/router/policy.ts` had a single `admin` section covering
both `/admin/users` and `/admin/audit-logs`, guarded by `SECURITY_ADMIN`.
Satisfying D09 in the frontend — giving the Manager the audit trail — would
necessarily have given the Manager the whole user directory, the role-grant
screen, the lock screen and the MFA screen.

**Fix:** the section was split into `admin-users` (`SECURITY_ADMIN`) and
`audit-logs` (`SECURITY_ADMIN`, `SECURITY_MANAGER`).

**Proof:** `frontend/src/app/router/policy.test.ts` and `guards.test.tsx`;
RBAC-14.

### F-08 — The escalation marker has no writer

**Class:** CONFIRMED DEFECT (partially) · **Status:** OPEN — reported, not fixed

`TimelineEventType.ESCALATED` exists in the vocabulary
(`app/alerts.py:84`), the schema's CHECK constraint accepts it
(`infra/postgres/schema-detection-v3.3.sql:286`) and the Manager analytics
count it (`app/detection_analytics.py:533`). But **no endpoint produces it**:
before M14 only a client could, by posting it to the timeline endpoint — which
is exactly the forgery M14 removed. `app/schemas.py:591` defines
`AlertEscalateRequest`, but nothing consumes it.

The design document already marked it
`"APPROVED DESIGN / IMPLEMENTATION PENDING: endpoint chuyên biệt"`
(`docs/bao-cao/_content_ch2.py:890`).

**Consequence in M14:** the escalation marker is **server-owned** and there is
no server-side operation that writes it. The endpoint returns a controlled
400. This is safe — a marker cannot be forged — but the escalation *feature*
is unavailable on this branch.

**Decision required from the Project Owner:** does the dedicated escalation
endpoint belong to M15 or M16? M14 did not implement it, because creating a
new endpoint is outside the M14 scope and the marker semantics interact
directly with the M16 alert-review lifecycle.

**Related observation:** `tests/test_detection_soc_completion.py` previously
asserted that a client **could** post the escalation marker. That assertion
was updated in M14 to the controlled 400, with the reason documented in the
test's docstring.

---

## 3. The confirmed defects M14 deliberately did **not** fix

### F-09 — The direct Admin activation path still exists

**Class:** CONFIRMED DEFECT (by design) · **Status:** DEFERRED to M15

`POST /api/v1/policies/{id}/activate` is still `SECURITY_ADMIN`-only with no
Manager approval (`app/detection.py:1403-1406`). D02 requires
"Admin creates → Manager approves → Admin activates".

**Why not fixed here:** the approval workflow is explicitly M15. Implementing
it in M14 would require a new policy state, new schema columns and a new
migration — all outside the M14 scope, and all prohibited by the "M14 only"
instruction.

**Why the intermediate state is acceptable for review but not for release:**
the task itself states that the direct activation path *"must be replaced in
M15 and M16 before the governance release is accepted"*. M14 keeps it on the
development branch so that M15 can replace it with a working diff rather than
a rewrite.

### F-10 — The direct SOC closure path still exists

**Class:** CONFIRMED DEFECT (by design) · **Status:** DEFERRED to M16

`POST /api/v1/alerts/{id}/resolve` is still `SOC_ANALYST`-only with no
Manager confirmation (`app/alerts.py:582-586`). D04 requires the Manager to
confirm the final closure.

**Why not fixed here:** the alert-review workflow is explicitly M16.

**The temporary gap:** between M14 and M16 the Manager has **no** closure
path — neither directly (the legacy endpoint is closed to the Manager per
D01) nor by approval (M16 does not exist). This is the intended intermediate
state, and it is the reason this version must not be deployed as the
governance release.

### F-11 — The escalation schema constraint and the analytics counter

**Class:** CONFIRMED OBSERVATION · **Status:** NO ACTION

`infra/postgres/schema-detection-v3.3.sql:286` keeps `'escalated'` in the
`alert_timeline.event_type` CHECK constraint, and
`app/detection_analytics.py:533` still counts the rows with that event type.
Both are correct: the constraint describes the *legal* vocabulary of the
column, and the counter describes the historical rows. Neither grants a
client the right to write the marker — the authority is enforced in the
application layer, not by the constraint. Historical rows are preserved, as
required.

---

## 4. The residual risks M14 reports but does not solve

### R-01 — Administrative independence is still weak

**Class:** RESIDUAL RISK · **Status:** REPORTED (explicitly out of scope)

A single `SECURITY_ADMIN` can still:

* create a second account;
* grant `SOC_ANALYST` or `SECURITY_MANAGER` to it;
* then exercise the SOC's or the Manager's powers through that account.

So the Separation-of-Duties rule constrains **one account at a time**, but
not **one administrator at a time**. The M14 rule is a genuine improvement —
it removes the accidental double-role and the self-approval — but it does not
create the two-person control that a full governance model needs.

The task explicitly forbids the remedies: *"Do not redesign the administration
of Manager identities, add a super-admin role, or create a new role-approval
workflow. Report remaining administrative independence risks for later
review."*

**Recommendation:** the M15/M16 review should decide whether Manager
identity administration needs a second approver, and whether a privileged
role grant should require a second administrator.

### R-02 — The Manager is a read-only role with no governance write at all

**Class:** RESIDUAL RISK · **Status:** REPORTED

After M14 the Manager can read everything and write nothing — not the alerts,
not the policies. The task's D01 says exactly this, and D04's write (the
closure confirmation) is M16. Between the milestones the Manager is purely
observational. That is a coherent governance position, but it means the
Manager's screens show controls that will only become meaningful in M16.

**Recommendation:** M16 should decide whether the Manager's write surface is
"closure confirmation only" or something broader, and the frontend should
then re-check the Manager's notice text.

### R-03 — The SoD 409 leaks the account's existing privileged role

**Class:** ARCHITECTURAL TRADE-OFF · **Status:** ACCEPTED

The 409 message names the role the account already holds:

> *"The account already holds: SOC_ANALYST. Requested: SECURITY_ADMIN."*

This is deliberate: the administrator needs to know **which** role to revoke.
The caller is already a `SECURITY_ADMIN` and may read the user directory and
the audit logs anyway, so the message discloses nothing they could not obtain
by looking. The trade-off is accepted deliberately, and the message could be
made generic if the Project Owner prefers.

### R-04 — The rule is enforced per account, not per person

**Class:** ARCHITECTURAL TRADE-OFF · **Status:** ACCEPTED

An administrator can hold `SOC_ANALYST` on one account and `SECURITY_MANAGER`
on another, and the rule will not object. The rule is about the **account**,
which is what the task specified ("an account may have at most one privileged
role"). Enforcing it per **person** would need a notion of account ownership
that the model does not have. See R-01.

### R-05 — The index takes a lock

**Class:** ARCHITECTURAL TRADE-OFF · **Status:** ACCEPTED

`CREATE UNIQUE INDEX` takes a `SHARE` lock on `user_roles` for the duration
of the build. On a large `user_roles` table on a busy Core database, this is
a maintenance window. The alternative — `CREATE INDEX CONCURRENTLY` — cannot
run inside a transaction block, which would remove the migration's
all-or-nothing property, and it cannot be combined with the pre-flight in the
same script. The trade-off was made in favour of atomicity.

**Mitigation:** run the migration in a maintenance window; the table is small
in every realistic deployment of this system.

### R-06 — The frontend duplicates the backend's role tables

**Class:** ARCHITECTURAL TRADE-OFF · **Status:** ACCEPTED

`frontend/src/app/router/policy.ts` re-states which roles may do what. That
is a duplicate of the backend's rules, and it can drift.

It was accepted because: (a) the task explicitly asked for the frontend to
handle 401/403/409 and to give clear role-conflict messages; (b) the
duplicate lives in **one** module — the module that already was the single
source of the route table — so there is exactly one frontend copy to keep in
step; and (c) the frontend is a usability layer, not a security boundary.
The backend remains the authority, and every rule has a backend test.

### R-07 — The escalation marker has no producer (see F-08)

**Class:** RESIDUAL RISK · **Status:** OPEN — decision required

---

## 5. The hypotheses — plausible, **not** reproduced

### H-01 — A role granted *before* the migration may not be reported

**Status:** HYPOTHESIS — not reproduced

The pre-flight counts the accounts that hold more than one privileged role
and the accounts missing the base role. It does not verify that the roles
table contains all three privileged identifiers. If a database were missing
the `SECURITY_MANAGER` row, the pre-flight would pass and the application
would then answer 422 "Role is not configured" on a grant.

**Why it was not reproduced:** the canonical schema seeds all four roles, and
every audited database had them. **Recommended follow-up:** add a third
pre-flight condition that asserts the three privileged role identifiers exist
in `roles`. It is a two-line change and would close the gap.

### H-02 — The `assigned_by` self-reference may be stale

**Status:** HYPOTHESIS — not reproduced

`user_roles.assigned_by` is a nullable FK to `users(id)` with
`ON DELETE SET NULL`. If the granting administrator is deleted, the reference
becomes `NULL` and the history loses the attribution.

**Why it was not reproduced:** deleting a user is not an M14 operation and the
behaviour was not exercised. It is noted only because the Separation-of-Duties
audit trail depends on `assigned_by` for the "who granted this privileged
role" question.

### H-03 — The Manager's analytics may expose a write path in an unexpected place

**Status:** HYPOTHESIS — not reproduced

`app/manager.py` is a **read** facade: all five routes are `GET`. It is
therefore read-only by construction. But it proxies to the Core and Detection
services over the internal HTTP boundary, and those services may expose
write-capable routes behind it.

**Why it was not reproduced:** the facade was read end-to-end during the
audit and no write verb was found. A live verification with a Manager token
against the running stack would confirm it definitively. **Recommended
follow-up:** include this in the M15 live verification pass.

---

## 6. The deferred enhancements

| # | Enhancement | Belongs to |
|---|---|---|
| E-01 | The policy approval workflow and the policy state machine | M15 |
| E-02 | The alert review workflow and the Manager's closure confirmation | M16 |
| E-03 | The dedicated escalation endpoint | M15 or M16 — decision required (F-08) |
| E-04 | The user-centric risk profile | a later milestone (D06) |
| E-05 | The explainable detection output | a later milestone (D07) |
| E-06 | The second-approver control for a privileged-role grant (R-01) | the M15/M16 review |
| E-07 | The pre-flight check for the missing privileged role identifiers (H-01) | recommended now, as a one-line follow-up |
| E-08 | A live verification of the Manager's analytics as read-only (H-03) | the M15 live pass |

---

## 7. The scope confirmation

**M15–M20 were NOT implemented.** Concretely:

| Not implemented | How it was avoided |
|---|---|
| The Policy Approval Workflow | no approval endpoint, no approval state, no approval column — the direct Admin activation path is untouched (§F-09) |
| The Alert Review Workflow | no review endpoint, no review state — the direct SOC closure path is untouched (§F-10) |
| The User Risk Profile | `app/` gained no risk-profile model, endpoint or screen |
| The Explainable Detection | `app/detection.py` changed only its two route guards; no scoring, no explanation payload |
| The risk thresholds or weights | untouched — `VALID_CONFIG` in the test fixtures still carries `{"low": 0.25, "medium": 0.5, "high": 0.75}` |
| The ML models | untouched — no artifact was retrained, replaced or reloaded |
| The six-feature contract | untouched |
| Automatic account blocking | not introduced — the existing explicit protective actions are unchanged |
| New authentication methods | none — the opaque-token model is unchanged |
| The deployment architecture | unchanged |
| Deleting unrelated files | none — no file was deleted |

M14 changed **who may do what** with the endpoints that already existed. It
added no workflow.

---

## 8. The decisions taken during the implementation

| # | Decision | Rationale |
|---|---|---|
| I-01 | The Manager's operational writes are refused with **403**, not hidden by a "not implemented" 501 | a 403 is the truthful answer to "you may not do this"; the task requires the forbidden mutations to be refused |
| I-02 | A **409**, not a 422, for a Separation-of-Duties conflict | the request was well-formed and the caller was allowed to make it; only the account's state makes it unsatisfiable |
| I-03 | The **self-grant is checked before the conflict check** | the two conditions are independent; an unauthorised operation is answered 403, not 409 |
| I-04 | A no-op grant returns **200 with no side effect** | it keeps a repeated grant from producing a duplicate row or a pointless session revocation (invariant 7) |
| I-05 | The `escalated` marker is **server-owned** even though it has no writer yet | a marker that a client can forge is worse than a marker that cannot yet be written; the feature gap is reported instead |
| I-06 | The frontend uses a **read-only notice** rather than simply hiding the controls | a Manager who sees no controls cannot tell whether the feature is missing or forbidden |
| I-07 | `PolicyEditor` gained a `readOnlyNote` prop instead of reusing the "frozen" state | a frozen policy is a lifecycle fact; a role-based read-only mode is an authorization fact — conflating them would mislead the reader |
| I-08 | The policy section's landing priority moved from **25 to 19** | with the SOC now able to reach the section, the priority decides where the analyst lands; the analyst must land on the alert queue |
| I-09 | The SoD helpers live in the **existing** `policy.ts` | the task forbids duplicating permission logic; the route table was already the single frontend source |
| I-10 | The `user_roles` table was **not** redesigned | the existing `(user_id, role_id)` uniqueness already fits; a new table would be a migration risk with no benefit |
| I-11 | The migration was written with `CREATE UNIQUE INDEX IF NOT EXISTS` inside an explicit transaction | it keeps the all-or-nothing property and makes a re-run safe |
| I-12 | The **rollback is a documented comment**, not an executable second script | the rollback is three lines; a separate file would be one more thing to keep in step |
| I-13 | The baseline tests that encoded the old behaviour were **updated, not deleted** | deleting a test would hide the change; updating it records the new expected behaviour explicitly (§`05-test-report.md` §7) |
| I-14 | The Manager's audit-log access was split into its own **route section** | one `/admin` section could not deliver D09 without also delivering the IAM surface, which D01 forbids |

---

## 9. The summary for the reviewer

| Class | Count | Fixed in M14 | Open |
|---|---|---|---|
| CONFIRMED DEFECT | 8 | 7 | 1 (F-08) |
| CONFIRMED DEFECT, deferred by design | 2 | — | 2 (F-09 → M15, F-10 → M16) |
| CONFIRMED OBSERVATION | 1 | — | 1 (F-11, no action needed) |
| RESIDUAL RISK | 3 | — | 3 (R-01, R-02, R-07) |
| ARCHITECTURAL TRADE-OFF | 3 | — | 3 (R-03, R-04, R-05) |
| Frontend/backend duplication | 1 | — | 1 (R-06) |
| HYPOTHESIS | 3 | — | 3 (H-01, H-02, H-03) |
| DEFERRED ENHANCEMENT | 8 | — | 8 |

**The items that most need the Project Owner's attention:**

1. **F-08** — the escalation marker has no writer. Decide M15 or M16.
2. **R-01** — administrative independence is still weak. Decide whether the
   M15/M16 review addresses it.
3. **R-02 / F-10** — the Manager has no closure path until M16. This is the
   reason the intermediate version must not be deployed as the governance
   release.
4. **E-07 / H-01** — a two-line pre-flight addition that would close a
   minor gap. Recommended as an immediate follow-up.
