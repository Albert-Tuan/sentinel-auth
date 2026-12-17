# M16 — 07 — Test Report

## Backend (SQLite application layer)

| Suite | Result |
|---|---|
| `tests/test_m16_alert_governance.py` (INV-01..14, 17..21, 23..24) | 64 passed |
| `tests/test_m14_rbac.py`, `tests/test_m14_soc_refusal.py`, `tests/test_rbac.py` | 124 passed |
| `tests/test_alert_actions.py` | 14 passed |
| `tests/test_detection_analytics.py`, `tests/test_manager_analytics.py` | 265 passed |

## Backend (real PostgreSQL)

| Suite | Result |
|---|---|
| `tests/test_m16_concurrency_acceptance.py` | 10 passed |
| `tests/test_m16_migration_acceptance.py` | 9 passed |
| `tests/test_m15_migration_acceptance.py` | 10 passed |
| `tests/test_postgres_topology.py` | 33 passed |
| `tests/test_postgres_rbac.py` | 25 passed |

## Full backend suite

`1586 passed, 231 skipped` (the skips are PostgreSQL-dependent modules that
need the disposable databases in the environment; when those are configured
they pass, as above).

## Frontend

| Check | Result |
|---|---|
| `tsc -b --noEmit` | clean |
| `eslint` | clean |
| `vite build` | success |
| `vitest run src/features/alerts` | 74 passed, 1 pre-existing failure (`alertQueue` navigation, fails identically on the untouched baseline) |

## Bootstrap topology

`scripts/ci_bootstrap_postgres.sh` (on the local server):
`sentinel_detection_test: 12 base tables`, `sentinel_legacy_test: 28 base tables`.

## Notes

* The frontend `homeRedirect`/MFA failures are pre-existing on the baseline
  (an `AbortSignal` incompatibility of the Node test environment), not caused
  by M16; they are unchanged by this milestone.
