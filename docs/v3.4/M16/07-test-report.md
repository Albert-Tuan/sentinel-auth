# M16 — 07 — Test Report

All counts below are from the M16-R2 run on the local disposable PostgreSQL
matrix (`POSTGRES_HOST=127.0.0.1`, `M14_ALLOW_DISPOSABLE_DATABASES=1`).

## Backend (SQLite application layer)

| Suite | Result |
|---|---|
| `tests/test_m16_alert_governance.py` (INV-01..14, 17..21, 23..24) | 75 passed |
| `tests/test_m14_rbac.py`, `tests/test_m14_soc_refusal.py`, `tests/test_rbac.py` | passed |
| `tests/test_alert_actions.py` | passed |
| `tests/test_detection_analytics.py`, `tests/test_manager_analytics.py` | 202 passed |

## Backend (real PostgreSQL)

| Suite | Result |
|---|---|
| `tests/test_m16_concurrency_acceptance.py` | 20 passed (5 route-level tests on real FastAPI + PostgreSQL) |
| `tests/test_m16_migration_acceptance.py` | 14 passed |
| `tests/test_m15_migration_acceptance.py` | passed |
| `tests/test_postgres_topology.py` | passed |
| `tests/test_postgres_rbac.py` | passed |

## Full backend suite

`1810 passed, 58 skipped` (the skips are PostgreSQL-dependent modules that
report NOT RUN when the disposable databases are not configured; they pass
when the environment is complete, as above).

## Frontend

| Check | Result |
|---|---|
| `tsc -b --noEmit` | clean |
| `tsc --noEmit -p tsconfig.e2e.json` | clean |
| `eslint` | clean |
| `vite build` | success |
| `vitest run` (all) | 334 passed (23 files) |

## Bootstrap topology

`sentinel_core`: 13 base tables. `sentinel_detection`: 12 base tables
(includes `alert_investigations`, `alert_reviews`). `sentinel_ml`: 3 base
tables + the `local_ml_stats` view. Combined legacy database: 28 base tables.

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
| INV-24 | M14/M15 and unrelated contracts remain protected | full backend suite (1810 passed) |

## Notes

* The frontend `homeRedirect`/MFA failures seen on the baseline (an
  `AbortSignal` incompatibility of the Node test environment) are pre-existing
  and not caused by M16.
* Operation identity is registered by the `action_attempted` timeline event,
  protected by the partial unique index `uq_alert_timeline_operation`
  (`(alert_id, operation_id)` where `event_type = 'action_attempted'`): a
  concurrent duplicate delivery loses the insert instead of enforcing twice.
* The action route answers with a machine-readable operation state
  (`X-Sentinel-Operation-State`: `applied` | `already_applied` |
  `in_progress` | `refused` | `failed` | `unknown` | `operation_conflict`),
  so the SOC UI never has to parse a human message to tell a business
  refusal from a network failure. The client keeps the operation id only for
  an uncertain outcome (`unknown` / `in_progress` / no answer) and releases
  it after a definitive end.
* The investigation snapshot records the round it belongs to: the round is
  passed to `_alert_evidence_snapshot` explicitly, because
  `alert.investigation_round` still holds the PREVIOUS round at submission
  time (the off-by-one that made round 1 record round 0).
