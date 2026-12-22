/**
 * M15 — the immutable revision history of a policy.
 *
 * Every submission is a row that never changes. The backend annotates each
 * revision with the decision it received and whether it is still
 * `eligible_for_activation`; when it is not, `ineligible_reason` says why
 * ("the policy content changed after this revision was approved"). The
 * screen shows the reason verbatim instead of hiding the row: an approval
 * that was invalidated by a later edit is part of the audit trail.
 */

import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'

import { Badge } from '@/shared/components/Badge'
import { Button } from '@/shared/components/Button'
import { EmptyState } from '@/shared/components/EmptyState'
import { ErrorState } from '@/shared/components/ErrorState'
import { Spinner } from '@/shared/components/Spinner'

import { fetchPolicyRevisions } from '@/lib/api/policies.api'
import { errorMessage } from '@/lib/errors'

import { shortHash, shortId, timestamp } from '@/features/policies/policyFormat'

export interface PolicyRevisionHistoryProps {
  policyId: string
}

export function PolicyRevisionHistory({ policyId }: PolicyRevisionHistoryProps) {
  const query = useQuery({
    queryKey: ['policies', policyId, 'revisions'],
    queryFn: () => fetchPolicyRevisions(policyId),
  })

  if (query.isPending) {
    return (
      <div className="flex items-center gap-2 text-sm text-text-muted">
        <Spinner /> Đang tải lịch sử phiên bản…
      </div>
    )
  }

  if (query.isError) {
    return (
      <ErrorState
        title="Không thể tải lịch sử phiên bản"
        message={errorMessage(query.error)}
        action={
          <Button variant="secondary" onClick={() => void query.refetch()}>
            Thử lại
          </Button>
        }
      />
    )
  }

  const revisions = query.data.revisions

  return (
    <section
      aria-labelledby="policy-revisions-heading"
      className="flex flex-col gap-3 border border-border bg-surface-raised p-4"
    >
      <div className="flex items-center justify-between border-b border-border pb-2">
        <h2 id="policy-revisions-heading" className="heading-ops text-text">
          LỊCH SỬ PHIÊN BẢN
        </h2>
        <Badge tone="info">{revisions.length} PHIÊN BẢN</Badge>
      </div>

      {revisions.length === 0 && (
        <EmptyState
          title="Chưa có phiên bản nào"
          description="Chính sách chưa từng được gửi duyệt."
        />
      )}

      <ol className="flex flex-col gap-2">
        {revisions.map((revision) => (
          <li
            key={revision.id}
            className="flex flex-col gap-2 border border-border bg-surface-sunken p-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="telemetry text-xs font-bold text-text">
                REV #{revision.revision_number}
              </span>
              <span className="telemetry text-xs text-secondary">
                {shortHash(revision.content_hash)}
              </span>
              {revision.is_current && <Badge tone="info">HIỆN HÀNH</Badge>}
              {revision.is_approved && <Badge tone="success">ĐÃ DUYỆT</Badge>}
              {revision.decision === 'approved' && (
                <Badge tone="success">QUYẾT ĐỊNH: DUYỆT</Badge>
              )}
              {revision.decision === 'changes_requested' && (
                <Badge tone="warning">QUYẾT ĐỊNH: YÊU CẦU SỬA</Badge>
              )}
              {revision.eligible_for_activation === true && (
                <Badge tone="success">CÓ THỂ KÍCH HOẠT</Badge>
              )}
            </div>

            <p className="text-sm text-text">{revision.change_reason}</p>

            <div className="flex flex-wrap gap-x-4 gap-y-1 telemetry text-xs text-text-muted">
              <span>GỬI BỞI: {shortId(revision.submitted_by_user_id)}</span>
              <span>GỬI LÚC: {timestamp(revision.submitted_at)}</span>
              {revision.reviewed_by_user_id && (
                <span>DUYỆT BỞI: {shortId(revision.reviewed_by_user_id)}</span>
              )}
              {revision.reviewed_at && (
                <span>DUYỆT LÚC: {timestamp(revision.reviewed_at)}</span>
              )}
            </div>

            {revision.ineligible_reason && (
              <p className="border border-l-4 border-border border-l-warning bg-surface-raised p-2 text-xs text-text-muted">
                Không thể kích hoạt: {revision.ineligible_reason}
              </p>
            )}
          </li>
        ))}
      </ol>

      <Link to={`/policies/${policyId}`} className="self-start">
        <Button variant="secondary">Về chi tiết chính sách</Button>
      </Link>
    </section>
  )
}
