# M14 Final Acceptance Gate

**Status:** ACCEPTED for M14 handoff; M15 gate remains **CLOSED**.

**Branch:** `fix/admin-account-lock`

**Scope:** M14 Final Gate only. No M15–M20 implementation, commit, push, or deployment was performed.

## 1. Baseline and attribution

The pre-Final-Gate baseline was captured in `/tmp/m14fg_evidence/00-baseline.txt` before Final Gate edits. Existing tracked and untracked work was preserved. The working tree already contained M14/M14-R1/M14-R2 changes and approved M15 design material; this report does not rewrite historical reports.

## 2. FG-01 — exact database ownership safety

Implemented and verified in `tests/owned_postgres.py`:

- Ownership is proven by an exact parameterized owner-token query.
- Ownership is checked after creation and immediately before cleanup.
- No connection termination occurs before ownership is proven.
- Pre-existing database names are never dropped to resolve collisions.
- Generated names preserve the unique `_m14r2_<token>` suffix and fit PostgreSQL's 63-byte identifier limit.
- Identifiers are safely quoted.
- Setup failures produce an explicit `OwnershipNotEstablishedError` and truthful orphan report.
- Destructive operations require the explicitly authorized disposable, loopback PostgreSQL environment.
- The corrected pre-existing-database test no longer performs a pre-creation `DROP DATABASE`.

Acceptance tests: `FG-OWN-01` through `FG-OWN-09` passed.

## 3. FG-02 — D11 last active admin protection

Implemented across the protective-action boundary:

- Shared guard and fixed advisory-lock protocol live in `app/admin_guard.py`.
- `app/iam.py` re-exports the guard protocol for compatibility.
- IAM and Core internal `LOCK_USER` acquire the transaction advisory lock, refresh state, evaluate the last-active-admin rule, and refuse before mutation, session revocation, audit, or commit.
- Refusals return HTTP 409 with `X-Sentinel-Refusal-Reason: LAST_ACTIVE_ADMIN` and the existing human-readable detail.
- Detection preserves refusal status, reason, detail, and `ActionOutcome.refused`; it does not misclassify refusal as applied or network failure.
- SOC timeline records a `NOTE_ADDED` refusal message.
- Frontend renders `HÀNH ĐỘNG BỊ TỪ CHỐI` rather than success for the refusal.

Acceptance tests: `D11-TEST-01` through `D11-TEST-16` passed, including real PostgreSQL concurrency and waiting-state refresh tests.

## 4. Regression results

### M14 PostgreSQL acceptance suites

```text
python3 -m pytest tests/test_m14r1_concurrency_migration_postgres.py tests/test_m14r2_corrections_postgres.py tests/test_m14_final_gate_postgres.py -q --tb=short
98 passed in 22.82s
```

### Full backend suite

```text
python3 -m pytest tests/ -q --tb=short
1485 passed, 59 skipped in 156.63s
```

The skipped tests are environment-dependent tests excluded by the repository's existing PostgreSQL/demo prerequisites; no test was reported as passed without execution.

### Frontend baseline

Captured Node 22.23.1 evidence in `/tmp/m14fg_evidence/17-frontend-node22-final.txt` records:

```text
20 test files passed
295 tests passed
```

The same baseline also recorded clean typecheck, lint, and production build. Under the currently active Node `v24.22.1`, a fresh Vitest run produced `278 passed, 17 failed` with cross-test/runtime `AbortSignal` errors and redirect/auth fixture failures; this is recorded in `/tmp/m14fg_evidence/06-frontend-vitest.txt` and is not attributed to the M14 implementation. Typecheck, lint, and build pass under the current runtime:

```text
npm run typecheck  # exit 0
npm run lint       # exit 0
npm run build      # exit 0
```

## 5. Acceptance disposition

| Area | Result | Evidence |
|---|---|---|
| FG-OWN-01..09 | PASS | `tests/test_m14_final_gate_postgres.py`, 9 tests |
| D11-TEST-01..16 | PASS | `tests/test_m14_final_gate_postgres.py`, 19 tests including concurrency/static checks |
| M14-R1/R2 regression | PASS | 70 tests in combined run |
| Full backend regression | PASS | 1485 passed, 59 skipped |
| Frontend typecheck | PASS | `/tmp/m14fg_evidence/07-frontend-typecheck.txt` |
| Frontend lint | PASS | `/tmp/m14fg_evidence/08-frontend-lint.txt` |
| Frontend production build | PASS | `/tmp/m14fg_evidence/09-frontend-build.txt` |
| Frontend Vitest Node 22 baseline | PASS | `/tmp/m14fg_evidence/17-frontend-node22-final.txt` |
| Fresh frontend Vitest under Node 24 | BLOCKED/ENVIRONMENT | `/tmp/m14fg_evidence/06-frontend-vitest.txt` |

## 6. Scope confirmation and limitations

- M15–M20 were not implemented.
- No new roles, overrides, scoring changes, ML changes, or IAM provisioning redesign were introduced by this Final Gate.
- No commit, push, or deployment was performed.
- The remaining frontend verification limitation is the runtime mismatch: the reproducible baseline is Node 22.23.1, while the current shell resolves Node 24.22.1.

## 7. Final handoff

The Final Gate evidence, report, manifest, and SHA-256 checksums are packaged as:

`/tmp/sentinel-m14-final-gate-review.tar.gz`
