# M14-R1 — 05 — Open Findings: Substance, Verification and Disposition

> **Milestone:** M14-R1 — Leader Review, Verification and Acceptance Gate
> **Date:** 2026-12-08
> **Scope:** Task F only
> **Source document read in full:** `docs/v3.4/M14/07-open-findings-and-decisions.md`
> **Verdict:** **PASS** — every item is classified, the three unreproduced
> hypotheses were re-investigated against the source, and E-07 was
> corrected.

---

## 1. E-07 — the exact substance

**E-07** is row 7 of the *deferred enhancements* table in
`docs/v3.4/M14/07-open-findings-and-decisions.md` §6:

> | E-07 | The pre-flight check for the missing privileged role identifiers (H-01) | recommended now, as a one-line follow-up |

And in §9, item 4:

> **E-07 / H-01** — a two-line pre-flight addition that would close a
> minor gap. Recommended as an immediate follow-up.

### 1.1 What the gap actually was

The migration's pre-flight counted (a) the accounts holding **more than
one** privileged role and (b) the accounts **missing** the base role
`USER`. It did **not** verify that the `roles` reference table actually
contained the three privileged role identifiers.

**Consequence if unfixed:** on a database whose `roles` table was missing,
say, `SECURITY_MANAGER`, the pre-flight would **pass**, the index would
be **created**, the migration would report **success** — and then every
grant of that role would be refused by `app/iam.py` with
`422 "Role is not configured"`. A silent misconfiguration would have been
recorded as a successful upgrade.

### 1.2 Disposition

| | |
|---|---|
| **Class** | **Confirmed defect** (a gap in the migration's own acceptance criteria) |
| **Status in M14** | OPEN — recommended as a follow-up |
| **Status after M14-R1** | **CORRECTED** |
| **Action** | The pre-flight now verifies the three privileged role identifiers exist in `roles` and raises an actionable exception otherwise (`infra/postgres/migrations/v3.4/001-separation-of-duties.sql`, Step 1) |
| **Regression test** | `tests/test_m14r1_concurrency_migration_postgres.py::TestMigE07PreflightRoleIdentifiers` — 2 tests (refuses when a privileged role row is missing; accepts a complete `roles` table) |
| **Note** | This was **not** a new feature: it closes the migration's own pre-flight contract, so it is directly related to the previously approved M14 acceptance criteria and is within the permitted correction scope. |

---

## 2. The three unreproduced hypotheses

The M14 document listed three items under the heading
*"The hypotheses — plausible, **not** reproduced"*. Their substance and
their M14-R1 disposition follow.

### 2.1 H-01 — "A role granted *before* the migration may not be reported"

**Original status:** HYPOTHESIS — not reproduced.
**Original substance (verbatim from the M14 document):**

> The pre-flight counts the accounts that hold more than one privileged role
> and the accounts missing the base role. It does not verify that the roles
> table contains all three privileged identifiers. If a database were missing
> the `SECURITY_MANAGER` row, the pre-flight would pass and the application
> would then answer 422 "Role is not configured" on a grant.
>
> *Why it was not reproduced:* the canonical schema seeds all four roles,
> and every audited database had them. *Recommended follow-up:* add a third
> pre-flight condition that asserts the three privileged role identifiers
> exist in `roles`. It is a two-line change and would close the gap.

**M14-R1 disposition:**

| | |
|---|---|
| **Class** | **Confirmed defect** — the gap was real and is now closed |
| **Reproduced?** | **Yes.** The pre-flight was read directly against the migration source and the absence of a `roles` existence check confirmed. A regression test now demonstrates the refusal. |
| **Action** | Implemented. See §1.2. |
| **Evidence** | `04-migration-verification.md` §5 |

**H-01 and E-07 are the same item.** E-07 is the *enhancement* that
closes H-01, the *hypothesis*. Both are resolved.

### 2.2 H-02 — "The `assigned_by` self-reference may be stale"

**Original status:** HYPOTHESIS — not reproduced.
**Original substance (verbatim):**

> `user_roles.assigned_by` is a nullable FK to `users(id)` with
> `ON DELETE SET NULL`. If the granting administrator is deleted, the
> reference becomes `NULL` and the history loses the attribution.
>
> *Why it was not reproduced:* deleting a user is not an M14 operation and
> the behaviour was not exercised. It is noted only because the
> Separation-of-Duties audit trail depends on `assigned_by` for the "who
> granted this privileged role" question.

**M14-R1 re-investigation — source-level:**

| Question | Finding |
|---|---|
| Where is the FK defined? | `infra/postgres/schema-core-v3.4.sql:103` — `assigned_by UUID REFERENCES users(id) ON DELETE SET NULL` (inherited unchanged from v3.3) |
| Is `assigned_by` written on the grant path? | **Yes** — `app/iam.py:326`: `db.add(UserRole(user_id=target.id, role_id=role_id, assigned_by=ctx.user.id))`. The attribution comes from the **server-side authenticated principal**, not from the request body. |
| Is there an endpoint that deletes a user? | **No.** The complete route inventory of `app/iam.py` and `app/auth.py` contains **no** user-deletion endpoint: `GET /users`, `POST /users/{id}/roles`, `DELETE /users/{id}/roles/{role}`, `POST /users/{id}/lock`, `DELETE /users/{id}/lock`, `PUT /users/{id}/mfa`, `GET /audit-logs`, `DELETE /sessions/{id}`. No `DELETE /users/{id}`. |
| Can `assigned_by` be `NULL` today? | **Yes**, by schema design — the column is nullable and the FK action is `ON DELETE SET NULL`. But nothing in the application can trigger it. |

**Disposition:**

| | |
|---|---|
| **Class** | **Out-of-scope risk** |
| **Reproduced?** | **No** — and it is now established *why* it cannot be reproduced through any supported flow: there is no user-deletion endpoint, and user deletion is not an M14 operation. |
| **Status** | **RECORDED, NOT IMPLEMENTED.** Deleting a user is outside the M14 scope and outside the permitted corrections. |
| **Residual risk** | If a future milestone introduces account deletion, the `assigned_by` attribution for historical grants would be silently nulled. The audit trail would lose the "who granted this privileged role" answer for those rows. |
| **Recommendation for the Leader** | Record it against whichever milestone introduces account deletion, and decide there whether `assigned_by` should be `ON DELETE RESTRICT`/`NO ACTION`, or whether the audit entry itself (which is a separate `audit_logs` row and is **not** affected by the FK) is sufficient. Note: the `audit_logs` rows written by `_audit()` already carry the actor, so the *audit trail* survives a hypothetical deletion even though the `user_roles` attribution column would not. |

### 2.3 H-03 — "The Manager's analytics may expose a write path in an unexpected place"

**Original status:** HYPOTHESIS — not reproduced.
**Original substance (verbatim):**

> `app/manager.py` is a **read** facade: all five routes are `GET`. It is
> therefore read-only by construction. But it proxies to the Core and
> Detection services over the internal HTTP boundary, and those services may
> expose write-capable routes behind it.
>
> *Why it was not reproduced:* the facade was read end-to-end during the
> audit and no write verb was found. A live verification with a Manager
> token against the running stack would confirm it definitively.
> *Recommended follow-up:* include this in the M15 live verification pass.

**M14-R1 re-investigation — source-level, both halves of the boundary:**

| Layer | Finding |
|---|---|
| The facade's own routes | `app/manager.py:1787, 1857, 1916, 1992, 2037` — **five** routes, **all** `@router.get`: `/manager/dashboard`, `/manager/trends`, `/manager/alerts`, `/manager/soc-kpi`, `/manager/ml-stats`. There is no `POST`, `PUT`, `PATCH` or `DELETE` route in the file. |
| The internal client | `app/manager_client.py` exposes exactly **one** HTTP primitive — `fetch_internal_json()` at line 166 — and it calls **`client.get(...)`** (line 205). Its two public wrappers, `fetch_detection_analytics()` and `fetch_core_analytics()`, both delegate to it. |
| The HTTP verb inventory in the client | `client.get` is the **only** verb call in the file — there is no `client.post`, `client.put`, `client.patch` or `client.delete`. |
| The proxied upstream paths | `DETECTION_ANALYTICS_PATH` and `CORE_ANALYTICS_PATH` — both analytics **aggregate** reads, reached with `GET` and the internal secret header. |

**Disposition:**

| | |
|---|---|
| **Class** | **Accepted trade-off** (the duplication itself) / the *hypothesis* is **verified as NOT a defect** |
| **Reproduced?** | **No write path exists.** The hypothesis was **disproved** at source level: the facade cannot issue a non-GET request because its only HTTP primitive is `client.get`. |
| **Status** | **H-03 is closed as "not a defect"** for the M14 scope. |
| **Residual limitation** | The verification is **source-level, not live**. The M14 document's recommendation — a live verification with a Manager token against the running stack — was **not** performed in M14-R1, because the live stack was not brought up for the review (see `06-regression-and-scope-verification.md` for the environment). The source-level evidence is strong (the client module contains no write verb at all), but it is a static argument. |
| **Recommendation for the Leader** | Keep E-08 (the live verification) on the M15 live-pass list as an additional confirmation. It is no longer an open *hypothesis* — it is a **live re-confirmation** of a static finding. |

---

## 3. The full disposition table

The Leader's classification scheme is applied to **every** item in the M14
open-findings document.

### 3.1 Confirmed defects

| ID | Substance (one line) | Class | Status after M14-R1 | M14-R1 action |
|---|---|---|---|---|
| **F-01** | The `SECURITY_MANAGER` held the full operational write rights of the SOC | Confirmed defect | **FIXED in M14** | Verified in source (`app/alerts.py:539, 586, 665, 724, 871` — all five write routes are `SOC_ANALYST`-only) and by test |
| **F-02** | Nothing prevented an account from holding two privileged roles | Confirmed defect | **FIXED in M14** | Verified — application check + partial unique index (§3 of `03-invariants-and-concurrency.md`) |
| **F-03** | An administrator could grant a privileged role to themselves | Confirmed defect | **FIXED in M14** | Verified (`app/iam.py:301-310`) |
| **F-04** | A client could forge any timeline lifecycle event | Confirmed defect | **FIXED in M14** | Verified (`app/alerts.py:907-916`, `:918-923`, `:925`) |
| **F-05** | The `SOC_ANALYST` could not read the policies | Confirmed defect | **FIXED in M14** | Verified (`app/detection.py:1349, 1379`; writes untouched at `:1406, :1505, :1579`) |
| **F-06** | The `SECURITY_MANAGER` could not read the administrative audit logs | Confirmed defect | **FIXED in M14** | Verified (`app/iam.py:488`) |
| **F-07** | The frontend admin area was one indivisible section | Confirmed defect | **FIXED in M14** | Verified (`frontend/src/app/router/policy.ts` — `admin-users` split from `audit-logs`) |
| **F-08** | The escalation marker has no writer | Confirmed defect (partially) | **OPEN — Leader decision F-08 applied** | See §3.3 |
| **F-09** | The direct Admin activation path still exists | Confirmed defect (by design) | **DEFERRED to M15** | See §3.3 |
| **F-10** | The direct SOC closure path still exists | Confirmed defect (by design) | **DEFERRED to M16** | See §3.3 |
| **F-11** | The escalation schema constraint and the analytics counter remain | Confirmed observation | **NO ACTION — Leader decision F-11 applied** | See §3.3 |
| **E-07 / H-01** | The pre-flight did not verify the privileged role identifiers | Confirmed defect | **CORRECTED in M14-R1** | §1 |
| **C05/C06-1** | TOCTOU race in the last-active-admin guard | Confirmed defect | **CORRECTED in M14-R1** | `03-invariants-and-concurrency.md` §4 |
| **MIG11-1** | `CREATE INDEX IF NOT EXISTS` is a silent no-op on a wrongly-defined index | Confirmed defect | **CORRECTED in M14-R1** | `04-migration-verification.md` §3 |

### 3.2 Hypotheses

| ID | Class after M14-R1 | Note |
|---|---|---|
| H-01 | **Confirmed defect** → corrected | §2.1 |
| H-02 | **Out-of-scope risk** → recorded, not implemented | §2.2 |
| H-03 | **Accepted trade-off**; the hypothesis was **disproved** at source level; the live confirmation is deferred to M15 | §2.3 |

### 3.3 The Leader's decisions, applied verbatim

| Decision | Instruction | How M14-R1 applied it | Result |
|---|---|---|---|
| **F-08** | Keep `escalated` server-owned. Do **not** introduce a new escalation endpoint. Defer the business decision to M16. | `TimelineEventType.ESCALATED` remains in the vocabulary (`app/alerts.py:84`) and in the **server-owned** set (`app/alerts.py:98`); the client-creatable set is exactly `{note_added}`. **No endpoint was added.** The escalation *feature* remains unavailable — reported, not implemented. | **APPLIED** |
| **F-09** | Defer direct Admin policy activation replacement to M15. | `POST /api/v1/policies/{id}/activate` remains `SECURITY_ADMIN`-only (`app/detection.py:1579`). No approval state, no approval endpoint, no new policy lifecycle state. | **APPLIED** |
| **F-10** | Defer direct SOC alert closure replacement to M16. | `POST /api/v1/alerts/{id}/resolve` remains `SOC_ANALYST`-only (`app/alerts.py:586`). No review endpoint, no review state. | **APPLIED** |
| **F-11** | Preserve historical escalation records and schema compatibility. | `infra/postgres/schema-detection-v3.3.sql` is **unchanged** (byte-identical to HEAD) — the `event_type` CHECK constraint still accepts `'escalated'`. `app/detection_analytics.py:527-533` still counts the historical `escalated` rows. **No historical row was rewritten or deleted.** | **APPLIED** |
| **R-01** | Record administrative-independence risk. Do **not** redesign Manager identity administration. | Recorded in `03-invariants-and-concurrency.md` §5 and in §3.4 below. **No second-approver mechanism, no super-admin role, no role-approval workflow was introduced.** | **APPLIED** |
| **R-02** | Intermediate Manager read-only behavior is intentional. | Recorded as intentional. **See §4 — this is where the M14-R1 report must not overstate.** | **APPLIED** |
| **R-05** | Document migration lock and maintenance requirements. | `04-migration-verification.md` §6.2 documents the `SHARE` lock, the maintenance-window requirement, the reason `CREATE INDEX CONCURRENTLY` was not used, and the advisory-lock distinction. | **APPLIED** |
| **R-06** | Existing centralized frontend authorization is acceptable. The backend remains authoritative. | Not changed. The SoD helpers live in the existing `frontend/src/app/router/policy.ts` (decision I-09); the backend remains the enforcement boundary. | **APPLIED** |

### 3.4 Remaining items

| ID | Class | Status |
|---|---|---|
| **R-01** | Residual risk | **RECORDED** — a single `SECURITY_ADMIN` can still create a second account, grant it a privileged role, and act through it. The SoD rule constrains **one account at a time**, not **one administrator at a time**. **Not redesigned** (Leader decision R-01). Recommended for the M15/M16 review. |
| **R-02** | Residual risk | **RECORDED as intentional** — see §4. |
| **R-03** | Accepted trade-off | The 409 message names the account's existing privileged role. The caller is already a `SECURITY_ADMIN` who may read the user directory and the audit logs, so nothing is disclosed that they could not obtain anyway. **Accepted.** |
| **R-04** | Accepted trade-off | The rule is enforced **per account**, not **per person** — the model has no notion of account ownership. **Accepted.** |
| **R-05** | Accepted trade-off | The index takes a `SHARE` lock during the build → maintenance window. **Accepted and now documented** (§3.3, R-05). |
| **R-06** | Accepted trade-off | The frontend re-states the backend's role tables. **Accepted** (Leader decision R-06). |
| **R-07** | Residual risk | The `escalated` marker has no producer — subsumed by the F-08 decision. **Recorded.** |
| **E-01** | Deferred enhancement | Policy approval workflow and state machine → **M15**. Not implemented. |
| **E-02** | Deferred enhancement | Alert review workflow and Manager closure confirmation → **M16**. Not implemented. |
| **E-03** | Deferred enhancement | The dedicated escalation endpoint → **not** implemented, per decision F-08. Deferred to M16. |
| **E-04** | Deferred enhancement | The user-centric risk profile → a later milestone (D06). |
| **E-05** | Deferred enhancement | The explainable detection output → a later milestone (D07). |
| **E-06** | Deferred enhancement | The second-approver control for a privileged-role grant (R-01) → the M15/M16 review. |
| **E-07** | Deferred enhancement | The missing-privileged-role pre-flight → **CORRECTED in M14-R1** (§1). |
| **E-08** | Deferred enhancement | A live verification of the Manager's analytics as read-only (H-03) → the M15 live pass. See §2.3. |

---

## 4. The Manager role — stated accurately

The Leader's instruction is explicit:

> *"Manager will gain explicit policy-review write access in M15 and
> explicit alert-review write access in M16. Do not describe the final
> Manager role as having no write operations whatsoever."*

**M14-R1 therefore states the Manager's position as follows, and no
further:**

> **In the M14 branch as it stands, the `SECURITY_MANAGER` is read-only
> across the operational and governance surfaces.** It may read alerts,
> evidence, the timeline, policies, the login history, the Manager
> analytics and the administrative audit logs. It may not acknowledge,
> assign, resolve, add a timeline note, request a protective action, or
> create, edit or activate a policy.
>
> **This is an intermediate state, not the final Manager role.** The
> Manager's write surface is the subject of two scheduled milestones:
> **M15** adds the explicit *policy-review* write access and **M16** adds
> the explicit *alert-review* write access (including the final closure
> confirmation, D04). After M16 the Manager is **not** a role without
> write operations — it is the governance role that reviews and
> approves, while the *operational* mutations stay with the SOC.

Concretely, the state after M16 will be:

| Surface | Manager, M14 (this branch) | Manager, M16 (target) |
|---|---|---|
| Alert read (queue, detail, evidence, timeline) | ✔ | ✔ |
| Alert operational mutation (acknowledge / assign / note / protective action) | ✘ 403 | ✘ 403 (remains the SOC's) |
| Alert **review** write (review, final closure confirmation — D04) | ✘ (the workflow does not exist) | ✔ **new in M16** |
| Policy read | ✔ | ✔ |
| Policy **review** write (review / approve — D02) | ✘ (the workflow does not exist) | ✔ **new in M15** |
| Policy direct create / edit / activate | ✘ 403 | ✘ 403 (replaced by the M15 approval workflow) |
| Audit log read | ✔ | ✔ |
| IAM administration | ✘ 403 | ✘ 403 |

**No part of the M14-R1 work changed any of these.** M14-R1 verified them
and recorded them.

---

## 5. Task F verdict

| Item | Result |
|---|---|
| `docs/v3.4/M14/07-open-findings-and-decisions.md` read in full | **PASS** |
| Exact substance of E-07 provided | **PASS** — §1 |
| Exact substance of the three unreproduced hypotheses provided | **PASS** — §2 |
| Every item classified with the Leader's five classes | **PASS** — §3 |
| F-08 applied — `escalated` stays server-owned, no escalation endpoint | **PASS** — §3.3 |
| F-09 applied — direct Admin activation deferred to M15 | **PASS** |
| F-10 applied — direct SOC closure deferred to M16 | **PASS** |
| F-11 applied — historical escalation records and schema preserved | **PASS** |
| R-01 applied — administrative-independence risk recorded, not redesigned | **PASS** — §3.4 |
| R-02 applied — Manager read-only behaviour recorded as intentional | **PASS** — §4 |
| R-05 applied — migration lock and maintenance requirements documented | **PASS** |
| R-06 applied — centralized frontend authorization kept, backend authoritative | **PASS** |
| Manager's final role described as having no writes whatsoever | **NOT DONE** — §4 states the M15/M16 write access explicitly |
| Any M15/M16 implementation started | **NO** |
