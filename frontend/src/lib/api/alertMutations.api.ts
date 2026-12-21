/**
 * SOC Alert API calls — MUTATIONS (M12 Stage 5, extended by M16).
 *
 * Every call goes through the shared `apiClient`, so the refresh
 * interceptor applies and a 401 triggers exactly one refresh + replay.
 *
 * The read endpoints live in `alerts.api.ts`; this module owns the
 * investigation workflow:
 *
 *   POST /alerts/{id}/acknowledge
 *   POST /alerts/{id}/assign
 *   POST /alerts/{id}/actions
 *   POST /alerts/{id}/timeline
 *
 *   M16 governance:
 *   POST /alerts/{id}/start-investigation        (SOC, assigned)
 *   POST /alerts/{id}/submit-review              (SOC, assigned)
 *   POST /alerts/{id}/approve                    (independent Manager)
 *   POST /alerts/{id}/request-reinvestigation    (independent Manager)
 *
 * `POST /alerts/{id}/resolve` still exists only as a 410 Gone tombstone: a
 * new alert closure requires a submitted investigation and an independent
 * Manager approval (D04). `resolveAlert` is kept for the callers that show
 * the tombstone message, and it never closes an alert.
 *
 * Two backend contracts shape the signatures below:
 *
 *   1. **Immutability.** A resolved or false-positive alert cannot be
 *      mutated again; the backend answers 409. The client does not
 *      pre-empt that — it surfaces the server's message.
 *   2. **Protective actions can fail independently of the alert.** A
 *      protective action (revoke sessions, lock the user) is executed by
 *      the Detection Engine inside Core. The response therefore carries a
 *      typed enforcement outcome (`applied` | `refused` | `failed` |
 *      `unknown`) and a caller must never render a success banner for a
 *      non-`applied` outcome. `unknown` explicitly means "we do not know
 *      whether it was enforced" - never "it was not".
 */

import { apiClient, apiGet, apiPost } from '@/lib/api/client'
import { ENDPOINTS } from '@/lib/api/endpoints'
import type {
  AlertAcknowledgeRequest,
  AlertActionRequest,
  AlertActionResponse,
  AlertAssignRequest,
  AlertItem,
  AlertResolveRequest,
  InvestigationItem,
  InvestigationReviewRequest,
  InvestigationSubmitRequest,
  ReinvestigationRequest,
  ReviewItem,
  TimelineEvent,
  TimelineEventCreate,
} from '@/types/api'

/**
 * `POST /alerts/{alert_id}/acknowledge` — take ownership of the alert.
 *
 * The backend moves the status from `open` to `acknowledged`. The notes
 * are optional and are recorded on the alert.
 */
export async function acknowledgeAlert(
  alertId: string,
  payload: AlertAcknowledgeRequest = {},
): Promise<AlertItem> {
  return apiPost<AlertItem>(ENDPOINTS.alerts.acknowledge(alertId), payload)
}

/**
 * `POST /alerts/{alert_id}/resolve` — DISABLED in M16.
 *
 * Answers 410 Gone. Kept so an old caller gets the backend's explanatory
 * message instead of a silent 404; it never closes an alert.
 */
export async function resolveAlert(
  alertId: string,
  payload: AlertResolveRequest,
): Promise<AlertItem> {
  return apiPost<AlertItem>(ENDPOINTS.alerts.resolve(alertId), payload)
}

/**
 * `POST /alerts/{alert_id}/assign` — hand the alert to a SOC analyst.
 *
 * `assigned_to_id` is a `soc_analysts.id` UUID, NOT a `users.id`. The
 * backend has no endpoint listing the analysts (documented gap G-1), so
 * the caller must supply a valid UUID — `isUuid()` in
 * `@/shared/utils/uuid` guards it before the request is sent.
 *
 * The assignee must be an ACTIVE SOC analyst (the backend answers 422
 * otherwise), and a `pending_review` alert is frozen for reassignment.
 */
export async function assignAlert(
  alertId: string,
  payload: AlertAssignRequest,
): Promise<AlertItem> {
  return apiPost<AlertItem>(ENDPOINTS.alerts.assign(alertId), payload)
}

/**
 * `POST /alerts/{alert_id}/actions` — run a protective action.
 *
 * The action is executed by the Detection Engine inside Core, so it can
 * fail on its own. The response's `enforcement` field is authoritative:
 * only `applied` means the action took effect. `operation_id` identifies
 * the logical operation and makes a retry idempotent.
 */
function readResponseHeader(headers: unknown, name: string): string | undefined {
  if (!headers || typeof headers !== 'object') return undefined
  const lower = name.toLowerCase()
  const maybeGet = (headers as { get?: (key: string) => unknown }).get
  if (typeof maybeGet === 'function') {
    const value = maybeGet.call(headers, name) ?? maybeGet.call(headers, lower)
    if (typeof value === 'string' && value.trim()) return value.trim()
  }
  for (const [key, value] of Object.entries(headers as Record<string, unknown>)) {
    if (key.toLowerCase() === lower && typeof value === 'string' && value.trim()) {
      return value.trim()
    }
  }
  return undefined
}

export async function runAlertAction(
  alertId: string,
  payload: AlertActionRequest,
): Promise<AlertActionResponse> {
  const response = await apiClient.post<AlertActionResponse>(
    ENDPOINTS.alerts.actions(alertId),
    payload,
  )
  const data = response.data
  const headerOpId = readResponseHeader(response.headers, 'X-Sentinel-Operation-Id')
  const headerState = readResponseHeader(response.headers, 'X-Sentinel-Operation-State')
  return {
    ...data,
    operation_id: data.operation_id ?? headerOpId ?? payload.operation_id ?? null,
    operation_state: data.operation_state ?? headerState ?? null,
  }
}

/**
 * `POST /alerts/{alert_id}/timeline` — append a timeline event.
 *
 * The backend has no dedicated "add note" route (gap G-9), so an analyst
 * note is written as a `note_added` timeline event. The backend imposes
 * no length limit, so the UI caps the comment at 2000 characters.
 * Server-owned event types (investigation_*, action_*, resolved, …) are
 * refused with 400: the client cannot forge governance history.
 */
export async function addTimelineEvent(
  alertId: string,
  payload: TimelineEventCreate,
): Promise<TimelineEvent> {
  return apiPost<TimelineEvent>(ENDPOINTS.alerts.timeline(alertId), payload)
}

// ---------------------------------------------------------------------------
// M16 - investigation governance
// ---------------------------------------------------------------------------

/**
 * `POST /alerts/{alert_id}/start-investigation` (SOC only).
 *
 * `acknowledged` | `reopened` -> `in_progress`. Only the ASSIGNED analyst
 * may start it; a 409 means the alert is in a different state, a 403 means
 * the caller does not own it.
 */
export async function startInvestigation(alertId: string): Promise<AlertItem> {
  return apiPost<AlertItem>(ENDPOINTS.alerts.startInvestigation(alertId), {})
}

/**
 * `POST /alerts/{alert_id}/submit-review` (SOC, assigned only).
 *
 * `in_progress` -> `pending_review` and creates ONE immutable investigation
 * record. The proposed conclusion is the analyst's proposal, not a closure:
 * only the Manager decides.
 */
export async function submitInvestigation(
  alertId: string,
  payload: InvestigationSubmitRequest,
): Promise<InvestigationItem> {
  return apiPost<InvestigationItem>(ENDPOINTS.alerts.submitReview(alertId), payload)
}

/**
 * `POST /alerts/{alert_id}/approve` (SECURITY_MANAGER only).
 *
 * Closes the alert with the approved conclusion (`resolved` for a confirmed
 * attack, `false_positive`). The submitter can never approve their own work
 * (403), and `insufficient_evidence` requires `residual_risk_accepted`.
 */
export async function approveInvestigation(
  alertId: string,
  payload: InvestigationReviewRequest,
): Promise<ReviewItem> {
  return apiPost<ReviewItem>(ENDPOINTS.alerts.approve(alertId), payload)
}

/**
 * `POST /alerts/{alert_id}/request-reinvestigation` (SECURITY_MANAGER only).
 *
 * `pending_review` -> `reopened` with a MANDATORY reason. The submitted
 * evidence is preserved; the analyst must open a NEW round.
 */
export async function requestReinvestigation(
  alertId: string,
  payload: ReinvestigationRequest,
): Promise<ReviewItem> {
  return apiPost<ReviewItem>(ENDPOINTS.alerts.requestReinvestigation(alertId), payload)
}

/** `GET /alerts/{alert_id}/investigations` — every round, oldest first. */
export async function fetchInvestigations(alertId: string): Promise<InvestigationItem[]> {
  return apiGet<InvestigationItem[]>(ENDPOINTS.alerts.investigations(alertId))
}

/** `GET /alerts/{alert_id}/reviews` — the Manager decisions. */
export async function fetchReviews(alertId: string): Promise<ReviewItem[]> {
  return apiGet<ReviewItem[]>(ENDPOINTS.alerts.reviews(alertId))
}
