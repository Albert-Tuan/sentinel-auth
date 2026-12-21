# M16 — 07 — Test Report

All counts below are from the M16-R3 verification on GitHub Actions CI run
[`50885495219`](https://github.com/Albert-Tuan/sentinel-auth/actions/runs/50885495219)
(code SHA `21be4732286a29b4c8d09f4ab5b0c29aeedd0e87`, disposable PostgreSQL 16
SCRAM + Redis 7 + real Chromium).

## Backend (SQLite application layer)

| Suite | Result |
|---|---|
| `tests/test_m16_alert_governance.py` (INV-01..14, 17..21, 23..24, R3-02/03/04) | 83 passed |
| `tests/test_m14_rbac.py`, `tests/test_m14_soc_refusal.py`, `tests/test_rbac.py` | passed |
| `tests/test_alert_actions.py` | passed |
| `tests/test_detection_analytics.py`, `tests/test_manager_analytics.py` | 202 passed |

## Backend (real PostgreSQL)

| Suite | Result |
|---|---|
| `tests/test_m16_concurrency_acceptance.py` | 25 passed (8 route-level tests on real FastAPI + PostgreSQL) |
| `tests/test_m16_migration_acceptance.py` | 14 passed |
| `tests/test_m15_migration_acceptance.py` | passed |
| `tests/test_postgres_topology.py` | passed |
| `tests/test_postgres_bootstrap.py` | passed |
| `tests/test_postgres_rbac.py` | passed |

## Full CI backend & smoke matrix

| Job | Result |
|---|---|
| `Test & Smoke (py3.11)` | **2081 passed, 0 failed, 0 skipped** (6 warnings) · `m10_http_smoke.py`: **79 passed, 0 failed** |
| `Test & Smoke (py3.12)` | **2081 passed, 0 failed, 0 skipped** (6 warnings) · `m10_http_smoke.py`: **79 passed, 0 failed** |

## Frontend & Browser E2E

| Check | Result |
|---|---|
| `tsc -b --force` | clean |
| `tsc --noEmit -p tsconfig.e2e.json` | clean (verified locally) |
| `eslint` | clean |
| `vite build` | success |
| `Frontend (unit & build)` (`vitest run`) | **339 passed (23 files)** |
| `Frontend (real HTTP integration)` | **50 passed (3 files)** |
| `Browser E2E (real Chromium)` | **29 passed** (`e2e-04` and `e2e-12` passed on first attempt) |

## Bootstrap topology

`sentinel_core`: 13 base tables. `sentinel_detection`: 13 base tables
(includes `alert_investigations`, `alert_reviews`, `alert_action_operations`).
`sentinel_ml`: 3 base tables + the `local_ml_stats` view. Combined legacy
database: 29 base tables.

## Acceptance matrix (INV-01..24)

| INV | Contract | Where it is proven |
|---|---|---|
| INV-01 | New alerts begin `open`, no fabricated investigation/review | `test_m16_alert_governance.py::TestInv01InitialState` |
| INV-02 | SOC acknowledges and assigns an eligible alert | `test_m16_alert_governance.py::TestInv02AcknowledgeAssign` |
| INV-03 | Only the assigned eligible SOC starts/edits/submits | `test_m16_alert_governance.py::TestInv03Ownership` |
| INV-04 | Mandatory evidence and conclusion validation | `test_m16_alert_governance.py::TestInv04Validation` |
| INV-05 | Submitted snapshot is immutable and complete (F-M16-03) | `TestInv05Immutability`, `TestInv05SnapshotCompleteness` |
| INV-06 | SOC cannot resolve/close an unreviewed alert | `test_m16_alert_governance.py::TestInv06NoDirectClosure` |
| INV-07 | Only Manager approves or requests reinvestigation | `test_m16_alert_governance.py::TestInv07ManagerOnlyReview` |
| INV-08 | Manager cannot edit the SOC investigation | `test_m16_alert_governance.py::TestInv08ManagerHasNoSocControls` |
| INV-09 | Self-review refused by durable account identity | `test_m16_alert_governance.py::TestInv09NoSelfReview` |
| INV-10 | Confirmed attack closes as `resolved` | `test_m16_alert_governance.py::TestInv10ConfirmedAttack` |
| INV-11 | False positive closes as `false_positive` | `test_m16_alert_governance.py::TestInv11FalsePositive` |
| INV-12 | Insufficient evidence is neither attack nor FP | `test_m16_alert_governance.py::TestInv12InsufficientEvidence` |
| INV-13 | Reinvestigation preserves evidence, needs a new round | `test_m16_alert_governance.py::TestInv13Reinvestigation` |
| INV-14 | Stale/mismatched/cross-alert references error | `test_m16_alert_governance.py::TestInv14References` |
| INV-15 | Concurrent lifecycle operations stay consistent | `test_m16_concurrency_acceptance.py` (PostgreSQL) |
| INV-16 | Failed transactions leave no partial state | `test_m16_concurrency_acceptance.py` (PostgreSQL) |
| INV-17 | Protective actions stay immediate | `TestInv17ImmediateActions` |
| INV-18 | Enforcement evidence distinguishes applied/refused/failed/unknown | `TestInv18EnforcementOutcomes`, `test_m16_concurrency_acceptance.py` |
| INV-19 | Same-operation retries idempotent; new operations possible | `TestInv19OperationIdentity`, `test_m16_concurrency_acceptance.py` (operation identity) |
| INV-20 | D11 refusal propagates without false enforcement | `TestInv20D11Propagation` |
| INV-21 | Timeline/closure attribution is authentic | `TestInv21TimelineAuthenticity` |
| INV-22 | Legacy migration preserves history, fabricates no approval | `test_m16_migration_acceptance.py` |
| INV-23 | Frontend/analytics reflect lifecycle, permissions, conclusions | `manager.test.tsx`, `alertMutations.test.tsx`, `test_detection_analytics.py`, `test_manager_analytics.py` |
| INV-24 | M14/M15 and unrelated contracts remain protected | CI `50885495219`: Py3.11 **2081 passed, 0 skipped** · Py3.12 **2081 passed, 0 skipped** |

## M16-R3 remediation matrix (R3-01..04)

| Item | Contract | Where it is proven |
|---|---|---|
| R3-01 | Atomic claim, TTL lease & monotonic `claim_token` fencing (`alert_action_operations`), exact `23505` constraint match, safe 500 on unexpected `IntegrityError` | `test_m16_concurrency_acceptance.py::test_route_*` (8 tests), `test_m16_alert_governance.py::TestR3ConditionalAssignmentAndHeaders::test_unexpected_integrity_error_rolls_back_and_skips_core` |
| R3-02 | `model_fields_set` (`UNSET` sentinel) conditional assign under `FOR UPDATE` + `populate_existing()`; dialog snapshots `{ alertId, expectedAssignedToId }` | `test_two_soc_assign_expecting_null_exactly_one_wins`, `test_two_soc_assign_expecting_old_uuid_exactly_one_wins`, `TestR3ConditionalAssignmentAndHeaders::test_assign_*`, `alertMutations.test.tsx` |
| R3-03 | CORS `expose_headers`, synced action headers (incl. `LAST_ACTIVE_ADMIN` replay), 5-group UI error contract (missing-state 409/502 stays unknown) | `TestR3ConditionalAssignmentAndHeaders::test_action_*`, `test_cors_exposes_sentinel_operation_headers_for_allowlisted_origin_only`, `alertMutations.test.tsx` |
| R3-04 | Independent 2-context `e2e-12` (immutable snapshots + D11 interception + read-only admin status), fresh-event `e2e-04`, RBAC doc fix (`SECURITY_ADMIN` denied) | `e2e-12-m16-governance.spec.ts`, `e2e-04-actions.spec.ts`, `test_security_admin_cannot_read_investigations_or_reviews`, `docs/v3.4/M16/02-state-machine-and-rbac.md` |

## Notes

* Local Docker daemon was unavailable during the R3 session, so PostgreSQL 16,
  Redis 7, real HTTP integration, and Chromium E2E were verified on GitHub
  Actions run `50885495219` (code SHA `21be4732286a29b4c8d09f4ab5b0c29aeedd0e87`).
  A local `--repeat-each=3` pass for `e2e-04` and `e2e-12` was NOT run in this
  environment.
* Operation identity and ownership live in `alert_action_operations`
  (`uq_alert_action_operations_key`, lease TTL + monotonic `claim_token`
  fencing); `alert_timeline` remains append-only with the partial unique index
  `uq_alert_timeline_operation` as an additional registration backstop.
* The action route exposes machine-readable headers
  (`X-Sentinel-Operation-State`, `X-Sentinel-Operation-Id`,
  `X-Sentinel-Refusal-Reason`) on same-origin and allow-listed cross-origin
  responses (via CORS `expose_headers`). The client treats a 409/502 without
  `X-Sentinel-Operation-State` as uncertain (retains `operation_id`) and only
  concludes `refused`/`failed`/`operation_conflict` when the contract confirms it.
* The investigation snapshot records the round it belongs to: the round is
  passed to `_alert_evidence_snapshot` explicitly, because
  `alert.investigation_round` still holds the PREVIOUS round at submission
  time (the off-by-one that made round 1 record round 0).
