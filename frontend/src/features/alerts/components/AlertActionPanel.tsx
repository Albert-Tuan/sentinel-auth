/**
 * S-21 — Alert Action Bar (mutations).
 *
 * The panel that turns the read-only investigation screen into an
 * investigation WORKSPACE. It owns five backend contracts, each with a
 * distinct failure mode that the UI must not blur together:
 *
 *   1. **Acknowledge** — `POST /alerts/{id}/acknowledge`. Only valid while
 *      the alert is `open`. A second acknowledge answers 409.
 *   2. **Closure is NOT a SOC action (M16, D04).** The old
 *      `POST /alerts/{id}/resolve` answers 410 Gone: a closure requires a
 *      submitted investigation and an independent Manager approval. This
 *      panel therefore offers no resolve control; `<SocInvestigationPanel/>`
 *      drives the governed path.
 *   3. **Assign** — `POST /alerts/{id}/assign`. `assigned_to_id` is a
 *      `soc_analysts.id` UUID. The backend has no endpoint listing the
 *      analysts (gap G-1), so the field is validated client-side: an
 *      invalid UUID is never sent, because PostgreSQL would answer 500
 *      instead of a 400.
 *   4. **Protective action** — `POST /alerts/{id}/actions`. The action
 *      runs inside Core via the Detection Engine and can fail on its own.
 *      The response carries a TYPED enforcement outcome
 *      (`applied` | `refused` | `failed` | `unknown`) and only `applied`
 *      is rendered as success. `unknown` says exactly that: the outcome
 *      could not be established, so the action may or may not have been
 *      enforced. `operation_id` identifies the logical operation so a
 *      retry after `unknown` is the SAME operation, not a second one.
 *
 *      M14 Final Gate (FG-02, decision D11): Core can also answer **409**
 *      with a *definitive refusal* — the Last Active Admin guard refuses
 *      to lock the last active SECURITY_ADMIN. A refusal is not a network
 *      failure and not an unknown outcome: the request was understood and
 *      rejected on business grounds. It is rendered as an explicit
 *      refusal, with the reason Core gave, and never as a success.
 *   5. **Note** — `POST /alerts/{id}/timeline` with `event_type:
 *      "note_added"` (gap G-9: there is no dedicated note route). The
 *      backend imposes no length limit, so the UI caps the comment at
 *      2000 characters.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'

import { Button } from '@/shared/components/Button'
import { ConfirmDialog } from '@/shared/components/ConfirmDialog'
import { ErrorState } from '@/shared/components/ErrorState'
import { Input } from '@/shared/components/Input'
import { UUID_FORMAT_MESSAGE, isUuid } from '@/shared/utils/uuid'

import {
  acknowledgeAlert,
  addTimelineEvent,
  assignAlert,
  runAlertAction,
} from '@/lib/api/alertMutations.api'
import { toApiError } from '@/lib/errors'
import { canMutateAlerts } from '@/app/router/policy'
import { useAuthContext } from '@/app/providers/useAuthContext'
import {
  SecurityAction,
  type AlertActionResponse,
  type AlertItem,
  type SecurityAction as SecurityActionValue,
} from '@/types/api'

/** The maximum length of an analyst note. */
const MAX_NOTE_LENGTH = 2000

const ACTION_LABEL: Record<SecurityActionValue, string> = {
  REQUIRE_MFA: 'Yêu cầu MFA bắt buộc',
  REVOKE_SESSIONS: 'Thu hồi toàn bộ phiên',
  LOCK_USER: 'Khoá tài khoản',
  FORCE_LOGOUT: 'Buộc đăng xuất',
}

/**
 * A destructive action: it touches the USER, not just the alert.
 */
const DESTRUCTIVE_ACTIONS: SecurityActionValue[] = [
  SecurityAction.REVOKE_SESSIONS,
  SecurityAction.LOCK_USER,
  SecurityAction.FORCE_LOGOUT,
]

export interface AlertActionPanelProps {
  alert: AlertItem
}

export function AlertActionPanel({ alert }: AlertActionPanelProps) {
  const queryClient = useQueryClient()
  const { roles } = useAuthContext()

  /**
   * May this caller perform the operational alert mutations at all?
   *
   * The `SECURITY_MANAGER` reads the alert screens but owns no operational
   * mutation (D01/D04): the acknowledge, assign, resolve, note and
   * protective-action controls are the SOC's.  The backend answers 403 for
   * all of them, so the panel is not rendered for the Manager at all
   * instead of rendering buttons that can only fail.
   */
  const mayMutate = canMutateAlerts(roles)

  const [notes, setNotes] = useState('')
  const [assignee, setAssignee] = useState('')
  const [action, setAction] = useState<SecurityActionValue>(
    SecurityAction.REQUIRE_MFA,
  )
  const [actionReason, setActionReason] = useState('')
  /**
   * The identity of the CURRENT logical operation.
   *
   * Minted by the CLIENT before the first request, and kept after an
   * `unknown` outcome (or a transport failure with no answer) so the retry
   * is the SAME operation: the backend then converges instead of enforcing
   * twice. It is bound to the action it was minted for - choosing a
   * different action is a genuinely new operation - and released only when
   * the operation reaches a definitive end (`applied`, `refused`, `failed`).
   */
  const [operation, setOperation] = useState<{ id: string; action: SecurityActionValue } | null>(null)
  const [lastFailureOperationId, setLastFailureOperationId] = useState<string | null>(null)
  const [lastOutcome, setLastOutcome] = useState<AlertActionResponse | null>(null)
  const [assignTarget, setAssignTarget] = useState<{
    alertId: string
    expectedAssignedToId: string | null
  } | null>(null)

  const [assignOpen, setAssignOpen] = useState(false)
  const [actionOpen, setActionOpen] = useState(false)

  const assigneeInvalid = assignee !== '' && !isUuid(assignee)

  /**
   * A resolved or false-positive alert is immutable. The backend answers
   * 409 for any further mutation, so the buttons are disabled instead of
   * letting the analyst fire a request that can only fail.
   */
  const isImmutable =
    alert.status === 'resolved' || alert.status === 'false_positive'
  const isOpen = alert.status === 'open'
  // M16: the submitted round is frozen for reassignment until the Manager
  // decides; a reopened alert may be reassigned again.
  const isPendingReview = alert.status === 'pending_review'

  /** Refresh every alert query after a successful mutation. */
  function invalidateAlerts() {
    return queryClient.invalidateQueries({ queryKey: ['alerts'] })
  }

  const acknowledgeMutation = useMutation({
    mutationFn: () =>
      acknowledgeAlert(alert.id, notes.trim() ? { notes: notes.trim() } : {}),
    onSuccess: async () => {
      setNotes('')
      await invalidateAlerts()
    },
  })

  const assignMutation = useMutation({
    mutationFn: () => {
      // M16-R3 (R3-02): send the alertId and expected_assigned_to_id captured
      // when the dialog OPENED, never whatever a background refetch changed it to.
      const target = assignTarget ?? {
        alertId: alert.id,
        expectedAssignedToId: alert.assigned_to_id ?? null,
      }
      return assignAlert(target.alertId, {
        assigned_to_id: assignee.trim(),
        notes: notes.trim() ? notes.trim() : null,
        expected_assigned_to_id: target.expectedAssignedToId,
      })
    },
    onSuccess: async () => {
      setAssignOpen(false)
      setAssignTarget(null)
      setAssignee('')
      await invalidateAlerts()
    },
    onError: async (error) => {
      const apiError = toApiError(error)
      if (apiError.status === 409) {
        // Close and clear the snapshot so the analyst must review the reloaded
        // assignment and explicitly re-confirm before submitting again.
        setAssignOpen(false)
        setAssignTarget(null)
      }
      await invalidateAlerts()
    },
  })

  const actionMutation = useMutation({
    mutationFn: () => {
      // The identity is created BEFORE the first request and reused by every
      // retry, so a retry can never become a second operation.
      const id =
        operation && operation.action === action
          ? operation.id
          : typeof crypto !== 'undefined' && 'randomUUID' in crypto
            ? crypto.randomUUID()
            : `op-${Date.now()}-${Math.random().toString(16).slice(2)}`
      if (!operation || operation.action !== action) {
        setOperation({ id, action })
      }
      setLastFailureOperationId(id)
      return runAlertAction(alert.id, {
        action,
        reason: actionReason.trim(),
        operation_id: id,
      })
    },
    onSuccess: async (response) => {
      setActionOpen(false)
      setActionReason('')
      const normalizedState =
        response.operation_state ??
        (response.status === 'already_applied'
          ? 'already_applied'
          : response.enforcement === 'applied'
            ? 'applied'
            : undefined)
      setLastOutcome({
        ...response,
        operation_state: normalizedState ?? null,
      })
      setLastFailureOperationId(null)
      // A definitive success releases the active retry identity so the next
      // action mints a fresh operation id.
      if (normalizedState === 'applied' || normalizedState === 'already_applied') {
        setOperation(null)
      }
      // Refresh alert evidence & timeline even when it was initially empty.
      await invalidateAlerts()
    },
    onError: async (error) => {
      setActionOpen(false)
      // M16-R3 (R3-03): only trust an explicit `operationState` header for
      // definitive ends (`refused`, `failed`, `operation_conflict`).  When a
      // 409 / 502 / 504 arrives WITHOUT `X-Sentinel-Operation-State`, treat it
      // as missing evidence (unknown) and KEEP the operation_id for retry.
      const apiError = toApiError(error)
      const state = apiError.operationState
      const definitive =
        state === 'refused' ||
        state === 'failed' ||
        state === 'operation_conflict'
      const resolvedId = apiError.operationId ?? operation?.id ?? null
      setLastFailureOperationId(resolvedId)
      if (!definitive) {
        if (apiError.operationId) {
          setOperation({ id: apiError.operationId, action })
        }
      } else {
        setOperation(null)
      }
      setLastOutcome(null)
      await invalidateAlerts()
    },
  })

  const noteMutation = useMutation({
    mutationFn: () =>
      addTimelineEvent(alert.id, {
        event_type: 'note_added',
        comment: notes.trim(),
      }),
    onSuccess: async () => {
      setNotes('')
      await invalidateAlerts()
    },
  })

  const anyPending =
    acknowledgeMutation.isPending ||
    assignMutation.isPending ||
    actionMutation.isPending ||
    noteMutation.isPending

  function handleNoteSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!notes.trim()) return
    noteMutation.mutate()
  }

  /**
   * A read-only caller (the `SECURITY_MANAGER`) gets the panel in READ-ONLY
   * form: the heading and an explicit notice, and NOTHING else — no
   * acknowledge, no assign, no resolve, no protective action, no note form.
   *
   * The notice is not decoration.  A Manager who sees an "Xác nhận cảnh
   * báo" button and then gets a 403 has learned nothing; a Manager who is
   * told "bạn chỉ có quyền đọc" understands the boundary.
   */
  if (!mayMutate) {
    return (
      <section
        aria-labelledby="alert-actions-heading"
        className="flex flex-col gap-4"
      >
        <h2 id="alert-actions-heading" className="heading-ops text-text">
          Hành động điều tra
        </h2>
        <div
          role="status"
          className="border border-l-4 border-border border-l-info bg-surface-raised p-3 text-sm text-text-muted"
        >
          Bạn đang xem cảnh báo ở chế độ chỉ đọc. Các thao tác xác nhận,
          giao phân công, xử lý, ghi chú và hành động bảo vệ thuộc về SOC
          Analyst.
        </div>
      </section>
    )
  }

  return (
    <section
      aria-labelledby="alert-actions-heading"
      className="flex flex-col gap-4"
    >
      <h2 id="alert-actions-heading" className="heading-ops text-text">
        Hành động điều tra
      </h2>

      {isImmutable && (
        <div
          role="status"
          className="border border-l-4 border-border border-l-warning bg-surface-raised p-3 text-sm text-text-muted"
        >
          Cảnh báo này đã được xử lý và bị đóng băng. Mọi thao tác thay đổi
          tiếp theo sẽ bị từ chối.
        </div>
      )}

      <div className="border border-border bg-surface-raised p-4">
        <div className="flex flex-wrap items-end gap-3">
          <Button
            onClick={() => acknowledgeMutation.mutate()}
            loading={acknowledgeMutation.isPending}
            disabled={!isOpen || isImmutable || anyPending}
          >
            Xác nhận cảnh báo
          </Button>
          <Button
            variant="secondary"
            onClick={() => {
              setAssignTarget({
                alertId: alert.id,
                expectedAssignedToId: alert.assigned_to_id ?? null,
              })
              setAssignOpen(true)
            }}
            // M16: reassignment is allowed until the investigation is
            // frozen - open, acknowledged, in_progress or reopened - and
            // refused once it is pending review or the alert is terminal.
            disabled={isImmutable || isPendingReview || anyPending}
          >
            Giao cho analyst
          </Button>
          <Button
            variant="danger"
            onClick={() => setActionOpen(true)}
            disabled={isImmutable || anyPending}
          >
            Hành động bảo vệ
          </Button>
        </div>

        {acknowledgeMutation.isError && (
          <div className="mt-3">
            <ErrorState
              title="Không thể xác nhận cảnh báo"
              message={toApiError(acknowledgeMutation.error).userMessage}
            />
          </div>
        )}
      </div>

      {/* --- Note ------------------------------------------------------- */}
      <form
        onSubmit={handleNoteSubmit}
        noValidate
        className="flex flex-col gap-3 border border-border bg-surface-raised p-4"
      >
        <div className="flex flex-col gap-1">
          <label htmlFor="alert-note" className="label-ops text-text-muted">
            Ghi chú điều tra
          </label>
          <textarea
            id="alert-note"
            value={notes}
            maxLength={MAX_NOTE_LENGTH}
            rows={3}
            disabled={anyPending}
            onChange={(event) => setNotes(event.target.value)}
            className="border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none placeholder:text-degraded focus:border-primary disabled:text-degraded"
            placeholder="Ghi lại nhận xét của bạn về cảnh báo này…"
          />
          <p className="text-xs text-degraded">
            Ghi chú được ghi vào dòng thời gian của cảnh báo.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            type="submit"
            variant="secondary"
            loading={noteMutation.isPending}
            disabled={!notes.trim() || anyPending}
          >
            Thêm ghi chú
          </Button>
          <span className="telemetry text-xs text-degraded">
            {notes.length}/{MAX_NOTE_LENGTH}
          </span>
        </div>
        {noteMutation.isError && (
          <ErrorState
            title="Không thể thêm ghi chú"
            message={toApiError(noteMutation.error).userMessage}
          />
        )}
      </form>

      {/* --- Assign ----------------------------------------------------- */}
      <ConfirmDialog
        open={assignOpen}
        title="Giao cảnh báo cho analyst?"
        message={
          <div className="flex flex-col gap-3">
            <p>
              Nhập <code className="telemetry">soc_analysts.id</code> của analyst
              (không phải <code className="telemetry">users.id</code>).
            </p>
            <Input
              id="alert-assignee"
              label="UUID analyst"
              value={assignee}
              onChange={(event) => setAssignee(event.target.value.trim())}
              error={assigneeInvalid ? UUID_FORMAT_MESSAGE : undefined}
              placeholder="8f3c…"
            />
            <p className="text-xs text-degraded">
              Backend chưa có endpoint liệt kê analyst — sao chép UUID từ cơ
              sở dữ liệu hoặc từ lịch sử phân công.
            </p>
          </div>
        }
        confirmLabel="Giao"
        busy={assignMutation.isPending}
        confirmDisabled={assigneeInvalid || !assignee.trim()}
        onCancel={() => {
          setAssignOpen(false)
          setAssignTarget(null)
        }}
        onConfirm={() => {
          if (!assigneeInvalid && assignee.trim()) assignMutation.mutate()
        }}
      />

      {assignMutation.isError && (
        <div className="flex flex-col gap-2">
          <ErrorState
            title={
              toApiError(assignMutation.error).status === 409
                ? 'Phân công đã thay đổi'
                : 'Không thể giao cảnh báo'
            }
            message={toApiError(assignMutation.error).userMessage}
          />
          {toApiError(assignMutation.error).status === 409 && (
            <p className="text-xs text-text-muted">
              Một analyst khác vừa được gán cảnh báo này. Dữ liệu đã được làm
              mới — mở lại hộp thoại để giao theo phân công hiện tại.
            </p>
          )}
        </div>
      )}

      {/* --- Protective action ------------------------------------------ */}
      <ConfirmDialog
        open={actionOpen}
        title="Chạy hành động bảo vệ?"
        message={
          <div className="flex flex-col gap-3">
            <p>
              Hành động được thực thi bởi Detection Engine bên trong Core và
              có thể thất bại độc lập với cảnh báo. Khi thất bại, hành động
              sẽ <strong>không</strong> được áp dụng.
            </p>
            <label htmlFor="alert-action" className="label-ops text-text-muted">
              Hành động
            </label>
            <select
              id="alert-action"
              value={action}
              onChange={(event) =>
                setAction(event.target.value as SecurityActionValue)
              }
              className="border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none focus:border-primary"
            >
              {Object.values(SecurityAction).map((value) => (
                <option key={value} value={value}>
                  {ACTION_LABEL[value]}
                </option>
              ))}
            </select>
            {/*
              The backend REQUIRES a reason: `AlertActionRequest.reason` is
              `Field(..., min_length=1)`, so an empty reason is refused with
              a 422 — it never reaches Core, and it is therefore NOT a 502.
              The dialog refuses to send a request the server is bound to
              reject, and the analyst is told why instead of watching a
              validation error arrive after the fact.
            */}
            <Input
              id="alert-action-reason"
              label="Lý do"
              value={actionReason}
              onChange={(event) => setActionReason(event.target.value)}
              hint="Bắt buộc — lý do được ghi vào dòng thời gian của cảnh báo."
              required
            />
          </div>
        }
        confirmLabel="Chạy hành động"
        destructive={DESTRUCTIVE_ACTIONS.includes(action)}
        busy={actionMutation.isPending}
        confirmDisabled={!actionReason.trim()}
        onCancel={() => setActionOpen(false)}
        onConfirm={() => actionMutation.mutate()}
      />

      {actionMutation.isError && (
        <ActionFailureNotice
          error={actionMutation.error}
          operationId={operation?.id ?? lastFailureOperationId}
        />
      )}

      {lastOutcome && (
        <div
          role="status"
          className="border border-l-4 border-border border-l-success bg-surface-raised p-4 text-sm text-text"
        >
          <p className="heading-ops text-text">
            {lastOutcome.operation_state === 'already_applied' ||
            lastOutcome.status === 'already_applied'
              ? 'HÀNH ĐỘNG ĐÃ ĐƯỢC THỰC HIỆN TRƯỚC ĐÓ'
              : lastOutcome.enforcement === 'applied'
                ? 'HÀNH ĐỘNG ĐÃ ĐƯỢC ÁP DỤNG'
                : 'HÀNH ĐỘNG CHƯA ĐƯỢC ÁP DỤNG'}
          </p>
          <p className="mt-1 text-text-muted">
            {lastOutcome.action} · kết quả thực thi:{' '}
            <strong>{lastOutcome.enforcement ?? 'không xác định'}</strong>
            {lastOutcome.operation_state ? (
              <>
                {' '}
                · trạng thái:{' '}
                <code className="telemetry">{lastOutcome.operation_state}</code>
              </>
            ) : null}
          </p>
          {lastOutcome.operation_id && (
            <p className="mt-1 text-xs text-text-muted">
              Mã thao tác:{' '}
              <code className="telemetry">{lastOutcome.operation_id}</code>
            </p>
          )}
        </div>
      )}
    </section>
  )
}

/**
 * The failure notice of a protective action.
 *
 * A 502 from this endpoint means the Detection Engine could not complete
 * the action INSIDE Core — so the action was NOT applied, even though the
 * alert itself may well have been updated. The notice says exactly that,
 * because telling the analyst "done" when the user was never locked out
 * would be worse than showing nothing at all.
 *
 * M14 Final Gate (FG-02, decision D11): a **409** is a different outcome.
 * It is a DEFINITIVE refusal: Core understood the request and rejected it
 * on business grounds — the Last Active Admin guard refuses to lock the
 * last active SECURITY_ADMIN. The notice says the request was REFUSED and
 * that nothing was applied, so the analyst knows the difference between
 * "it did not work" and "it was deliberately turned down".
 *
 * M16: a **504** is the `unknown` outcome, and it is neither a failure nor a
 * success. Core did not answer in time, so the action MAY have been applied.
 * The notice says exactly that and offers the operation id for a retry that
 * cannot enforce the action twice.
 *
 * The branch is chosen from the machine-readable operation state the backend
 * sends (`X-Sentinel-Operation-State`), never from the HTTP status alone: a
 * 409 can be a business refusal, a reused operation id, or an operation that
 * is still in progress, and those are three different messages.
 */
function ActionFailureNotice({
  error,
  operationId,
}: {
  error: unknown
  operationId: string | null
}) {
  const apiError = toApiError(error)
  const state = apiError.operationState
  const missingEvidence =
    state === undefined &&
    (apiError.status === 409 ||
      apiError.status === 502 ||
      apiError.status === 504 ||
      apiError.kind === 'network' ||
      apiError.kind === 'cancelled')
  const unknown = state === 'unknown' || missingEvidence
  const refused = state === 'refused'
  const inProgress = state === 'in_progress'
  const idConflict = state === 'operation_conflict'
  const notApplied = state === 'failed'
  const displayOpId = apiError.operationId ?? operationId

  return (
    <div
      role="alert"
      className="border border-l-4 border-border border-l-danger bg-surface-raised p-4 text-sm text-text"
    >
      <p className="heading-ops text-danger">
        {unknown
          ? 'KHÔNG XÁC ĐỊNH ĐƯỢC KẾT QUẢ'
          : inProgress
            ? 'THAO TÁC ĐANG CHẠY'
            : idConflict
              ? 'MÃ THAO TÁC ĐÃ DÙNG CHO HÀNH ĐỘNG KHÁC'
              : refused
                ? 'HÀNH ĐỘNG BỊ TỪ CHỐI'
                : notApplied
                  ? 'HÀNH ĐỘNG KHÔNG ĐƯỢC ÁP DỤNG'
                  : 'Không thể chạy hành động'}
      </p>
      <p className="mt-1 text-text-muted">{apiError.userMessage}</p>
      {refused && apiError.refusalReason && (
        <p className="mt-1 text-xs text-text-muted">
          Mã lý do từ chối:{' '}
          <code className="telemetry">{apiError.refusalReason}</code>
        </p>
      )}
      {displayOpId && (
        <p className="mt-1 text-xs text-text-muted">
          Mã thao tác: <code className="telemetry">{displayOpId}</code>
        </p>
      )}
      {unknown && (
        <p className="mt-2 text-text-muted">
          {missingEvidence
            ? 'Phản hồi thiếu trạng thái thao tác xác nhận từ backend nên chưa đủ bằng chứng để kết luận thành công hay thất bại.'
            : 'Core không phản hồi kịp.'}{' '}
          Hành động <strong>có thể</strong> đã được áp dụng, và cũng có thể chưa.
          Đừng thực hiện lại như một hành động mới: thử lại với cùng mã thao tác
          {displayOpId ? (
            <>
              {' '}
              <code className="telemetry">{displayOpId}</code>
            </>
          ) : null}{' '}
          để hệ thống hội tụ về đúng một kết quả.
        </p>
      )}
      {inProgress && (
        <p className="mt-2 text-text-muted">
          Một lần gửi khác của cùng thao tác vẫn đang chạy. Hành động{' '}
          <strong>chưa</strong> được xác nhận là đã áp dụng. Thử lại sau với
          cùng mã thao tác
          {displayOpId ? (
            <>
              {' '}
              <code className="telemetry">{displayOpId}</code>
            </>
          ) : null}{' '}
          để xem kết quả thay vì thực thi lần hai.
        </p>
      )}
      {idConflict && (
        <p className="mt-2 text-text-muted">
          Mã thao tác này đã gắn với một hành động bảo vệ khác. Hành động{' '}
          <strong>chưa</strong> được áp dụng. Chọn đúng hành động đã dùng, hoặc
          bắt đầu một thao tác mới.
        </p>
      )}
      {refused && (
        <p className="mt-2 text-text-muted">
          Core đã từ chối hành động này vì lý do nghiệp vụ. Hành động{' '}
          <strong>chưa</strong> được áp dụng — bạn có thể chọn một hành động
          bảo vệ khác được phép.
        </p>
      )}
      {notApplied && (
        <p className="mt-2 text-text-muted">
          Core không áp dụng hành động này (lỗi kết nối hoặc lỗi phía Core).
          Hành động <strong>chưa</strong> được áp dụng — hãy kiểm tra lại
          trạng thái phiên và tài khoản của người dùng trước khi thử lại.
        </p>
      )}
    </div>
  )
}
