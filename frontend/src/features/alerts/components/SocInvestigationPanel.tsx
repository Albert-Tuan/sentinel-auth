/**
 * M16 - SOC investigation workflow.
 *
 * The governed replacement of the old "resolve the alert" button. An alert is
 * closed ONLY through the sequence below, never directly (D04):
 *
 *   acknowledged --start--> in_progress --submit--> pending_review
 *   reopened     --start--> in_progress ...
 *
 *   pending_review --Manager approve--> resolved | false_positive
 *   pending_review --Manager request--> reopened (new round required)
 *
 * This panel owns the SOC half. The Manager half lives in
 * `<ManagerReviewPanel/>`, and the two are deliberately separate components:
 * the backend enforces the separation of duties, and the UI mirrors it so no
 * role is ever shown a control it can only fail.
 *
 * Two contracts the UI must not blur:
 *
 *   1. **Ownership.** Only the ASSIGNED analyst may start or submit. A 403 is
 *      a real answer ("this alert is not yours"), not a transient error.
 *   2. **Immutability.** A submitted investigation is a frozen record. The
 *      panel renders it read-only and never offers an edit.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'

import { Button } from '@/shared/components/Button'
import { ErrorState } from '@/shared/components/ErrorState'

import {
  fetchInvestigations,
  startInvestigation,
  submitInvestigation,
} from '@/lib/api/alertMutations.api'
import { formatDateTime } from '@/lib/datetime'
import { toApiError } from '@/lib/errors'
import {
  InvestigationConclusion,
  type AlertItem,
  type InvestigationConclusion as ConclusionValue,
} from '@/types/api'

const CONCLUSION_LABEL: Record<ConclusionValue, string> = {
  confirmed_attack: 'Xác nhận tấn công',
  false_positive: 'Báo động giả',
  insufficient_evidence: 'Chưa đủ bằng chứng',
}

export interface SocInvestigationPanelProps {
  alert: AlertItem
}

export function SocInvestigationPanel({ alert }: SocInvestigationPanelProps) {
  const queryClient = useQueryClient()

  const investigationsQuery = useQuery({
    queryKey: ['alerts', 'investigations', alert.id],
    queryFn: () => fetchInvestigations(alert.id),
  })

  const [summary, setSummary] = useState('')
  const [reasoning, setReasoning] = useState('')
  const [conclusion, setConclusion] = useState<ConclusionValue>(
    InvestigationConclusion.confirmed_attack,
  )
  const [noActionRationale, setNoActionRationale] = useState('')

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ['alerts'] })

  const startMutation = useMutation({
    mutationFn: () => startInvestigation(alert.id),
    onSuccess: invalidate,
  })

  const submitMutation = useMutation({
    mutationFn: () =>
      submitInvestigation(alert.id, {
        summary: summary.trim(),
        reasoning: reasoning.trim(),
        proposed_conclusion: conclusion,
        no_action_rationale: noActionRationale.trim() || null,
      }),
    onSuccess: async () => {
      setSummary('')
      setReasoning('')
      setNoActionRationale('')
      await invalidate()
    },
  })

  const canStart =
    alert.status === 'acknowledged' || alert.status === 'reopened'
  const canSubmit = alert.status === 'in_progress'
  const frozen =
    alert.status === 'pending_review' ||
    alert.status === 'resolved' ||
    alert.status === 'false_positive'

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!summary.trim() || !reasoning.trim()) return
    submitMutation.mutate()
  }

  // The latest submitted round: rendered read-only while frozen.
  const latest = (investigationsQuery.data ?? []).at(-1)

  return (
    <section
      aria-labelledby="soc-investigation-heading"
      className="flex flex-col gap-4"
    >
      <h2 id="soc-investigation-heading" className="heading-ops text-text">
        Điều tra của SOC
      </h2>

      {alert.status === 'open' && (
        <p className="border border-border bg-surface-raised p-3 text-sm text-text-muted">
          Hãy xác nhận cảnh báo trước khi bắt đầu điều tra.
        </p>
      )}

      {canStart && (
        <div className="flex flex-col gap-3 border border-border bg-surface-raised p-4">
          <p className="text-sm text-text-muted">
            {alert.status === 'reopened'
              ? 'Manager đã yêu cầu điều tra lại. Hãy mở vòng điều tra mới; bằng chứng của vòng trước vẫn được giữ nguyên.'
              : 'Bắt đầu điều tra với tư cách analyst được phân công.'}
          </p>
          <div>
            <Button
              onClick={() => startMutation.mutate()}
              loading={startMutation.isPending}
            >
              Bắt đầu điều tra
            </Button>
          </div>
          {startMutation.isError && (
            <ErrorState
              title="Không thể bắt đầu điều tra"
              message={toApiError(startMutation.error).userMessage}
            />
          )}
        </div>
      )}

      {canSubmit && (
        <form
          onSubmit={handleSubmit}
          noValidate
          className="flex flex-col gap-3 border border-border bg-surface-raised p-4"
        >
          <div className="flex flex-col gap-1">
            <label htmlFor="inv-summary" className="label-ops text-text-muted">
              Tóm tắt điều tra
            </label>
            <textarea
              id="inv-summary"
              value={summary}
              rows={2}
              disabled={submitMutation.isPending}
              onChange={(event) => setSummary(event.target.value)}
              className="border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none placeholder:text-degraded focus:border-primary disabled:text-degraded"
              placeholder="Kết luận ngắn gọn về điều tra…"
            />
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="inv-reasoning" className="label-ops text-text-muted">
              Lập luận
            </label>
            <textarea
              id="inv-reasoning"
              value={reasoning}
              rows={4}
              disabled={submitMutation.isPending}
              onChange={(event) => setReasoning(event.target.value)}
              className="border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none placeholder:text-degraded focus:border-primary disabled:text-degraded"
              placeholder="Bằng chứng, diễn giải, và vì sao kết luận đề xuất là hợp lý…"
            />
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="inv-conclusion" className="label-ops text-text-muted">
              Kết luận đề xuất
            </label>
            <select
              id="inv-conclusion"
              value={conclusion}
              onChange={(event) =>
                setConclusion(event.target.value as ConclusionValue)
              }
              className="border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none focus:border-primary"
            >
              {Object.values(InvestigationConclusion).map((value) => (
                <option key={value} value={value}>
                  {CONCLUSION_LABEL[value]}
                </option>
              ))}
            </select>
            <p className="text-xs text-degraded">
              Đây là đề xuất. Manager mới là người quyết định cuối cùng.
            </p>
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="inv-no-action" className="label-ops text-text-muted">
              Lý do không hành động (nếu không có hành động bảo vệ)
            </label>
            <textarea
              id="inv-no-action"
              value={noActionRationale}
              rows={2}
              disabled={submitMutation.isPending}
              onChange={(event) => setNoActionRationale(event.target.value)}
              className="border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none placeholder:text-degraded focus:border-primary disabled:text-degraded"
              placeholder="Bắt buộc khi chưa thực hiện hành động bảo vệ nào…"
            />
          </div>
          <div>
            <Button
              type="submit"
              loading={submitMutation.isPending}
              disabled={!summary.trim() || !reasoning.trim()}
            >
              Gửi Manager xem xét
            </Button>
          </div>
          {submitMutation.isError && (
            <ErrorState
              title="Không thể gửi điều tra"
              message={toApiError(submitMutation.error).userMessage}
            />
          )}
        </form>
      )}

      {frozen && latest && (
        <div className="flex flex-col gap-2 border border-l-4 border-border border-l-info bg-surface-raised p-4">
          <p className="heading-ops text-text">
            Vòng điều tra #{latest.round_number} đã gửi
          </p>
          <p className="text-sm text-text-muted">
            {alert.status === 'pending_review'
              ? 'Đang chờ Manager xem xét. Bản ghi điều tra đã bị đóng băng và không thể sửa.'
              : 'Cảnh báo đã được Manager đóng. Bản ghi điều tra không thể sửa.'}
          </p>
          <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2">
            <div>
              <dt className="text-xs uppercase tracking-wide text-text-muted">
                Kết luận đề xuất
              </dt>
              <dd className="text-text">{latest.proposed_conclusion}</dd>
            </div>
            <div>
              <dt className="text-xs uppercase tracking-wide text-text-muted">
                Gửi lúc
              </dt>
              <dd className="text-text">{formatDateTime(latest.submitted_at)}</dd>
            </div>
          </dl>
          <p className="whitespace-pre-wrap text-sm text-text">{latest.summary}</p>
          <p className="whitespace-pre-wrap text-sm text-text-muted">
            {latest.reasoning}
          </p>
        </div>
      )}

      {investigationsQuery.isSuccess && (investigationsQuery.data.length > 1) && (
        <details className="border border-border bg-surface-raised p-4">
          <summary className="cursor-pointer text-sm text-text-muted">
            Lịch sử các vòng điều tra ({investigationsQuery.data.length})
          </summary>
          <ol className="mt-3 flex flex-col gap-3">
            {investigationsQuery.data.map((round) => (
              <li key={round.id} className="border-l-2 border-border pl-3">
                <p className="text-sm text-text">
                  Vòng #{round.round_number} — {round.proposed_conclusion}
                </p>
                <p className="text-xs text-text-muted">
                  {formatDateTime(round.submitted_at)} · {round.summary}
                </p>
              </li>
            ))}
          </ol>
        </details>
      )}
    </section>
  )
}
