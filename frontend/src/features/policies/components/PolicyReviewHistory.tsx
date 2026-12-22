/**
 * M15 — the review decisions and the governance events of a policy.
 *
 * Two lists, and they are not the same thing:
 *
 *   - `reviews` are the DECISIONS (approve / request changes) with the exact
 *     revision they were made on and its content hash. A decision is never
 *     deleted; when a later edit invalidates it, `ineligible_reason` says so.
 *
 *   - `events` are the authoritative governance trail the Detection database
 *     wrote in the same transaction as the change (`policy.submitted`,
 *     `policy.approved`, `policy.activated`, `policy.superseded`, …). The
 *     `correlation_id` in the details ties an activation to its supersession.
 */

import { useQuery } from '@tanstack/react-query'

import { Badge } from '@/shared/components/Badge'
import { Button } from '@/shared/components/Button'
import { EmptyState } from '@/shared/components/EmptyState'
import { ErrorState } from '@/shared/components/ErrorState'
import { Spinner } from '@/shared/components/Spinner'

import { fetchPolicyReviews } from '@/lib/api/policies.api'
import { errorMessage } from '@/lib/errors'

import { eventLabel } from '@/features/policies/policyLifecycle'
import { shortHash, shortId, timestamp } from '@/features/policies/policyFormat'

export interface PolicyReviewHistoryProps {
  policyId: string
}

export function PolicyReviewHistory({ policyId }: PolicyReviewHistoryProps) {
  const query = useQuery({
    queryKey: ['policies', policyId, 'reviews'],
    queryFn: () => fetchPolicyReviews(policyId),
  })

  if (query.isPending) {
    return (
      <div className="flex items-center gap-2 text-sm text-text-muted">
        <Spinner /> Đang tải lịch sử duyệt…
      </div>
    )
  }

  if (query.isError) {
    return (
      <ErrorState
        title="Không thể tải lịch sử duyệt"
        message={errorMessage(query.error)}
        action={
          <Button variant="secondary" onClick={() => void query.refetch()}>
            Thử lại
          </Button>
        }
      />
    )
  }

  const { reviews, events } = query.data

  return (
    <section
      aria-labelledby="policy-reviews-heading"
      className="flex flex-col gap-4 border border-border bg-surface-raised p-4"
    >
      <div className="flex items-center justify-between border-b border-border pb-2">
        <h2 id="policy-reviews-heading" className="heading-ops text-text">
          LỊCH SỬ DUYỆT & KIỂM TOÁN
        </h2>
        <div className="flex gap-2">
          <Badge tone="info">{reviews.length} QUYẾT ĐỊNH</Badge>
          <Badge tone="neutral">{events.length} SỰ KIỆN</Badge>
        </div>
      </div>

      <h3 className="label-ops text-text-muted">QUYẾT ĐỊNH DUYỆT</h3>
      {reviews.length === 0 ? (
        <EmptyState
          title="Chưa có quyết định duyệt"
          description="Chưa quản lý nào duyệt hoặc yêu cầu sửa chính sách này."
        />
      ) : (
        <ul className="flex flex-col gap-2">
          {reviews.map((review) => (
            <li
              key={review.id}
              className="flex flex-col gap-1 border border-border bg-surface-sunken p-3"
            >
              <div className="flex flex-wrap items-center gap-2">
                <Badge
                  tone={review.decision === 'approved' ? 'success' : 'warning'}
                >
                  {review.decision === 'approved' ? 'PHÊ DUYỆT' : 'YÊU CẦU SỬA'}
                </Badge>
                <span className="telemetry text-xs text-text-muted">
                  REV #{review.revision_number ?? '?'} ·{' '}
                  {shortHash(review.revision_content_hash)}
                </span>
                {review.eligible_for_activation && (
                  <Badge tone="success">CÒN HIỆU LỰC</Badge>
                )}
              </div>
              {review.review_comment && (
                <p className="text-sm text-text">{review.review_comment}</p>
              )}
              <span className="telemetry text-xs text-text-muted">
                {shortId(review.reviewed_by_user_id)} · {timestamp(review.reviewed_at)}
              </span>
              {review.ineligible_reason && (
                <span className="text-xs text-warning">
                  Không còn hiệu lực: {review.ineligible_reason}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}

      <h3 className="label-ops text-text-muted">SỰ KIỆN QUẢN TRỊ</h3>
      {events.length === 0 ? (
        <EmptyState
          title="Chưa có sự kiện quản trị"
          description="Chính sách chưa phát sinh sự kiện nào trong nhật ký quản trị."
        />
      ) : (
        <ol className="flex flex-col gap-1">
          {events.map((event) => (
            <li
              key={event.id}
              className="grid grid-cols-1 gap-1 border border-border bg-surface-sunken p-2 text-xs sm:grid-cols-[10rem_1fr_auto]"
            >
              <span className="telemetry text-text">{eventLabel(event.event_type)}</span>
              <span className="text-text-muted">
                {event.previous_state ?? '∅'} → {event.new_state ?? '∅'}
                {typeof event.details?.correlation_id === 'string' && (
                  <> · tương quan {shortHash(event.details.correlation_id as string)}</>
                )}
              </span>
              <span className="telemetry text-text-muted">
                {shortId(event.actor_user_id)} ({event.actor_role}) ·{' '}
                {timestamp(event.created_at)}
              </span>
            </li>
          ))}
        </ol>
      )}
    </section>
  )
}
