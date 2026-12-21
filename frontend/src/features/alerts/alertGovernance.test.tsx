/**
 * M16 - investigation governance in the alert detail UI.
 *
 * The frontend mirrors the backend separation of duties:
 *
 *   - the SOC sees the investigation panel and NOT the Manager review;
 *   - the Manager sees the review panel and NOT the SOC controls;
 *   - the submitted investigation is rendered read-only;
 *   - an `insufficient_evidence` approval requires the explicit residual-risk
 *     checkbox, and a reinvestigation requires a reason.
 */

import { beforeEach, describe, expect, it } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import MockAdapter from 'axios-mock-adapter'
import { Route, Routes } from 'react-router-dom'

import { apiClient, __resetClientState } from '@/lib/api/client'
import { __resetStore } from '@/lib/api/tokenStore'
import { ENDPOINTS } from '@/lib/api/endpoints'
import { renderWithProviders } from '@/test/renderApp'
import { makeAuthApi } from '@/test/fixtures'
import type { UserRole } from '@/types/api'

import { AlertDetailPage } from '@/features/alerts/pages/AlertDetailPage'

const ALERT_ID = 'al000000-0000-0000-0000-000000000001'
const ATTEMPT_ID = 'at000000-0000-0000-0000-000000000001'
const INVESTIGATION_ID = 'iv000000-0000-0000-0000-000000000001'

let mock: MockAdapter

beforeEach(() => {
  __resetStore()
  __resetClientState()
  mock = new MockAdapter(apiClient)
})

function makeAlert(overrides: Record<string, unknown> = {}) {
  return {
    id: ALERT_ID,
    login_attempt_id: ATTEMPT_ID,
    policy_id: null,
    status: 'pending_review',
    risk_level: 'critical',
    detection_reason: 'Impossible travel',
    detection_scores: null,
    assigned_to_id: null,
    resolved_by_id: null,
    resolved_at: null,
    resolution: null,
    notes: null,
    created_at: '2026-11-12T08:00:00.000000+00:00',
    updated_at: '2026-11-12T08:30:00.000000+00:00',
    ...overrides,
  }
}

function makeInvestigation(overrides: Record<string, unknown> = {}) {
  return {
    id: INVESTIGATION_ID,
    alert_id: ALERT_ID,
    round_number: 1,
    assigned_soc_id: 'u-soc',
    submitted_by_user_id: 'u-soc',
    subject_user_id: null,
    subject_username: 'alice',
    summary: 'Đăng nhập từ IP lạ',
    reasoning: 'Không khớp thiết bị đã đăng ký',
    evidence_snapshot: null,
    actions_taken: null,
    no_action_rationale: 'Không có phiên đang mở',
    proposed_conclusion: 'confirmed_attack',
    submitted_at: '2026-11-12T09:00:00+00:00',
    ...overrides,
  }
}

function mockReads(alertOverrides: Record<string, unknown> = {}, investigations: unknown[] = []) {
  const alert = makeAlert(alertOverrides)
  mock.onGet(ENDPOINTS.alerts.detail(ALERT_ID)).reply(200, alert)
  mock.onGet(ENDPOINTS.alerts.evidence(ALERT_ID)).reply(200, {
    alert,
    login_attempt: null,
    risk_assessment: null,
    detection_logs: [],
    timeline: [],
  })
  mock.onGet(ENDPOINTS.alerts.timeline(ALERT_ID)).reply(200, [])
  mock.onGet(ENDPOINTS.alerts.investigations(ALERT_ID)).reply(200, investigations)
  mock.onGet(ENDPOINTS.alerts.reviews(ALERT_ID)).reply(200, [])
}

function renderDetail(roles: UserRole[]) {
  return renderWithProviders(
    <Routes>
      <Route path="/alerts/:alertId" element={<AlertDetailPage />} />
    </Routes>,
    {
      initialEntries: [`/alerts/${ALERT_ID}`],
      api: makeAuthApi(roles),
      signedIn: true,
    },
  )
}

describe('M16 alert governance UI', () => {
  it('shows the investigation panel to the SOC and not the Manager review', async () => {
    mockReads()
    renderDetail(['SOC_ANALYST', 'USER'])
    expect(
      await screen.findByRole('heading', { name: /điều tra của soc/i }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { name: /manager xem xét/i }),
    ).not.toBeInTheDocument()
  })

  it('shows the review panel to the Manager and not the SOC controls', async () => {
    mockReads({}, [makeInvestigation()])
    renderDetail(['SECURITY_MANAGER', 'USER'])
    expect(
      await screen.findByRole('heading', { name: /manager xem xét/i }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { name: /điều tra của soc/i }),
    ).not.toBeInTheDocument()
    // The Manager owns no SOC mutation.
    expect(
      screen.queryByRole('button', { name: /xác nhận cảnh báo/i }),
    ).not.toBeInTheDocument()
  })

  it('renders the submitted investigation read-only', async () => {
    mockReads({}, [makeInvestigation()])
    renderDetail(['SOC_ANALYST', 'USER'])
    expect(await screen.findByText(/vòng điều tra #1 đã gửi/i)).toBeInTheDocument()
    expect(screen.queryByLabelText(/tóm tắt điều tra/i)).not.toBeInTheDocument()
  })

  it('approves a confirmed attack', async () => {
    mockReads({}, [makeInvestigation()])
    let body: unknown = null
    mock.onPost(ENDPOINTS.alerts.approve(ALERT_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [
        200,
        {
          id: 'rv-1',
          investigation_id: INVESTIGATION_ID,
          alert_id: ALERT_ID,
          reviewed_by_user_id: 'u-mgr',
          decision: 'approved',
          approved_conclusion: 'confirmed_attack',
          review_comment: null,
          residual_risk_accepted: false,
          reviewed_at: '2026-11-12T10:00:00+00:00',
        },
      ]
    })

    renderDetail(['SECURITY_MANAGER', 'USER'])
    await userEvent.click(
      await screen.findByRole('button', { name: /phê duyệt kết luận/i }),
    )

    await waitFor(() => expect(body).not.toBeNull())
    expect(body).toMatchObject({
      investigation_id: INVESTIGATION_ID,
      residual_risk_accepted: false,
    })
  })

  it('requires the residual-risk acceptance for insufficient evidence', async () => {
    mockReads({}, [makeInvestigation({ proposed_conclusion: 'insufficient_evidence' })])
    renderDetail(['SECURITY_MANAGER', 'USER'])

    const approve = await screen.findByRole('button', {
      name: /phê duyệt kết luận/i,
    })
    expect(approve).toBeDisabled()

    await userEvent.click(
      screen.getByRole('checkbox', { name: /chấp nhận rủi ro còn lại/i }),
    )
    expect(approve).toBeEnabled()
  })

  it('requires a reason to request a reinvestigation', async () => {
    mockReads({}, [makeInvestigation()])
    let body: unknown = null
    mock.onPost(ENDPOINTS.alerts.requestReinvestigation(ALERT_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [
        200,
        {
          id: 'rv-2',
          investigation_id: INVESTIGATION_ID,
          alert_id: ALERT_ID,
          reviewed_by_user_id: 'u-mgr',
          decision: 'request_reinvestigation',
          approved_conclusion: null,
          review_comment: 'Cần log tường lửa',
          residual_risk_accepted: false,
          reviewed_at: '2026-11-12T10:00:00+00:00',
        },
      ]
    })

    renderDetail(['SECURITY_MANAGER', 'USER'])
    const button = await screen.findByRole('button', {
      name: /yêu cầu điều tra lại/i,
    })
    expect(button).toBeDisabled()

    await userEvent.type(
      screen.getByLabelText(/yêu cầu điều tra lại/i),
      'Cần log tường lửa',
    )
    await userEvent.click(button)

    await waitFor(() => expect(body).not.toBeNull())
    expect(body).toMatchObject({
      investigation_id: INVESTIGATION_ID,
      reason: 'Cần log tường lửa',
    })
  })

  it('reports an unknown enforcement outcome instead of success', async () => {
    mockReads({ status: 'acknowledged' })
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply(504, {
      detail: 'The outcome is unknown',
    })

    renderDetail(['SOC_ANALYST', 'USER'])
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    await userEvent.type(screen.getByLabelText(/lý do/i), 'containment')
    await userEvent.click(screen.getByRole('button', { name: /chạy hành động/i }))

    expect(
      await screen.findByText(/không xác định được kết quả/i),
    ).toBeInTheDocument()
    expect(
      screen.queryByText(/^HÀNH ĐỘNG ĐÃ ĐƯỢC ÁP DỤNG$/),
    ).not.toBeInTheDocument()
  })
})
