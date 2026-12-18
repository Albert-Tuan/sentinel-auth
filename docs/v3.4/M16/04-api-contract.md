# M16 — 04 — API Contract

All paths are relative to `/api/v1`.

## Investigation lifecycle (SOC)

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/alerts/{id}/acknowledge` | `{notes?}` | `AlertItem` |
| POST | `/alerts/{id}/assign` | `{assigned_to_id, notes?}` | `AlertItem` |
| POST | `/alerts/{id}/start-investigation` | – | `AlertItem` |
| POST | `/alerts/{id}/submit-review` | `InvestigationSubmitRequest` | `InvestigationItem` |

```json
{
  "summary": "string (1..8000)",
  "reasoning": "string (1..20000)",
  "proposed_conclusion": "confirmed_attack | false_positive | insufficient_evidence",
  "no_action_rationale": "string | null (required when no protective action was taken)"
}
```

## Manager review

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/alerts/{id}/approve` | `InvestigationReviewRequest` | `ReviewItem` |
| POST | `/alerts/{id}/request-reinvestigation` | `ReinvestigationRequest` | `ReviewItem` |

```json
// approve
{ "investigation_id": "uuid", "comment": "string | null", "residual_risk_accepted": false }
// request-reinvestigation
{ "investigation_id": "uuid", "reason": "string (mandatory)" }
```

## Reads

| Method | Path | Response |
|---|---|---|
| GET | `/alerts/{id}/investigations` | `InvestigationItem[]` (oldest first) |
| GET | `/alerts/{id}/reviews` | `ReviewItem[]` (oldest first) |

## Protective action

`POST /alerts/{id}/actions` with `{action, reason, operation_id?}` returns:

```json
{ "status": "...", "action": "LOCK_USER", "details": {...},
  "enforcement": "applied", "operation_id": "op-..." }
```

| HTTP | `enforcement` | Meaning |
|---|---|---|
| 200 | `applied` | Core applied it |
| 409 | `refused` | Core refused on business grounds (e.g. D11) |
| 502 | `failed` | Core definitively did not apply it |
| 504 | `unknown` | The outcome could not be established; retry with the SAME `operation_id` (`X-Sentinel-Operation-Id` header) |

## Deprecated

`POST /alerts/{id}/resolve` → **410 Gone** with an explanatory `detail`. It never
closes an alert.

## Error contract

| Case | Status |
|---|---|
| malformed UUID | 422 |
| nonexistent investigation | 404 |
| stale / cross-alert / already-reviewed investigation | 409 |
| wrong owner | 403 |
| self-review | 403 |
| invalid conclusion / empty mandatory field | 422 |
| insufficient evidence without residual-risk acceptance | 422 |
