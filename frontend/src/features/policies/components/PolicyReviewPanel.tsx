/**
 * M15 — the review panel of a submitted policy revision.
 *
 * The Manager reviews the EXACT revision that was submitted:
 * `expected_revision_id` is the current revision's id, and the backend
 * answers 409 "The revision is stale" when it is no longer the current one.
 * The panel therefore takes the id from the policy the screen just read and
 * never from a cached copy.
 *
 * Two decisions:
 *   - approve            → the policy becomes `approved`;
 *   - request changes    → the policy becomes `changes_requested`, and the
 *                          comment is MANDATORY (the backend and the
 *                          database both refuse an empty one).
 *
 * The backend refuses a self-review with a 403 even when the caller holds
 * the Manager role, so the panel is not rendered for the author or the
 * submitter.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { Button } from '@/shared/components/Button'
import { ConfirmDialog } from '@/shared/components/ConfirmDialog'
import { ErrorState } from '@/shared/components/ErrorState'

import { approvePolicy, requestPolicyChanges } from '@/lib/api/policies.api'
import { toApiError } from '@/lib/errors'
import type { PolicyDetail } from '@/types/api'

export interface PolicyReviewPanelProps {
  policy: PolicyDetail
}

export function PolicyReviewPanel({ policy }: PolicyReviewPanelProps) {
  const queryClient = useQueryClient()
  const [comment, setComment] = useState('')
  const [dialog, setDialog] = useState<'approve' | 'request_changes' | null>(null)

  const revisionId = policy.current_revision?.id

  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: ['policies'] })
  }

  const approveMutation = useMutation({
    mutationFn: () =>
      approvePolicy(policy.id, {
        expected_revision_id: revisionId ?? '',
        review_comment: comment.trim() || undefined,
      }),
    onSuccess: async () => {
      setDialog(null)
      setComment('')
      await invalidate()
    },
  })

  const changesMutation = useMutation({
    mutationFn: () =>
      requestPolicyChanges(policy.id, {
        expected_revision_id: revisionId ?? '',
        review_comment: comment.trim(),
      }),
    onSuccess: async () => {
      setDialog(null)
      setComment('')
      await invalidate()
    },
  })

  const mutation = dialog === 'approve' ? approveMutation : changesMutation

  return (
    <section
      aria-labelledby="policy-review-heading"
      className="flex flex-col gap-3 border border-border bg-surface-raised p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-2">
        <h2 id="policy-review-heading" className="heading-ops text-text">
          DUYỆT PHIÊN BẢN
        </h2>
        <span className="telemetry text-xs text-text-muted">
          {revisionId
            ? `REV #${policy.current_revision?.revision_number} · ${shortHash(
                policy.current_revision?.content_hash,
              )}`
            : 'KHÔNG CÓ PHIÊN BẢN HIỆN HÀNH'}
        </span>
      </div>

      <p className="text-sm text-text-muted">
        Bạn có thể phê duyệt hoặc yêu cầu sửa đúng phiên bản đã được gửi duyệt.
        Việc kích hoạt thuộc về Security Admin sau khi phiên bản được duyệt.
      </p>

      <div className="flex flex-col gap-1">
        <label htmlFor="review-comment" className="label-ops text-text-muted">
          Nhận xét (bắt buộc khi yêu cầu sửa)
        </label>
        <textarea
          id="review-comment"
          value={comment}
          rows={2}
          onChange={(event) => setComment(event.target.value)}
          className="telemetry border border-border bg-surface-sunken px-3 py-2 text-sm text-text outline-none focus:border-primary"
        />
      </div>

      <div className="flex flex-wrap gap-2">
        <Button
          onClick={() => setDialog('approve')}
          disabled={!revisionId}
        >
          Phê duyệt
        </Button>
        <Button
          variant="secondary"
          onClick={() => setDialog('request_changes')}
          disabled={!revisionId || comment.trim().length === 0}
        >
          Yêu cầu sửa
        </Button>
      </div>

      {mutation.isError && (
        <ErrorState
          title="Không thể hoàn tất quyết định duyệt"
          message={toApiError(mutation.error).userMessage}
        />
      )}

      <ConfirmDialog
        open={dialog !== null}
        title={
          dialog === 'approve' ? 'Phê duyệt phiên bản?' : 'Yêu cầu sửa phiên bản?'
        }
        message={
          <div className="flex flex-col gap-2">
            <p>
              Quyết định áp dụng cho phiên bản #{policy.current_revision?.revision_number}{' '}
              ({shortHash(policy.current_revision?.content_hash)}).
            </p>
            {dialog === 'request_changes' ? (
              <p className="text-sm text-text">Nhận xét: {comment.trim()}</p>
            ) : (
              <p className="text-xs text-degraded">
                Sau khi duyệt, Security Admin có thể kích hoạt phiên bản này.
                Mọi chỉnh sửa nội dung sau đó sẽ làm phê duyệt mất hiệu lực.
              </p>
            )}
          </div>
        }
        confirmLabel={dialog === 'approve' ? 'Phê duyệt' : 'Yêu cầu sửa'}
        busy={mutation.isPending}
        onCancel={() => setDialog(null)}
        onConfirm={() => mutation.mutate()}
      />
    </section>
  )
}

/** The first 12 hex characters of a `sha256:<hex>` hash. */
function shortHash(hash: string | null | undefined): string {
  if (!hash) return '—'
  const hex = hash.startsWith('sha256:') ? hash.slice('sha256:'.length) : hash
  return `${hex.slice(0, 12)}…`
}
