/**
 * M16 - Manager review workflow.
 *
 * The Manager half of the governed closure (D01/D04). The Manager is a
 * REVIEWER: this panel never edits the SOC investigation and never runs a SOC
 * action. It can only:
 *
 *   approve                 -> the alert closes with the approved conclusion
 *                              (`resolved` for a confirmed attack,
 *                              `false_positive` for a false positive)
 *   request reinvestigation -> `reopened`, with a MANDATORY reason
 *
 * Two contracts the UI must not blur:
 *
 *   1. **Independence.** The backend refuses a Manager who is also the
 *      submitter/assignee (403). The panel still renders, because the refusal
 *      is the server's answer to a real request, not a client guess.
 *   2. **Insufficient evidence is not a closure by itself.** Approving it
 *      requires an explicit residual-risk acceptance, so the checkbox is part
 *      of the approve form rather than a silently defaulted flag.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { Button } from '@/shared/components/Button'
import { ErrorState } from '@/shared/components/ErrorState'

import {
  approveInvestigation,
  fetchInvestigations,
  fetchReviews,
  requestReinvestigation,
} from '@/lib/api/alertMutations.api'
import { formatDateTime } from '@/lib/datetime'
import { toApiError } from '@/lib/errors'
import type { AlertItem } from '@/types/api'

export interface ManagerReviewPanelProps {
  alert: AlertItem
}

export function ManagerReviewPanel({ alert }: ManagerReviewPanelProps) {
  const queryClient = useQueryClient()

  const investigationsQuery = useQuery({
    queryKey: ['alerts', 'investigations', alert.id],
    queryFn: () => fetchInvestigations(alert.id),
  })
  const reviewsQuery = useQuery({
    queryKey: ['alerts', 'reviews', alert.id],
    queryFn: () => fetchReviews(alert.id),
  })

  const [comment, setComment] = useState('')
  const [residualRisk, setResidualRisk] = useState(false)
  const [reinvestigationReason, setReinvestigationReason] = useState('')

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ['alerts'] })

  const latest = (investigationsQuery.data ?? []).at(-1)
  // Only the CURRENT investigation can be decided; a stale one is refused.
  const canReview = alert.status === 'pending_review' && latest

  const approveMutation = useMutation({
    mutationFn: () =>
      approveInvestigation(alert.id, {
        investigation_id: latest!.id,
        comment: comment.trim() || null,
        residual_risk_accepted: residualRisk,
      }),
    onSuccess: async () => {
      setComment('')
      setResidualRisk(false)
      await invalidate()
    },
  })

  const reinvestigateMutation = useMutation({
    mutationFn: () =>
      requestReinvestigation(alert.id, {
        investigation_id: latest!.id,
        reason: reinvestigationReason.trim(),
      }),
    onSuccess: async () => {
      setReinvestigationReason('')
      await invalidate()
    },
  })

  const latestReview = (reviewsQuery.data ?? []).at(-1)

  return (
    <section
      aria-labelledby="manager-review-heading"
      className="flex flex-col gap-4"
    >
      <h2 id="manager-review-heading" className="heading-ops text-text">
        Manager xem xét
      </h2>

      {!canReview && (
        <p className="border border-border bg-surface-raised p-3 text-sm text-text-muted">
          Không có điều tra nào đang chờ xem xét.
        </p>
      )}

      {canReview && latest && (
        <div className="flex flex-col gap-4 border border-border bg-surface-raised p-4">
          <div className="flex flex-col gap-1">
            <p className="heading-ops text-text">
              Vòng điều tra #{latest.round_number}
            </p>
            <p className="text-xs text-text-muted">
              Gửi lúc {formatDateTime(latest.submitted_at)}
            </p>
          </div>

          <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2">
            <div>
              <dt className="text-xs uppercase tracking-wide text-text-muted">
                Kết luận đề xuất
              </dt>
              <dd className="text-text">{latest.proposed_conclusion}</dd>
            </div>
            <div>
              <dt className="text-xs uppercase tracking-wide text-text-muted">
                Người gửi
              </dt>
              <dd className="font-mono text-xs text-text">
                {latest.submitted_by_user_id}
              </dd>
            </div>
          </dl>

          <div>
            <p className="text-xs uppercase tracking-wide text-text-muted">
              Tóm tắt
            </p>
            <p className="whitespace-pre-wrap text-sm text-text">
              {latest.summary}
            </p>
          </div>
          <div>
            <p className="text-xs uppercase tracking-wide text-text-muted">
              Lập luận
            </p>
            <p className="whitespace-pre-wrap text-sm text-text">
              {latest.reasoning}
            </p>
          </div>
          {latest.no_action_rationale && (
            <div>
              <p className="text-xs uppercase tracking-wide text-text-muted">
                Lý do không hành động
              </p>
              <p className="whitespace-pre-wrap text-sm text-text">
                {latest.no_action_rationale}
              </p>
            </div>
          )}

          {/*
            The evidence the SOC SAW at submission time, frozen with this
            round. It is deliberately separate from the live `/evidence`
            view: the live one has moved on since, and the Manager decides
            on THIS round, so the two must never be blended.
          */}
          <div className="flex flex-col gap-2 border-t border-border pt-4">
            <p className="heading-ops text-text">
              Bằng chứng tại thời điểm gửi (vòng #{latest.round_number})
            </p>
            <p className="text-xs text-text-muted">
              Đây là ảnh chụp bằng chứng được đóng băng cùng vòng điều tra này,
              không phải dữ liệu hiện tại của cảnh báo.
            </p>
            {latest.evidence_snapshot ? (
              <pre className="max-h-72 overflow-auto border border-border bg-surface-sunken p-3 text-xs text-text">
                {JSON.stringify(latest.evidence_snapshot, null, 2)}
              </pre>
            ) : (
              <p className="text-sm text-text-muted">Không có ảnh chụp bằng chứng.</p>
            )}
          </div>

          <div className="flex flex-col gap-2">
            <p className="heading-ops text-text">Hành động đã thực hiện</p>
            {latest.actions_taken && latest.actions_taken.length > 0 ? (
              <pre className="max-h-72 overflow-auto border border-border bg-surface-sunken p-3 text-xs text-text">
                {JSON.stringify(latest.actions_taken, null, 2)}
              </pre>
            ) : (
              <p className="text-sm text-text-muted">
                Không có hành động nào được ghi nhận cho vòng này.
              </p>
            )}
          </div>

          {/* --- Approve ------------------------------------------------ */}
          <div className="flex flex-col gap-3 border-t border-border pt-4">
            <label htmlFor="review-comment" className="label-ops text-text-muted">
              Nhận xét (tuỳ chọn)
            </label>
            <textarea
              id="review-comment"
              value={comment}
              rows={2}
              onChange={(event) => setComment(event.target.value)}
              className="border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none placeholder:text-degraded focus:border-primary"
              placeholder="Nhận xét của Manager…"
            />
            {latest.proposed_conclusion === 'insufficient_evidence' && (
              <label className="flex items-start gap-2 text-sm text-text">
                <input
                  type="checkbox"
                  checked={residualRisk}
                  onChange={(event) => setResidualRisk(event.target.checked)}
                  className="mt-1"
                />
                <span>
                  Tôi đã đọc lý do và chấp nhận rủi ro còn lại. Đóng cảnh báo
                  với kết luận “chưa đủ bằng chứng” không có nghĩa là đã xác
                  nhận tấn công hay báo động giả.
                </span>
              </label>
            )}
            <div>
              <Button
                onClick={() => approveMutation.mutate()}
                loading={approveMutation.isPending}
                disabled={
                  latest.proposed_conclusion === 'insufficient_evidence' &&
                  !residualRisk
                }
              >
                Phê duyệt kết luận
              </Button>
            </div>
            {approveMutation.isError && (
              <ErrorState
                title="Không thể phê duyệt"
                message={toApiError(approveMutation.error).userMessage}
              />
            )}
          </div>

          {/* --- Reinvestigate ------------------------------------------ */}
          <div className="flex flex-col gap-3 border-t border-border pt-4">
            <label
              htmlFor="reinvestigation-reason"
              className="label-ops text-text-muted"
            >
              Yêu cầu điều tra lại
            </label>
            <textarea
              id="reinvestigation-reason"
              value={reinvestigationReason}
              rows={2}
              onChange={(event) => setReinvestigationReason(event.target.value)}
              className="border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none placeholder:text-degraded focus:border-primary"
              placeholder="Lý do là bắt buộc: điều tra viên cần biết phải làm rõ điều gì…"
            />
            <div>
              <Button
                variant="secondary"
                onClick={() => reinvestigateMutation.mutate()}
                loading={reinvestigateMutation.isPending}
                disabled={!reinvestigationReason.trim()}
              >
                Yêu cầu điều tra lại
              </Button>
            </div>
            {reinvestigateMutation.isError && (
              <ErrorState
                title="Không thể yêu cầu điều tra lại"
                message={toApiError(reinvestigateMutation.error).userMessage}
              />
            )}
          </div>
        </div>
      )}

      {latestReview && !canReview && (
        <div className="border border-border bg-surface-raised p-4 text-sm">
          <p className="heading-ops text-text">
            Quyết định gần nhất: {latestReview.decision}
          </p>
          <p className="mt-1 text-text-muted">
            {formatDateTime(latestReview.reviewed_at)}
            {latestReview.review_comment
              ? ` · ${latestReview.review_comment}`
              : ''}
          </p>
          {latestReview.approved_conclusion && (
            <p className="mt-1 text-text-muted">
              Kết luận được duyệt: {latestReview.approved_conclusion}
              {latestReview.residual_risk_accepted
                ? ' (chấp nhận rủi ro còn lại)'
                : ''}
            </p>
          )}
        </div>
      )}
    </section>
  )
}
