/**
 * M15 policy governance vocabulary and capability rules.
 *
 * The backend owns the lifecycle; this module only mirrors it so the screen
 * can decide what to SHOW. It never widens a permission: every helper here
 * reflects a role check the backend enforces (`app/policy_governance.py`).
 *
 * The lifecycle is:
 *
 *   draft ──submit──▶ pending_review ──approve──▶ approved ──activate──▶ active
 *     ▲                    │                                              │
 *     │                    └──request changes──▶ changes_requested        │
 *     └────────edit──────────────────────────────────┘                    │
 *                                                                         ▼
 *                                                        (the previous active is superseded)
 *
 * `status` is the lifecycle state. `approval_state` is DERIVED from the
 * review history and is never a second copy of `status`: a bootstrap or
 * legacy policy can be `active` with `approval_state = 'never_reviewed'`.
 */

import type { BadgeTone } from '@/shared/components/Badge'
import type {
  PolicyApprovalState,
  PolicyDetail,
  PolicyStatus,
  PolicyStatusSource,
  PolicySummary,
} from '@/types/api'
import { UserRole } from '@/types/api'

// =============================================================================
// Labels
// =============================================================================

interface Label {
  tone: BadgeTone
  label: string
}

export const POLICY_STATUS_LABEL: Record<PolicyStatus, Label> = {
  draft: { tone: 'neutral', label: 'BẢN NHÁP' },
  pending_review: { tone: 'info', label: 'CHỜ DUYỆT' },
  changes_requested: { tone: 'warning', label: 'CẦN CHỈNH SỬA' },
  approved: { tone: 'success', label: 'ĐÃ DUYỆT' },
  active: { tone: 'success', label: 'ĐANG ÁP DỤNG' },
  superseded: { tone: 'neutral', label: 'ĐÃ BỊ THAY THẾ' },
}

export const APPROVAL_STATE_LABEL: Record<PolicyApprovalState, Label> = {
  never_reviewed: { tone: 'neutral', label: 'NHÁP' },
  pending: { tone: 'info', label: 'CHỜ DUYỆT' },
  approved: { tone: 'success', label: 'ĐÃ DUYỆT' },
  changes_requested: { tone: 'warning', label: 'CẦN SỬA' },
  approval_invalidated: { tone: 'warning', label: 'DUYỆT ĐÃ HỦY' },
}

export const STATUS_SOURCE_LABEL: Record<PolicyStatusSource, string> = {
  lifecycle: '',
  legacy_active: 'KẾ THỪA',
  bootstrap: 'KHỞI TẠO',
}

export const GOVERNANCE_EVENT_LABEL: Record<string, string> = {
  'policy.created': 'Tạo chính sách',
  'policy.edited': 'Chỉnh sửa chính sách',
  'policy.submitted': 'Gửi duyệt',
  'policy.approved': 'Phê duyệt',
  'policy.changes_requested': 'Yêu cầu sửa',
  'policy.approval_invalidated': 'Phê duyệt hết hiệu lực',
  'policy.activated': 'Kích hoạt',
  'policy.superseded': 'Bị thay thế',
}

export function eventLabel(eventType: string): string {
  return GOVERNANCE_EVENT_LABEL[eventType] ?? eventType
}

// =============================================================================
// Lifecycle state
// =============================================================================

/**
 * The lifecycle state of a policy.
 *
 * `status` is authoritative. Older payloads (and fixtures written before
 * M15) do not carry it, so it is derived from the legacy signals when it is
 * missing: active → active, ever activated → superseded, otherwise draft.
 */
export function statusOf(policy: PolicySummary | PolicyDetail): PolicyStatus {
  if (policy.status) return policy.status
  if (policy.is_active) return 'active'
  if (policy.activated_at) return 'superseded'
  return 'draft'
}

/**
 * The approval state of a policy.
 *
 * It is DERIVED by the backend from the review history. A payload that does
 * not carry it (an older fixture, a serialiser without the database) is
 * reported as `never_reviewed`: the safe answer, because it claims no
 * approval.
 */
export function approvalStateOf(
  policy: PolicySummary | PolicyDetail,
): PolicyApprovalState {
  return policy.approval_state ?? 'never_reviewed'
}

/** May the content of this policy be edited? Mirrors `EDITABLE_STATES`. */
export function isEditableStatus(status: PolicyStatus): boolean {
  // 'approved' is editable: a MEANINGFUL edit invalidates the approval and
  // returns the policy to draft; a no-op edit preserves it (backend
  // `edit_policy`). Active and superseded stay frozen.
  return status === 'draft' || status === 'changes_requested' || status === 'approved'
}

/**
 * The approval badge, from the SERVER's provenance and approval state.
 *
 * BINDING (B-08): a `bootstrap` or `legacy_active` policy is NEVER shown as
 * human-approved. Its badge is the provenance, whatever `approval_state`
 * says, because no Manager reviewed it. The frontend never infers an
 * approval from `status`.
 */
export function approvalBadge(policy: PolicySummary | PolicyDetail): Label {
  if (policy.status_source === 'legacy_active') {
    return { tone: 'warning', label: 'KẾ THỪA' }
  }
  if (policy.status_source === 'bootstrap') {
    return { tone: 'warning', label: 'KHỞI TẠO' }
  }
  return APPROVAL_STATE_LABEL[approvalStateOf(policy)]
}

/**
 * The policy is frozen: its rules back risk assessments that were already
 * produced, so the content can no longer change.
 */
export function isFrozenStatus(status: PolicyStatus): boolean {
  return status === 'active' || status === 'superseded'
}

// =============================================================================
// Capabilities
// =============================================================================

export interface PolicyCapabilities {
  /** May write the content (create / edit). */
  canWrite: boolean
  /** May submit the draft for review. */
  canSubmit: boolean
  /** May approve or request changes on the pending revision. */
  canReview: boolean
  /** May activate the approved revision. */
  canActivate: boolean
  /**
   * The reviewer is the author or the submitter.
   *
   * The backend answers 403 for it (`_review_policy`), so the controls are
   * hidden and the reason is shown instead.
   */
  isSelfReview: boolean
}

/**
 * What the caller may do with this policy, right now.
 *
 * Every branch mirrors an endpoint guard AND the lifecycle check the
 * endpoint performs: a button that the backend would refuse is never
 * offered.
 */
export function policyCapabilities(
  policy: PolicySummary | PolicyDetail,
  roles: UserRole[],
  userId: string | null,
): PolicyCapabilities {
  const status = statusOf(policy)

  const hasWriteRole = roles.includes(UserRole.SECURITY_ADMIN)
  const hasReviewRole = roles.includes(UserRole.SECURITY_MANAGER)
  const hasActivateRole = roles.includes(UserRole.SECURITY_ADMIN)

  const isSelfReview =
    hasReviewRole &&
    userId !== null &&
    (('created_by' in policy && policy.created_by === userId) ||
      ('current_revision' in policy &&
        policy.current_revision?.submitted_by_user_id === userId))

  return {
    canWrite: hasWriteRole && isEditableStatus(status),
    canSubmit: hasWriteRole && status === 'draft',
    canReview: hasReviewRole && status === 'pending_review' && !isSelfReview,
    canActivate: hasActivateRole && status === 'approved',
    isSelfReview: hasReviewRole && status === 'pending_review' && isSelfReview,
  }
}
