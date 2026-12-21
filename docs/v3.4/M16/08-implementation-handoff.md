# M16 — 08 — Implementation Handoff

## What changed

| File | Change |
|---|---|
| `app/models.py` | `AlertInvestigation`, `AlertReview`, `AlertActionOperation`; extended `Alert`, `AlertTimeline` |
| `app/alert_governance.py` | lifecycle service (lock with `populate_existing`, ownership, conditional assign `UNSET`, submit, review) |
| `app/alerts.py` | routes, schemas, disabled resolve, 3-phase lease/fencing-token protective actions, `model_fields_set` conditional assign |
| `app/cors_config.py` | `expose_headers` for `X-Sentinel-Operation-State`, `X-Sentinel-Operation-Id`, `X-Sentinel-Refusal-Reason` |
| `app/internal_client.py` | typed `ActionOutcome` with `unknown` |
| `app/detection_analytics.py` | canonical 7-status list |
| `infra/postgres/schema-detection-v3.4.sql` | 13-table canonical schema |
| `infra/postgres/migrations/v3.4/003-alert-investigation-governance.sql` | migration (incl. `alert_action_operations`) |
| `frontend/src/types/api.ts`, `lib/api/endpoints.ts`, `lib/api/alertMutations.api.ts`, `lib/errors.ts` | API layer, header sync & `refusalReason` |
| `frontend/src/features/alerts/components/{SocInvestigationPanel,ManagerReviewPanel,AlertActionPanel}.tsx` | UI, assign snapshot & 5-group error contract |
| `frontend/src/features/alerts/pages/AlertDetailPage.tsx` | wiring |
| `tests/test_m16_*.py`, `tests/test_postgres_bootstrap.py`, `tests/test_full_system_e2e.py`, `frontend/.../alertGovernance.test.tsx`, `frontend/.../alertMutations.test.tsx` | acceptance & trigger/table parity |
| `frontend/e2e/{e2e-04-actions,e2e-12-m16-governance}.spec.ts`, `frontend/e2e/support/fixtureBridge.ts`, `scripts/e2e_fixtures.py` | independent BrowserContext E2E-12, D11 interception, read-only admin status check & fresh-event E2E-04 |
| `scripts/ci_bootstrap*.sh`, `scripts/demo_stack.sh`, `scripts/entdemo_stack.sh`, `scripts/deploy_local.sh`, `scripts/deploy_verify.py`, `infra/postgres/init/00-init-databases.sh`, `tests/test_postgres_topology.py` | 10→13 / 26→29 |

## Running it

```bash
# backend
python3 -m pytest tests/ -q
# backend with PostgreSQL (disposable databases)
POSTGRES_HOST=127.0.0.1 M14_ALLOW_DISPOSABLE_DATABASES=1 python3 -m pytest tests/ -q
# frontend
cd frontend && npx tsc -b --noEmit && npx vitest run
```

## Deployment order

1. Apply the Core/Detection schema or migration 003.
2. Deploy the backend (the resolve route answers 410 immediately).
3. Deploy the frontend.

An old frontend against the new backend still works for reads; its resolve
button receives 410 and shows the backend's message.

## Rollback

See `docs/v3.4/M16/09-open-findings-and-decisions.md` §Rollback. The additive
columns are kept; the governance tables are dropped only when no governed alert
exists.
