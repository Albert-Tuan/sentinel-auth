/**
 * S-31 / S-32 — Policy Detail (`/policies/:policyId`) and Policy Editor.
 *
 * One screen carries both contracts, because the backend treats them as
 * one object: `GET /policies/{id}` returns the full policy, and the editor
 * writes that same object back with `PUT /policies/{id}`.
 *
 * M15 makes the lifecycle explicit. The screen is driven by `status`, not by
 * the legacy `is_active` / `activated_at` pair:
 *
 *   draft | changes_requested  → the content may be edited, then submitted
 *   pending_review             → the Manager approves or requests changes
 *   approved                   → the Admin activates the exact revision
 *   active | superseded        → frozen: the rules back historical assessments
 *
 * The rules the screen encodes:
 *
 *   - **A policy that has ever been active is FROZEN.** The backend answers
 *     409 "Policy is immutable" for a currently-active policy AND for one
 *     that was activated in the past: their rules are referenced by the
 *     risk assessments they produced.
 *
 *   - **`expected_updated_at` is mandatory on a save.** It is the
 *     optimistic-concurrency token, kept as the STRING the backend
 *     returned: a `Date` round-trip would lose microsecond precision.
 *
 *   - **The server owns `is_active`, `created_by`, `status` and every
 *     timestamp.** The write payload never carries them.
 *
 *   - **Approval and activation are exact-revision operations.** Both send
 *     `expected_revision_id` = the current revision, so a concurrent edit
 *     can never be approved or activated by mistake.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useState } from 'react'
import { Link, useParams } from 'react-router-dom'

import { Badge } from '@/shared/components/Badge'
import { Button } from '@/shared/components/Button'
import { ConfirmDialog } from '@/shared/components/ConfirmDialog'
import { ErrorState } from '@/shared/components/ErrorState'
import { Spinner } from '@/shared/components/Spinner'

import {
  activatePolicy,
  fetchPolicy,
  submitPolicy,
} from '@/lib/api/policies.api'
import { PATHS, policyRevisionsPath, policyReviewsPath } from '@/app/router/paths'
import { useAuthContext } from '@/app/providers/useAuthContext'
import { formatDateTime } from '@/lib/datetime'
import { errorMessage, toApiError } from '@/lib/errors'
import type { PolicyDetail } from '@/types/api'

import { PolicyEditor } from '@/features/policies/components/PolicyEditor'
import { PolicyComparison } from '@/features/policies/components/PolicyComparison'
import { PolicyReviewPanel } from '@/features/policies/components/PolicyReviewPanel'
import {
  POLICY_STATUS_LABEL,
  approvalBadge as approvalBadgeOf,
  isFrozenStatus,
  policyCapabilities,
  statusOf,
} from '@/features/policies/policyLifecycle'
import { shortHash, shortId } from '@/features/policies/policyFormat'

export function PolicyDetailPage() {
  const { policyId = '' } = useParams<{ policyId: string }>()
  const queryClient = useQueryClient()
  const { roles, user } = useAuthContext()

  const policyQuery = useQuery({
    queryKey: ['policies', policyId],
    queryFn: () => fetchPolicy(policyId),
    enabled: Boolean(policyId),
  })

  const [activateOpen, setActivateOpen] = useState(false)
  const [submitOpen, setSubmitOpen] = useState(false)
  const [changeReason, setChangeReason] = useState('')

  /**
   * Whether the editor holds changes that were not saved.
   *
   * Submit and activation operate on the STORED policy — the draft is not
   * part of it.  So an unsaved draft would be silently dropped, and the
   * confirmation says so.
   */
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false)

  const onDirtyChange = useCallback((dirty: boolean) => {
    setHasUnsavedChanges(dirty)
  }, [])

  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: ['policies'] })
  }

  const submitMutation = useMutation({
    mutationFn: (payload: { currentRevisionId: string | undefined; updatedAt: string }) =>
      submitPolicy(policyId, {
        change_reason: changeReason.trim(),
        expected_updated_at: payload.updatedAt,
        current_revision_id: payload.currentRevisionId,
      }),
    onSuccess: async () => {
      setSubmitOpen(false)
      setChangeReason('')
      await invalidate()
    },
  })

  const activateMutation = useMutation({
    mutationFn: (revisionId: string) =>
      activatePolicy(policyId, { expected_revision_id: revisionId }),
    onSuccess: async () => {
      setActivateOpen(false)
      await invalidate()
    },
  })

  if (policyQuery.isPending) {
    return (
      <div className="flex items-center gap-2 text-sm text-text-muted">
        <Spinner /> Đang tải chính sách…
      </div>
    )
  }

  if (policyQuery.isError) {
    return (
      <ErrorState
        title="Không thể tải chính sách"
        message={errorMessage(policyQuery.error)}
        action={
          <Button variant="secondary" onClick={() => void policyQuery.refetch()}>
            Thử lại
          </Button>
        }
      />
    )
  }

  const policy = policyQuery.data
  const status = statusOf(policy)
  const statusBadge = POLICY_STATUS_LABEL[status]
  const approvalBadge = approvalBadgeOf(policy)

  const frozen = isFrozenStatus(status)
  const editable = !frozen

  const capabilities = policyCapabilities(policy, roles, user?.id ?? null)
  const currentRevisionId = policy.current_revision?.id

  return (
    <div className="flex flex-col gap-4">
      <header className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="page-title text-text">
            {policy.name ?? 'Chính sách chưa đặt tên'}
          </h1>
          <Badge tone="info">{policy.version}</Badge>
          <Badge tone={statusBadge.tone}>{statusBadge.label}</Badge>
          <Badge tone={approvalBadge.tone}>{approvalBadge.label}</Badge>
        </div>
        <nav aria-label="Đường dẫn" className="telemetry text-xs text-text-muted">
          <Link to={PATHS.policies} className="hover:text-primary">
            CHÍNH SÁCH
          </Link>
          <span className="px-2 text-degraded">/</span>
          <span className="text-text">{policy.id.slice(0, 8).toUpperCase()}</span>
        </nav>
        {policy.description && (
          <p className="text-sm text-text-muted">{policy.description}</p>
        )}
      </header>

      <PolicyMeta policy={policy} />

      {policy.status_source !== 'lifecycle' && (
        <div
          role="status"
          className="border border-l-4 border-border border-l-warning bg-surface-raised p-3 text-sm text-text-muted"
        >
          Chính sách này đang có hiệu lực nhưng KHÔNG có phê duyệt của quản lý
          (nguồn trạng thái: {policy.status_source}). Trạng thái chưa từng duyệt
          được hiển thị trung thực, không được gán phê duyệt giả.
        </div>
      )}

      {frozen && (
        <div
          role="status"
          className="border border-l-4 border-border border-l-warning bg-surface-raised p-3 text-sm text-text-muted"
        >
          {status === 'active'
            ? 'Chính sách này đang áp dụng trong luồng xác thực nên bị đóng băng. Hãy tạo một phiên bản mới để thay đổi cấu hình.'
            : 'Chính sách này đã từng được kích hoạt nên bị đóng băng: các đánh giá rủi ro lịch sử vẫn tham chiếu tới nó. Hãy tạo một phiên bản mới để thay đổi cấu hình.'}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3 border border-border bg-surface-raised p-4">
        {capabilities.canSubmit && (
          <Button onClick={() => setSubmitOpen(true)}>
            Gửi duyệt phiên bản
          </Button>
        )}
        {capabilities.canActivate && (
          <Button onClick={() => setActivateOpen(true)}>
            Kích hoạt chính sách
          </Button>
        )}
        {capabilities.isSelfReview && (
          <span className="text-xs text-degraded">
            Bạn là người tạo hoặc người gửi phiên bản này nên không thể tự duyệt
            (phân tách trách nhiệm).
          </span>
        )}
        {!capabilities.canWrite &&
          !capabilities.canReview &&
          !capabilities.canActivate && (
            <span className="text-xs text-degraded">
              Vai trò hiện tại không có quyền thao tác trên chính sách này.
            </span>
          )}
        <Link to={policyRevisionsPath(policyId)}>
          <Button variant="secondary">Lịch sử phiên bản</Button>
        </Link>
        <Link to={policyReviewsPath(policyId)}>
          <Button variant="secondary">Lịch sử duyệt</Button>
        </Link>
        <Link to={PATHS.policies}>
          <Button variant="secondary">Về danh sách</Button>
        </Link>
      </div>

      {capabilities.canReview && <PolicyReviewPanel policy={policy} />}

      {/*
        Informational only: when the recorded baseline is absent but a policy
        is active now, comparison_baseline is null and the flag is true. It is
        still shown, and it never requires a re-review.
      */}
      {policy.comparison_baseline && (
        <PolicyComparison
          policy={policy}
          baseline={policy.comparison_baseline}
        />
      )}
      {!policy.comparison_baseline && policy.comparison_baseline_changed && (
        <div className="rounded-md border border-border bg-surface px-3 py-2 text-sm text-text-muted">
          Không còn bản đang áp dụng nào khớp với mốc so sánh đã ghi nhận: một chính sách
          khác đang áp dụng. Đây chỉ là thông tin — không bắt buộc duyệt lại.
        </div>
      )}

      {submitMutation.isError && (
        <ErrorState
          title="Không thể gửi duyệt"
          message={toApiError(submitMutation.error).userMessage}
        />
      )}

      {activateMutation.isError && (
        <ErrorState
          title="Không thể kích hoạt chính sách"
          message={toApiError(activateMutation.error).userMessage}
        />
      )}

      <ConfirmDialog
        open={submitOpen}
        title="Gửi duyệt phiên bản?"
        message={
          <div className="flex flex-col gap-2">
            <p>
              Nội dung hiện tại sẽ được đóng gói thành một phiên bản bất biến để
              quản lý phê duyệt. Sau khi gửi, chính sách không thể chỉnh sửa cho
              tới khi có quyết định.
            </p>
            {hasUnsavedChanges && (
              <p className="text-sm text-warning">
                Bạn còn thay đổi CHƯA LƯU. Phiên bản gửi duyệt là bản đã lưu trên
                máy chủ — các thay đổi chưa lưu sẽ KHÔNG được đưa vào.
              </p>
            )}
            <div className="flex flex-col gap-1">
              <label htmlFor="submit-change-reason" className="label-ops text-text-muted">
                Lý do thay đổi (bắt buộc)
              </label>
              <textarea
                id="submit-change-reason"
                rows={2}
                value={changeReason}
                onChange={(event) => setChangeReason(event.target.value)}
                className="telemetry border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none focus:border-primary"
              />
            </div>
          </div>
        }
        confirmLabel="Gửi duyệt"
        busy={submitMutation.isPending}
        confirmDisabled={changeReason.trim().length === 0}
        onCancel={() => setSubmitOpen(false)}
        onConfirm={() =>
          submitMutation.mutate({
            currentRevisionId,
            updatedAt: policy.updated_at,
          })
        }
      />

      <ConfirmDialog
        open={activateOpen}
        title="Kích hoạt chính sách?"
        message={
          <div className="flex flex-col gap-2">
            <p>
              Chỉ một chính sách có thể được kích hoạt tại một thời điểm. Chính
              sách đang áp dụng sẽ bị tự động thay thế.
            </p>
            <p className="text-xs text-degraded">
              Phiên bản #{policy.current_revision?.revision_number} (
              {shortHash(policy.current_revision?.content_hash)}) sẽ bắt đầu
              được áp dụng cho các lần đăng nhập mới. Các đánh giá rủi ro đã có
              vẫn giữ nguyên.
            </p>
          </div>
        }
        confirmLabel="Kích hoạt"
        busy={activateMutation.isPending}
        confirmDisabled={!currentRevisionId}
        onCancel={() => setActivateOpen(false)}
        onConfirm={() => {
          if (currentRevisionId) activateMutation.mutate(currentRevisionId)
        }}
      />

      <PolicyEditor
        key={policy.id}
        policy={policy}
        readOnly={!editable || !capabilities.canWrite}
        lifecycleStatus={status}
        readOnlyNote={
          frozen
            ? undefined
            : 'Chế độ chỉ đọc — bạn không có quyền sửa chính sách. Việc tạo, sửa và gửi duyệt chính sách thuộc về Security Admin.'
        }
        onDirtyChange={onDirtyChange}
      />
    </div>
  )
}

/**
 * The telemetry grid of the policy.
 *
 * Every timestamp is rendered from the raw string, so the value on screen
 * is exactly the value the backend holds.
 */
function PolicyMeta({ policy }: { policy: PolicyDetail }) {
  const rows: Array<[string, string]> = [
    ['ID', policy.id],
    ['PHIÊN BẢN', policy.version],
    ['SỐ QUY TẮC', String(policy.rules.length)],
    ['TẠO BỞI', shortId(policy.created_by)],
    ['TẠO LÚC', formatDateTime(policy.created_at)],
    ['CẬP NHẬT LÚC', formatDateTime(policy.updated_at)],
    ['REV HIỆN HÀNH', `#${policy.revision_number}`],
    ['KÍCH HOẠT LÚC', policy.activated_at ? formatDateTime(policy.activated_at) : '—'],
    ['DUYỆT LÚC', policy.approved_at ? formatDateTime(policy.approved_at) : '—'],
    ['VÔ HIỆU HOÁ LÚC', policy.deactivated_at ? formatDateTime(policy.deactivated_at) : '—'],
  ]

  return (
    /* Four columns, the same geometry as before M15: the grid reads as a
     * telemetry strip, and the two new governance timestamps fit in the
     * existing rows rather than adding a third line. */
    <dl className="grid grid-cols-2 gap-px border border-border bg-border md:grid-cols-4">
      {rows.map(([label, value]) => (
        <div key={label} className="flex flex-col gap-1 bg-surface-raised p-3">
          <dt className="label-ops text-degraded">{label}</dt>
          <dd className="telemetry break-all text-xs text-text">{value}</dd>
        </div>
      ))}
    </dl>
  )
}
