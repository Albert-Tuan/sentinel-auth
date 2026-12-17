# M16 — 08 — Implementation Handoff

## What changed

| File | Change |
|---|---|
| `app/models.py` | `AlertInvestigation`, `AlertReview`; extended `Alert`, `AlertTimeline` |
| `app/alert_governance.py` | new: the lifecycle service (lock, ownership, submit, review) |
| `app/alerts.py` | routes, schemas, disabled resolve, operation-identity actions |
| `app/internal_client.py` | typed `ActionOutcome` with `unknown` |
| `app/detection_analytics.py` | canonical 7-status list |
| `infra/postgres/schema-detection-v3.4.sql` | 12-table canonical schema |
| `infra/postgres/migrations/v3.4/003-alert-investigation-governance.sql` | migration |
| `frontend/src/types/api.ts`, `lib/api/endpoints.ts`, `lib/api/alertMutations.api.ts`, `lib/errors.ts` | API layer |
| `frontend/src/features/alerts/components/{SocInvestigationPanel,ManagerReviewPanel}.tsx` | UI |
| `frontend/src/features/alerts/pages/AlertDetailPage.tsx` | wiring |
| `tests/test_m16_*.py`, `frontend/.../alertGovernance.test.tsx` | acceptance |
| `scripts/ci_bootstrap*.sh`, `infra/postgres/init/00-init-databases.sh`, `tests/test_postgres_topology.py` | 10→12 / 26→28 |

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
