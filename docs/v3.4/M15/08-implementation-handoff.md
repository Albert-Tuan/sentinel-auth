# M15 — 08 — Implementation Handoff

> **Milestone:** M15 — Policy Governance, Independent Approval and Controlled Activation
> **Branch:** `feature/v3.4-m15-policy-governance`
> **Base:** `dev` @ `22546b1`
> **Date:** 2026-12-15
> **Status of the M15 implementation gate:** **COMPLETE** on the branch

---

## 1. What was built

### 1.1 The lifecycle state machine

`policies.status` is the lifecycle:

```
draft ──submit──▶ pending_review ──approve──▶ approved ──activate──▶ active
  ▲                    │                                            │
  │                    └──request changes──▶ changes_requested      │
  └──────────edit──────────────────────────────┘                    ▼
                                                       the previous active is superseded
```

`status_source` records the provenance and is server-owned:
`lifecycle` (normal), `legacy_active` (migrated v3.3 active row) and
`bootstrap` (the default-policy seed). No API route can assign it, and no
`policy_reviews` row is ever created for a legacy or bootstrap policy.

`approval_state` is **derived from the review history** and is never a
second copy of `status`: a bootstrap policy is `active` and
`never_reviewed` at the same time.

### 1.2 The tables

| Table | Purpose |
|---|---|
| `policy_revisions` | the immutable snapshot of each submission, with a server-computed `content_hash` |
| `policy_reviews` | the Manager decision, one final decision per revision (`UNIQUE (revision_id)`) |
| `policy_governance_events` | the authoritative governance audit, written in the same transaction as the mutation |

### 1.3 The routes

| Route | Role | Guard |
|---|---|---|
| `POST /policies/{id}/submit` | `SECURITY_ADMIN` | a mandatory change reason; creates the revision |
| `POST /policies/{id}/approve` | `SECURITY_MANAGER` | `expected_revision_id`; not the author, not the submitter |
| `POST /policies/{id}/request-changes` | `SECURITY_MANAGER` | `expected_revision_id`; a mandatory comment |
| `POST /policies/{id}/activate` | `SECURITY_ADMIN` | an approved revision whose hash still matches |
| `GET /policies/{id}/revisions` | any policy reader | the immutable trail |
| `GET /policies/{id}/reviews` | any policy reader | the review history |

The activation keeps the legacy route, method and response keys
(`status`, `version`) and only changes the precondition (M14 F-09).

### 1.4 The activation lock

`_POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002` is a **Detection** advisory lock
(the Core key `0x5E0D0001` is never reused). The lock order is
`L0` advisory → `L1` policy row → `L2` revision row → `L3` the fresh active
row, because READ COMMITTED lets a waiting `SELECT … FOR UPDATE … WHERE
is_active = TRUE` return no row, and there is no lock at all when the
active slot is empty.

### 1.5 The schema and the migration

- `infra/postgres/schema-detection-v3.4.sql` — the fresh install (10 tables).
- `infra/postgres/migrations/v3.4/002-policy-governance.sql` — the migrated
  schema: pre-flight → DDL → catalogue verification → COMMIT → rollback
  note. The pre-flight refuses on four incompatible-data conditions rather
  than guessing.

Both were verified to produce the same catalogue.

### 1.6 The frontend

- `policyLifecycle.ts` mirrors the lifecycle for display only; it never
  widens a permission.
- `approvalBadge()` maps `legacy_active`/`bootstrap` to `KẾ THỪA`/`KHỞI TẠO`,
  so a bootstrap policy is never rendered as human-approved (B-08).
- The detail page has the Submit (Admin), Review (Manager) and Activate
  (Admin) actions, each with a confirmation, plus the revision and review
  history pages.
- The list page has the six-state filter; the Manager's default filter is
  the pending-review queue.
- The editor is read-only outside `draft`/`changes_requested`/`approved`.
- The submit body carries the mandatory `expected_updated_at` concurrency
  token (the policy's `updated_at`); a stale token is a **409** and a
  missing one a **422** (M15-R1, F-M15-02).
- An approved policy stays editable: a no-op edit keeps the approval, and a
  meaningful edit returns it to draft and invalidates the approval
  (M15-R1, F-M15-01).

---

## 2. What was deliberately NOT built

Per the Leader's decisions and the M15 scope:

- no immutability triggers (B-04) — the direct-SQL limitation is documented
  as F-11 in `09-open-findings-and-decisions.md`;
- no mandatory re-review on a baseline change (B-01) — the comparison
  baseline is exposed instead;
- no second approver or quorum (B-07) — F-06 stays open;
- no outbox, no broker, no retry for the cross-context audit copy (F-08);
- no Policy Simulation Engine, no new services or dependencies;
- no M16 work.

---

## 3. Environment notes

- The local PostgreSQL instance is shared. The browser E2E was run
  against the demo databases (`sentinel_core_demo`,
  `sentinel_detection_demo`, `sentinel_ml_demo`) on port 5432, with a local
  Redis on 56379 and the SMTP sink on 51025.
- The frontend unit failures in §3 of `07-test-report.md` are pre-existing
  on `dev` (Node v24 / jsdom `AbortSignal`), not M15 regressions.

---

## 4. Where the work is

| Commit | Content |
|---|---|
| `acf96c2` | detection schema v3.4 and the governance migration |
| `73939d5` | the lifecycle, revisions, review and activation |
| `8ef396a` | the direct-activation tests reconciled with the flow |
| `485c062` | acceptance, invariants and schema-parity coverage |
| `f7d7c11` | bootstrap paths, table counts and PostgreSQL concurrency evidence |
| `92e40f3` | edits confined to the lifecycle, canonical hash |
| `cab5202` | the frontend governance workflow |
| `e8d626e` | the PostgreSQL policy suites reconciled |
| `0e6bac0` | provenance badges, never status-driven |
| `fd8647e` | the browser E2E reconciled with the governed activation |
| `b57b226` | the M15 documentation |
| `8fa8db3` | raw policy writes kept consistent with the lifecycle |
| `145cd6a` | the bootstrap policy restored after the analytics seed |
| `26a4f97` | the bootstrap policy kept after the activation race |
| `cbf0e46` | **M15-R1** — restore approval invalidation and submit concurrency (F-M15-01, F-M15-02) |
| `799d76e` | **M15-R1** — complete PostgreSQL concurrency and migration acceptance (F-M15-03, F-M15-04) |
| `983833e` | **M15-R1** — complete governance evidence and review accuracy (F-M15-05, F-M15-06) |
| `fix(m15): finalize governance error handling and acceptance evidence` | **M15 final gate** — SQLSTATE-classified commit errors, approval-state order, T5/T6/T6b/T14/T17/T18/T16 corrections, owned database for the lock module, restored POL matrix |

## 5. Final gate (2026-12-16)

- **Error boundary.** The commit of every governance mutation is classified
  by SQLSTATE: `23505 / 23P01 / 40001 / 40P01` → **409**; anything else
  (FK/CHECK violation, connection loss, uncertain commit) → a safe **5xx**
  that never claims the durable state is unchanged. The create/edit race
  contracts keep their accepted 409.
- **Approval state.** `pending` is now checked before "no reviews", so the
  first submitted revision is `pending`, not `never_reviewed`.
- **Frontend.** The detail page shows the informational baseline change even
  when `comparison_baseline` is null; it never requires a re-review.
- **Evidence.** T-scenarios corrected in `07-test-report.md` §3; the POL
  matrix is restored to the original acceptance meanings in §2.

The PR targets `dev`. Nothing was merged and nothing was deployed.
