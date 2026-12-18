# M16 — 05 — Frontend Workflow

## SOC (alert detail)

`frontend/src/features/alerts/`

* `components/SocInvestigationPanel.tsx` — the governed path:
  * `Bắt đầu điều tra` when the alert is `acknowledged` or `reopened`;
  * the submission form (summary, reasoning, proposed conclusion, no-action
    rationale) when it is `in_progress`;
  * the latest round rendered READ-ONLY when it is `pending_review` or closed;
  * the round history in a collapsed section.
* `components/AlertActionPanel.tsx`:
  * the direct `Xử lý cảnh báo` button is **removed**;
  * a protective action shows its typed outcome (`applied` vs not), and an
    `unknown` outcome (504) says the action may have been applied and offers
    the operation id for an idempotent retry.

## Manager (alert detail)

* `components/ManagerReviewPanel.tsx`:
  * the submitted round with its evidence;
  * `Phê duyệt kết luận` (disabled for `insufficient_evidence` until the
    residual-risk box is ticked);
  * `Yêu cầu điều tra lại` (disabled until a reason is typed);
  * the latest decision when nothing is pending.

## Capability gating

`AlertDetailPage` renders the SOC panel only for `canMutateAlerts(roles)` and
the Manager panel only for the Manager role. This mirrors the backend, so no
role is shown a control it can only fail.

## API layer

* `lib/api/endpoints.ts` — the new paths (single source of URL strings).
* `lib/api/alertMutations.api.ts` — `startInvestigation`, `submitInvestigation`,
  `approveInvestigation`, `requestReinvestigation`, `fetchInvestigations`,
  `fetchReviews`; `runAlertAction` accepts `operation_id`.
* `types/api.ts` — 7-state `AlertStatus`, the extended `TimelineEventType`, and
  the investigation/review types.
* `lib/errors.ts` — `ApiError.operationId` surfaces `X-Sentinel-Operation-Id`.

## Tests

`alertGovernance.test.tsx` proves: role isolation, read-only rendering of a
submitted round, approval, the residual-risk gate, the mandatory reason, and the
`unknown` outcome rendering. The obsolete resolve test was replaced by a
governed submission test.
