# M16 — 04 — API Contract

All paths are relative to `/api/v1`.

## Investigation lifecycle (SOC)

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/alerts/{id}/acknowledge` | `{notes?}` | `AlertItem` |
| POST | `/alerts/{id}/assign` | `{assigned_to_id, notes?, expected_assigned_to_id?}` | `AlertItem` |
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
  "enforcement": "applied", "operation_id": "op-...",
  "operation_state": "applied" }
```

Every response exposes `X-Sentinel-Operation-Id`,
`X-Sentinel-Operation-State` (and `X-Sentinel-Refusal-Reason` on refusal),
including cross-origin responses from allow-listed origins via CORS
`expose_headers`.

| HTTP | `enforcement` / `operation_state` | Meaning |
|---|---|---|
| 200 | `applied` / `applied` | Core applied it |
| 200 | `applied` / `already_applied` | Idempotent replay (`details.deduplicated = true`) |
| 409 | `in_progress` | Another active lease owns `(alert_id, operation_id)`; keep ID and retry later |
| 409 | `operation_conflict` | `operation_id` was already bound to a different action/target |
| 409 | `refused` / `refused` | Core refused on business grounds (e.g. D11 `LAST_ACTIVE_ADMIN`, preserved on replay) |
| 502 | `failed` / `failed` | Core definitively did not apply it |
| 504 | `unknown` / `unknown` | The outcome could not be established; retry with the SAME `operation_id` |

For `POST /alerts/{id}/assign`, `expected_assigned_to_id` uses
`model_fields_set` semantics:

* omitted -> backward-compatible unconditional assignment;
* explicit `null` -> succeeds only when the alert is currently unassigned (else 409);
* UUID string -> succeeds only when the current assignee matches (else 409).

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
