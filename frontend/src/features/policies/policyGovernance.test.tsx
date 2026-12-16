/**
 * M15 — the policy governance workflow (frontend).
 *
 * The backend owns every transition; these tests pin what the SCREEN does
 * with the contract:
 *
 *   - the lifecycle badge comes from `status`, and the approval badge from
 *     the DERIVED `approval_state` — a bootstrap policy is `active` and
 *     `never_reviewed` at once, and the screen never claims an approval
 *     that never happened;
 *   - the Admin submits from `draft` with a mandatory change reason;
 *   - the Manager reviews the EXACT revision (`expected_revision_id`) and
 *     is not offered the review of their own submission;
 *   - the Admin activates ONLY an approved revision, naming it;
 *   - the revision and review histories render the server's reasons.
 */

import { beforeEach, describe, expect, it } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import MockAdapter from 'axios-mock-adapter'
import { Route, Routes } from 'react-router-dom'

import { apiClient, __resetClientState } from '@/lib/api/client'
import { __resetStore } from '@/lib/api/tokenStore'
import { ENDPOINTS } from '@/lib/api/endpoints'
import { renderWithProviders } from '@/test/renderApp'
import { makeAuthApi } from '@/test/fixtures'
import type { UserRole } from '@/types/api'

import { PolicyListPage } from '@/features/policies/pages/PolicyListPage'
import { PolicyDetailPage } from '@/features/policies/pages/PolicyDetailPage'
import { PolicyRevisionsPage } from '@/features/policies/pages/PolicyRevisionsPage'
import { PolicyReviewsPage } from '@/features/policies/pages/PolicyReviewsPage'

const POLICY_ID = 'p000000-0000-0000-0000-000000000001'
const REVISION_ID = 'r000000-0000-0000-0000-000000000001'
const ADMIN_ID = 'a000000-0000-0000-0000-000000000009'
const MANAGER_ID = 'a000000-0000-0000-0000-000000000010'
const UPDATED_AT = '2026-11-20T09:15:00.123456+00:00'

let mock: MockAdapter

beforeEach(() => {
  __resetStore()
  __resetClientState()
  mock = new MockAdapter(apiClient)
})

const revision = {
  id: REVISION_ID,
  revision_number: 1,
  content_hash: 'sha256:0123456789abcdef0123456789abcdef',
  change_reason: 'Siết ngưỡng HIGH sau sự cố',
  submitted_by_user_id: ADMIN_ID,
  submitted_at: '2026-11-20T09:00:00.000000+00:00',
  validation_evidence: {},
  is_current: true,
  is_approved: false,
  decision: null,
  reviewed_by_user_id: null,
  reviewed_at: null,
}

function makeDetail(overrides: Record<string, unknown> = {}) {
  return {
    id: POLICY_ID,
    version: 'v1.2',
    name: 'Phát hiện đăng nhập bất thường',
    description: 'Quy tắc heuristic kết hợp Isolation Forest',
    rules: [
      {
        name: 'fail_count_24h',
        field: 'fail_count_24h',
        operator: '>',
        value: 5,
        weight: 0.4,
        score: 0.6,
        enabled: true,
        description: null,
      },
    ],
    config: {
      weights: { rule: 0.4, ml: 0.6 },
      thresholds: { low: 0.25, medium: 0.5, high: 0.75 },
    },
    is_active: false,
    created_by: ADMIN_ID,
    created_at: '2026-11-01T03:04:00.000000+00:00',
    updated_at: UPDATED_AT,
    activated_at: null,
    deactivated_at: null,
    status: 'draft',
    status_source: 'lifecycle',
    approval_state: 'never_reviewed',
    approved: false,
    pending_review: false,
    revision_number: 0,
    current_revision: null,
    approved_revision: null,
    approved_at: null,
    superseded_at: null,
    comparison_baseline: null,
    comparison_baseline_changed: false,
    ...overrides,
  }
}

function renderDetail(roles: UserRole[]) {
  return renderWithProviders(
    <Routes>
      <Route path="/policies/:policyId" element={<PolicyDetailPage />} />
    </Routes>,
    {
      initialEntries: [`/policies/${POLICY_ID}`],
      api: makeAuthApi(roles),
      signedIn: true,
    },
  )
}

describe('M15 lifecycle presentation', () => {
  it('shows the lifecycle badge from status', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ status: 'pending_review' }),
    )

    renderDetail(['SECURITY_ADMIN', 'USER'])

    expect(await screen.findByText('CHỜ DUYỆT')).toBeInTheDocument()
  })

  it('reports a bootstrap policy as active AND never reviewed', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({
        status: 'active',
        status_source: 'bootstrap',
        approval_state: 'never_reviewed',
        is_active: true,
        activated_at: '2026-11-02T00:00:00.000000+00:00',
      }),
    )

    renderDetail(['SOC_ANALYST', 'USER'])

    expect(await screen.findByText('ĐANG ÁP DỤNG')).toBeInTheDocument()
    // B-08: the badge is the PROVENANCE, never a fabricated approval.
    expect(screen.getByText('KHỞI TẠO')).toBeInTheDocument()
    expect(screen.queryByText('CHƯA TỪNG DUYỆT')).not.toBeInTheDocument()
    // The provenance is stated instead of a fabricated approval.
    expect(screen.getByText(/KHÔNG có phê duyệt của quản lý/i)).toBeInTheDocument()
  })

  it('lists the lifecycle and the approval state separately', async () => {
    mock.onGet(ENDPOINTS.policies.list).reply(200, [
      {
        id: POLICY_ID,
        version: 'v1.0',
        name: 'Bootstrap',
        description: null,
        rule_count: 1,
        is_active: true,
        created_at: '2026-11-01T03:04:00.000000+00:00',
        activated_at: '2026-11-02T00:00:00.000000+00:00',
        status: 'active',
        status_source: 'bootstrap',
        approval_state: 'never_reviewed',
        revision_number: 0,
        review_state: 'none',
        approved: false,
        pending_review: false,
      },
    ])

    renderWithProviders(
      <Routes>
        <Route path="/policies" element={<PolicyListPage />} />
      </Routes>,
      {
        initialEntries: ['/policies'],
        api: makeAuthApi(['SECURITY_ADMIN', 'USER']),
        signedIn: true,
      },
    )

    expect(await screen.findByText('ĐANG ÁP DỤNG')).toBeInTheDocument()
    expect(screen.getByText('KHỞI TẠO')).toBeInTheDocument()
  })

  it('labels a legacy active policy as KE THUA, not as approved', async () => {
    mock.onGet(ENDPOINTS.policies.list).reply(200, [
      {
        id: POLICY_ID,
        version: 'v1.0',
        name: 'Legacy',
        description: null,
        rule_count: 1,
        is_active: true,
        created_at: '2026-11-01T03:04:00.000000+00:00',
        activated_at: '2026-11-02T00:00:00.000000+00:00',
        status: 'active',
        status_source: 'legacy_active',
        // A legacy row could carry a stale-looking approval_state; the
        // provenance must win.
        approval_state: 'approved',
        revision_number: 0,
        review_state: 'none',
        approved: false,
        pending_review: false,
      },
    ])

    renderWithProviders(
      <Routes>
        <Route path="/policies" element={<PolicyListPage />} />
      </Routes>,
      {
        initialEntries: ['/policies'],
        api: makeAuthApi(['SECURITY_ADMIN', 'USER']),
        signedIn: true,
      },
    )

    expect(await screen.findByText('KẾ THỪA')).toBeInTheDocument()
    expect(screen.queryByText('ĐÃ DUYỆT')).not.toBeInTheDocument()
  })
})

describe('M15 submit', () => {
  it('submits a draft with a mandatory change reason, token and the current revision', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ revision_number: 1, current_revision: revision }),
    )
    let body: Record<string, unknown> = {}
    mock.onPost(ENDPOINTS.policies.submit(POLICY_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [201, { policy_id: POLICY_ID, status: 'pending_review', current_revision: revision }]
    })

    const user = userEvent.setup()
    renderDetail(['SECURITY_ADMIN', 'USER'])

    await user.click(
      await screen.findByRole('button', { name: /gửi duyệt phiên bản/i }),
    )

    const dialog = await screen.findByRole('dialog')
    const confirm = within(dialog).getByRole('button', { name: /gửi duyệt/i })
    // The change reason is mandatory: the backend refuses a blank one and
    // the dialog does not send what the backend would refuse.
    expect(confirm).toBeDisabled()

    await user.type(
      within(dialog).getByLabelText(/lý do thay đổi/i),
      'Siết ngưỡng HIGH',
    )
    await user.click(within(dialog).getByRole('button', { name: /gửi duyệt/i }))

    await waitFor(() => {
      expect(body).not.toEqual({})
    })
    expect(body.change_reason).toBe('Siết ngưỡng HIGH')
    // The mandatory content-concurrency token: the updated_at the client
    // last read. A concurrent edit advances it and the submit is refused.
    expect(body.expected_updated_at).toBe(UPDATED_AT)
    // The submission also names the revision it is based on.
    expect(body.current_revision_id).toBe(REVISION_ID)
  })

  it('does not offer the submit to a non-admin', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())

    renderDetail(['SOC_ANALYST', 'USER'])

    await screen.findByLabelText('Tên quy tắc')
    expect(
      screen.queryByRole('button', { name: /gửi duyệt phiên bản/i }),
    ).toBeNull()
  })
})

describe('M15 review', () => {
  it('lets a manager approve the exact pending revision', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ status: 'pending_review', approval_state: 'pending', current_revision: revision }),
    )
    let body: Record<string, unknown> = {}
    mock.onPost(ENDPOINTS.policies.approve(POLICY_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [
        200,
        {
          policy_id: POLICY_ID,
          status: 'approved',
          approved_revision: revision,
          approved_at: '2026-11-20T10:00:00.000000+00:00',
          review: {
            id: 'v000000-0000-0000-0000-000000000001',
            decision: 'approved',
            review_comment: null,
            reviewed_by_user_id: MANAGER_ID,
            reviewed_at: '2026-11-20T10:00:00.000000+00:00',
          },
        },
      ]
    })

    const user = userEvent.setup()
    renderDetail(['SECURITY_MANAGER', 'USER'])

    await user.click(await screen.findByRole('button', { name: /^phê duyệt$/i }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: /phê duyệt/i }))

    await waitFor(() => {
      expect(body).not.toEqual({})
    })
    expect(body.expected_revision_id).toBe(REVISION_ID)
  })

  it('requires a comment to request changes', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ status: 'pending_review', approval_state: 'pending', current_revision: revision }),
    )

    renderDetail(['SECURITY_MANAGER', 'USER'])

    await screen.findByRole('button', { name: /^phê duyệt$/i })

    const requestChanges = screen.getByRole('button', { name: /yêu cầu sửa/i })
    expect(requestChanges).toBeDisabled()
  })

  it('hides the review from the submitter (separation of duties)', async () => {
    const ownRevision = { ...revision, submitted_by_user_id: '99999999-0000-0000-0000-000000000001' }
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({
        status: 'pending_review',
        approval_state: 'pending',
        current_revision: ownRevision,
        created_by: '99999999-0000-0000-0000-000000000001',
      }),
    )

    renderDetail(['SECURITY_MANAGER', 'USER'])

    // The test user is 99999999-…0001 (see makeUser), the submitter.
    expect(
      await screen.findByText(/không thể tự duyệt/i),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^phê duyệt$/i })).toBeNull()
  })

  it('does not offer the review to a SOC analyst', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ status: 'pending_review', current_revision: revision }),
    )

    renderDetail(['SOC_ANALYST', 'USER'])

    await screen.findByLabelText('Tên quy tắc')
    expect(screen.queryByRole('button', { name: /^phê duyệt$/i })).toBeNull()
  })
})

describe('M15 activation', () => {
  it('activates only an approved revision, naming it', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({
        status: 'approved',
        approval_state: 'approved',
        revision_number: 1,
        current_revision: { ...revision, is_approved: true, decision: 'approved' },
      }),
    )
    let body: Record<string, unknown> = {}
    mock.onPost(ENDPOINTS.policies.activate(POLICY_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [
        200,
        {
          status: 'activated',
          version: 'v1.2',
          policy_id: POLICY_ID,
          activated_at: '2026-11-21T00:00:00.000000+00:00',
          activated_revision: { id: REVISION_ID, revision_number: 1, content_hash: revision.content_hash },
          superseded_policy: null,
          comparison_baseline_changed: false,
        },
      ]
    })

    const user = userEvent.setup()
    renderDetail(['SECURITY_ADMIN', 'USER'])

    await user.click(
      await screen.findByRole('button', { name: /kích hoạt chính sách/i }),
    )
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: /kích hoạt/i }))

    await waitFor(() => {
      expect(body).not.toEqual({})
    })
    expect(body.expected_revision_id).toBe(REVISION_ID)
  })

  it('does not offer the activation of a pending revision', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ status: 'pending_review', current_revision: revision }),
    )

    renderDetail(['SECURITY_ADMIN', 'USER'])

    await screen.findByLabelText('Tên quy tắc')
    expect(
      screen.queryByRole('button', { name: /kích hoạt chính sách/i }),
    ).toBeNull()
  })
})

describe('M15 revision and review history', () => {
  it('renders the revisions with their eligibility reason', async () => {
    mock.onGet(ENDPOINTS.policies.revisions(POLICY_ID)).reply(200, {
      policy_id: POLICY_ID,
      revisions: [
        {
          ...revision,
          decision: 'approved',
          reviewed_by_user_id: MANAGER_ID,
          reviewed_at: '2026-11-20T10:00:00.000000+00:00',
          eligible_for_activation: false,
          ineligible_reason: 'the policy content changed after this revision was approved',
        },
      ],
    })

    renderWithProviders(
      <Routes>
        <Route path="/policies/:policyId/revisions" element={<PolicyRevisionsPage />} />
      </Routes>,
      {
        initialEntries: [`/policies/${POLICY_ID}/revisions`],
        api: makeAuthApi(['SECURITY_MANAGER', 'USER']),
        signedIn: true,
      },
    )

    expect(await screen.findByText('REV #1')).toBeInTheDocument()
    expect(
      screen.getByText(/content changed after this revision was approved/i),
    ).toBeInTheDocument()
  })

  it('renders the review decisions and the governance events', async () => {
    mock.onGet(ENDPOINTS.policies.reviews(POLICY_ID)).reply(200, {
      policy_id: POLICY_ID,
      approval_state: 'approved',
      approved: true,
      reviews: [
        {
          id: 'v000000-0000-0000-0000-000000000001',
          revision_id: REVISION_ID,
          revision_number: 1,
          decision: 'approved',
          review_comment: 'Đồng ý',
          reviewed_by_user_id: MANAGER_ID,
          reviewed_at: '2026-11-20T10:00:00.000000+00:00',
          revision_content_hash: revision.content_hash,
          eligible_for_activation: true,
          ineligible_reason: null,
        },
      ],
      events: [
        {
          id: 'e000000-0000-0000-0000-000000000001',
          policy_id: POLICY_ID,
          revision_id: REVISION_ID,
          actor_user_id: ADMIN_ID,
          actor_role: 'SECURITY_ADMIN',
          event_type: 'policy.submitted',
          previous_state: 'draft',
          new_state: 'pending_review',
          content_hash: revision.content_hash,
          details: {},
          created_at: '2026-11-20T09:00:00.000000+00:00',
        },
      ],
    })

    renderWithProviders(
      <Routes>
        <Route path="/policies/:policyId/reviews" element={<PolicyReviewsPage />} />
      </Routes>,
      {
        initialEntries: [`/policies/${POLICY_ID}/reviews`],
        api: makeAuthApi(['SECURITY_MANAGER', 'USER']),
        signedIn: true,
      },
    )

    expect(await screen.findByText('Đồng ý')).toBeInTheDocument()
    expect(screen.getByText('Gửi duyệt')).toBeInTheDocument()
    expect(screen.getByText(/draft → pending_review/)).toBeInTheDocument()
  })
})
