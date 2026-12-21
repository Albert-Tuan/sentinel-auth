/**
 * Stage 5 — S-21 Alert mutations.
 *
 * The workflow panel talks to five mutation endpoints, and each one has a
 * failure mode the UI must not blur together:
 *
 *   - acknowledge / resolve / assign → 409 when the alert was already
 *     closed, and the alert becomes immutable after a resolve;
 *   - the protective action → 502 when the Detection Engine could not
 *     complete the action INSIDE Core, which means the action was NOT
 *     applied. A success banner here would be a lie;
 *   - the note → written as a `note_added` timeline event, because the
 *     backend has no dedicated note route (gap G-9);
 *   - the assignee field → a `soc_analysts.id` UUID, validated on the
 *     client, because an invalid UUID would reach PostgreSQL as a bad
 *     cast and come back as a 500.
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

import { AlertDetailPage } from '@/features/alerts/pages/AlertDetailPage'

const ALERT_ID = 'al000000-0000-0000-0000-000000000001'
const ATTEMPT_ID = 'at000000-0000-0000-0000-000000000001'
const VALID_ASSIGNEE = '8f3c0000-0000-4000-8000-00000000000a'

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
    policy_id: 'po000000-0000-0000-0000-000000000001',
    status: 'open',
    risk_level: 'high',
    detection_reason: 'Impossible travel: combined=0.7500',
    detection_scores: { combined_score: 0.75 },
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

function mockReads(alertOverrides: Record<string, unknown> = {}) {
  mock.onGet(ENDPOINTS.alerts.detail(ALERT_ID)).reply(200, makeAlert(alertOverrides))
  mock.onGet(ENDPOINTS.alerts.evidence(ALERT_ID)).reply(200, {
    alert: makeAlert(alertOverrides),
    login_attempt: null,
    risk_assessment: null,
    detection_logs: [],
    timeline: [],
  })
  mock.onGet(ENDPOINTS.alerts.timeline(ALERT_ID)).reply(200, [])
}

function renderDetail() {
  return renderWithProviders(
    <Routes>
      <Route path="/alerts/:alertId" element={<AlertDetailPage />} />
    </Routes>,
    {
      initialEntries: [`/alerts/${ALERT_ID}`],
      api: makeAuthApi(['SOC_ANALYST', 'USER']),
      signedIn: true,
    },
  )
}

describe('S-21 Alert mutations', () => {
  it('acknowledges an open alert', async () => {
    mockReads()
    let body: unknown = null
    mock.onPost(ENDPOINTS.alerts.acknowledge(ALERT_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [200, makeAlert({ status: 'acknowledged' })]
    })

    renderDetail()

    const button = await screen.findByRole('button', {
      name: /xác nhận cảnh báo/i,
    })
    await userEvent.click(button)

    await waitFor(() => expect(body).not.toBeNull())
    expect(body).toEqual({})
  })

  it('sends the note as a note_added timeline event', async () => {
    mockReads()
    let body: unknown = null
    mock.onPost(ENDPOINTS.alerts.timeline(ALERT_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [201, { id: 'tl-1', alert_id: ALERT_ID, event_type: 'note_added' }]
    })

    renderDetail()

    const textarea = await screen.findByLabelText(/ghi chú điều tra/i)
    await userEvent.type(textarea, 'Đã kiểm tra log từ firewall')
    await userEvent.click(screen.getByRole('button', { name: /thêm ghi chú/i }))

    await waitFor(() => expect(body).not.toBeNull())
    expect(body).toEqual({
      event_type: 'note_added',
      comment: 'Đã kiểm tra log từ firewall',
    })
  })

  it('submits an investigation for review instead of resolving directly', async () => {
    // M16: the direct resolve is gone from the UI. The SOC submits an
    // investigation and the Manager decides.
    mockReads({ status: 'in_progress' })
    mock.onGet(ENDPOINTS.alerts.investigations(ALERT_ID)).reply(200, [])
    let body: unknown = null
    mock.onPost(ENDPOINTS.alerts.submitReview(ALERT_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [
        200,
        {
          id: 'inv-1',
          alert_id: ALERT_ID,
          round_number: 1,
          assigned_soc_id: 'u1',
          submitted_by_user_id: 'u1',
          summary: config.data ? 'ok' : 'ok',
          reasoning: 'ok',
          proposed_conclusion: 'confirmed_attack',
          submitted_at: '2026-11-12T09:00:00+00:00',
        },
      ]
    })

    renderDetail()

    // There is no direct closure control anymore.
    expect(
      screen.queryByRole('button', { name: /xử lý cảnh báo/i }),
    ).not.toBeInTheDocument()

    await userEvent.type(
      await screen.findByLabelText(/tóm tắt điều tra/i),
      'Đăng nhập bất thường',
    )
    await userEvent.type(
      screen.getByLabelText(/lập luận/i),
      'IP lạ, nhiều lần thất bại trước đó',
    )
    await userEvent.click(
      screen.getByRole('button', { name: /gửi manager xem xét/i }),
    )

    await waitFor(() => expect(body).not.toBeNull())
    expect(body).toMatchObject({
      summary: 'Đăng nhập bất thường',
      reasoning: 'IP lạ, nhiều lần thất bại trước đó',
      proposed_conclusion: 'confirmed_attack',
    })
  })

  it('never sends an assignee that is not a UUID', async () => {
    mockReads()
    let called = false
    mock.onPost(ENDPOINTS.alerts.assign(ALERT_ID)).reply(() => {
      called = true
      return [200, makeAlert()]
    })

    renderDetail()

    await userEvent.click(
      await screen.findByRole('button', { name: /giao cho analyst/i }),
    )

    const dialog = await screen.findByRole('dialog')
    await userEvent.type(
      within(dialog).getByLabelText(/uuid analyst/i),
      'not-a-uuid',
    )

    // The confirm button stays disabled while the field is invalid.
    const confirm = within(dialog).getByRole('button', { name: /^giao$/i })
    expect(confirm).toBeDisabled()

    await userEvent.click(confirm)
    expect(called).toBe(false)
  })

  it('sends a valid analyst UUID when assigning', async () => {
    mockReads()
    let body: unknown = null
    mock.onPost(ENDPOINTS.alerts.assign(ALERT_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [200, makeAlert({ assigned_to_id: VALID_ASSIGNEE })]
    })

    renderDetail()

    await userEvent.click(
      await screen.findByRole('button', { name: /giao cho analyst/i }),
    )

    const dialog = await screen.findByRole('dialog')
    await userEvent.type(
      within(dialog).getByLabelText(/uuid analyst/i),
      VALID_ASSIGNEE,
    )
    await userEvent.click(
      within(dialog).getByRole('button', { name: /^giao$/i }),
    )

    await waitFor(() => expect(body).not.toBeNull())
    expect(body).toMatchObject({
      assigned_to_id: VALID_ASSIGNEE,
      // The assignment the client saw (none) is the optimistic token.
      expected_assigned_to_id: null,
    })
  })

  it('explains a 409 assignment conflict instead of a blind overwrite', async () => {
    mockReads({ assigned_to_id: VALID_ASSIGNEE })
    mock.onPost(ENDPOINTS.alerts.assign(ALERT_ID)).reply(409, {
      detail:
        'The assignment changed since you read the alert ' +
        "(expected '8f3c0000-0000-4000-8000-00000000000a', now 'other'). Re-read and retry.",
    })

    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /giao cho analyst/i }),
    )
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(
      within(dialog).getByLabelText(/uuid analyst/i),
      '11111111-1111-4111-8111-111111111111',
    )
    await userEvent.click(
      within(dialog).getByRole('button', { name: /^giao$/i }),
    )

    // The conflict is named, and the analyst is told to re-read the alert.
    expect(
      await screen.findByText(/phân công đã thay đổi/i),
    ).toBeInTheDocument()
    expect(
      await screen.findByText(/một analyst khác vừa được gán/i),
    ).toBeInTheDocument()
  })

  it('reports a failed protective action as NOT applied', async () => {
    mockReads()
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      const body = JSON.parse(config.data as string)
      return [
        502,
        { detail: 'Detection Engine unreachable' },
        {
          'X-Sentinel-Operation-Id': body.operation_id,
          'X-Sentinel-Operation-State': 'failed',
        },
      ]
    })

    renderDetail()

    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )

    const dialog = await screen.findByRole('dialog')

    // The backend REQUIRES a reason (`AlertActionRequest.reason` is
    // `Field(..., min_length=1)`), so the dialog refuses to send the
    // action without one.
    const confirm = within(dialog).getByRole('button', { name: /chạy hành động/i })
    expect(confirm).toBeDisabled()

    await userEvent.type(
      within(dialog).getByLabelText(/lý do/i),
      'Hành động bảo vệ tự động',
    )
    expect(confirm).toBeEnabled()

    await userEvent.click(confirm)

    // A 502 means the action was NOT applied. The UI must say so
    // explicitly — it must never look like a success.
    expect(
      await screen.findByText(/HÀNH ĐỘNG KHÔNG ĐƯỢC ÁP DỤNG/i),
    ).toBeInTheDocument()
    expect(screen.queryByText(/thành công/i)).not.toBeInTheDocument()
  })

  it('renders a Last Active Admin refusal as a refusal, not a success', async () => {
    mockReads()
    let timelineReads = 0
    mock.onGet(ENDPOINTS.alerts.timeline(ALERT_ID)).reply(() => {
      timelineReads += 1
      return [200, []]
    })
    // The real refusal contract: 409, the established detail and the
    // stable machine-readable operation state + refusal reason headers.
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      const body = JSON.parse(config.data as string)
      return [
        409,
        { detail: 'Cannot remove or lock the last active SECURITY_ADMIN' },
        {
          'X-Sentinel-Operation-Id': body.operation_id,
          'X-Sentinel-Operation-State': 'refused',
          'X-Sentinel-Refusal-Reason': 'LAST_ACTIVE_ADMIN',
        },
      ]
    })

    renderDetail()

    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(
      within(dialog).getByLabelText(/lý do/i),
      'Khoá tài khoản quản trị cuối cùng',
    )
    const readsBefore = timelineReads
    await userEvent.click(
      within(dialog).getByRole('button', { name: /chạy hành động/i }),
    )

    // The refusal notice is visible and carries the backend's reason.
    expect(
      await screen.findByText(/HÀNH ĐỘNG BỊ TỪ CHỐI/i),
    ).toBeInTheDocument()
    expect(
      await screen.findByText(/last active SECURITY_ADMIN/i),
    ).toBeInTheDocument()
    // It is never rendered as a success.
    expect(screen.queryByText(/thành công/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/hành động bảo vệ.*đã được áp dụng/i)).not.toBeInTheDocument()
    // The dialog is closed so the notice is not hidden behind it.
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    // The alert queries (the timeline) were refreshed after the refusal.
    await waitFor(() => expect(timelineReads).toBeGreaterThan(readsBefore))
  })

  it('tells an in-progress operation apart from a refusal and keeps the id', async () => {
    mockReads()
    const sent: Array<Record<string, unknown>> = []
    let attempt = 0
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      const body = JSON.parse(config.data)
      sent.push(body)
      attempt += 1
      if (attempt === 1) {
        return [
          409,
          { detail: 'operation is already in progress' },
          {
            'X-Sentinel-Operation-Id': body.operation_id,
            'X-Sentinel-Operation-State': 'in_progress',
          },
        ]
      }
      return [200, {
        status: 'applied', action: 'LOCK_USER', details: {},
        enforcement: 'applied', operation_state: 'applied',
      }]
    })

    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    let dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Khoá tài khoản')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    // It is neither a refusal nor a success: the operation is still running.
    expect(await screen.findByText(/THAO TÁC ĐANG CHẠY/i)).toBeInTheDocument()
    expect(screen.queryByText(/HÀNH ĐỘNG BỊ TỪ CHỐI/i)).not.toBeInTheDocument()

    // The operation is still running, so the retry is the SAME operation.
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Khoá tài khoản')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    await waitFor(() => expect(sent.length).toBe(2))
    expect(sent[1].operation_id).toBe(sent[0].operation_id)
  })

  it('releases the operation id after a refusal', async () => {
    mockReads()
    const sent: Array<Record<string, unknown>> = []
    let attempt = 0
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      const body = JSON.parse(config.data)
      sent.push(body)
      attempt += 1
      if (attempt === 1) {
        return [
          409,
          { detail: 'Cannot remove or lock the last active SECURITY_ADMIN' },
          {
            'X-Sentinel-Operation-Id': body.operation_id,
            'X-Sentinel-Operation-State': 'refused',
          },
        ]
      }
      return [200, {
        status: 'applied', action: 'REQUIRE_MFA', details: {},
        enforcement: 'applied', operation_state: 'applied',
      }]
    })

    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    let dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Khoá tài khoản')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))
    expect(await screen.findByText(/HÀNH ĐỘNG BỊ TỪ CHỐI/i)).toBeInTheDocument()

    // A refusal is definitive, so the next attempt is a NEW operation.
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    dialog = await screen.findByRole('dialog')
    await userEvent.selectOptions(within(dialog).getByLabelText(/hành động/i), 'REQUIRE_MFA')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Yêu cầu MFA')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    await waitFor(() => expect(sent.length).toBe(2))
    expect(sent[1].operation_id).not.toBe(sent[0].operation_id)
  })

  it('keeps the operation id after an unknown outcome so the retry is the same operation', async () => {
    mockReads()
    const sent: Array<Record<string, unknown>> = []
    let attempt = 0
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      const body = JSON.parse(config.data)
      sent.push(body)
      attempt += 1
      if (attempt === 1) {
        const id = body.operation_id as string
        return [
          504,
          {
            detail:
              "The outcome of the LOCK_USER action is unknown: Core did not " +
              "answer in time. It may have been applied. Retry with the same " +
              `operation_id ('${id}').`,
          },
          { 'X-Sentinel-Operation-Id': id },
        ]
      }
      return [200, { status: 'applied', action: 'LOCK_USER', details: {}, enforcement: 'applied' }]
    })

    renderDetail()

    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    let dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Khoá tài khoản')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    // The unknown outcome is neither a success nor a failure.
    expect(await screen.findByText(/KHÔNG XÁC ĐỊNH ĐƯỢC KẾT QUẢ/i)).toBeInTheDocument()
    expect(screen.queryByText(/HÀNH ĐỘNG KHÔNG ĐƯỢC ÁP DỤNG/i)).not.toBeInTheDocument()

    // Retry: the same identity, not a second operation.
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Khoá tài khoản')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    await waitFor(() => expect(sent.length).toBe(2))
    expect(sent[0].operation_id).toBeTruthy()
    expect(sent[1].operation_id).toBe(sent[0].operation_id)
  })

  it('releases the operation id after a definitive failure', async () => {
    mockReads()
    const sent: Array<Record<string, unknown>> = []
    let attempt = 0
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      const body = JSON.parse(config.data as string)
      sent.push(body)
      attempt += 1
      return attempt === 1
        ? [
            502,
            { detail: 'Core did not apply the action' },
            {
              'X-Sentinel-Operation-Id': body.operation_id,
              'X-Sentinel-Operation-State': 'failed',
            },
          ]
        : [
            200,
            {
              status: 'applied',
              action: 'LOCK_USER',
              details: {},
              enforcement: 'applied',
              operation_id: body.operation_id,
              operation_state: 'applied',
            },
          ]
    })
    // A confirmed 502/failed is DEFINITIVE, so the next attempt is a NEW operation.
    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    let dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Khoá tài khoản')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))
    await waitFor(() => expect(sent.length).toBe(1))

    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Khoá tài khoản')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))
    await waitFor(() => expect(sent.length).toBe(2))

    // A definitive end releases the identity: the retry is a new operation.
    expect(sent[0].operation_id).toBeTruthy()
    expect(sent[1].operation_id).toBeTruthy()
    expect(sent[1].operation_id).not.toBe(sent[0].operation_id)
  })

  it('retains the operation id when the request is lost in transport', async () => {
    mockReads()
    const sent: Array<Record<string, unknown>> = []
    let attempt = 0
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      sent.push(JSON.parse(config.data))
      attempt += 1
      if (attempt === 1) return [0, 0, undefined] // network error: no answer
      return [200, {
        status: 'applied', action: 'LOCK_USER', details: {}, enforcement: 'applied',
      }]
    })

    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    let dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Khoá tài khoản')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))
    await waitFor(() => expect(sent.length).toBe(1))

    // No answer reached the client, so the operation may have been
    // committed: the retry must reuse the SAME identity.
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Khoá tài khoản')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))
    await waitFor(() => expect(sent.length).toBe(2))

    expect(sent[0].operation_id).toBeTruthy()
    expect(sent[1].operation_id).toBe(sent[0].operation_id)
  })

  it('surfaces a 409 conflict when the alert was already closed', async () => {    mockReads()
    mock.onPost(ENDPOINTS.alerts.acknowledge(ALERT_ID)).reply(409, {
      detail: 'Alert is not open',
    })

    renderDetail()

    await userEvent.click(
      await screen.findByRole('button', { name: /xác nhận cảnh báo/i }),
    )

    expect(
      await screen.findByText(/không thể xác nhận cảnh báo/i),
    ).toBeInTheDocument()
  })

  it('disables the mutations of an already resolved alert', async () => {
    mockReads({ status: 'resolved', resolution: 'true_attack' })

    renderDetail()

    const acknowledge = await screen.findByRole('button', {
      name: /xác nhận cảnh báo/i,
    })
    expect(acknowledge).toBeDisabled()
    expect(
      screen.getByText(/đã được xử lý và bị đóng băng/i),
    ).toBeInTheDocument()
  })

  it('captures expected_assigned_to_id when opening the assign dialog despite background refetch', async () => {
    let detailReads = 0
    mock.onGet(ENDPOINTS.alerts.detail(ALERT_ID)).reply(() => {
      detailReads += 1
      // First load is unassigned; a refetch before submit returns VALID_ASSIGNEE.
      return [200, makeAlert({ assigned_to_id: detailReads === 1 ? null : VALID_ASSIGNEE })]
    })
    mock.onGet(ENDPOINTS.alerts.evidence(ALERT_ID)).reply(200, {
      alert: makeAlert({ assigned_to_id: null }),
      login_attempt: null,
      risk_assessment: null,
      detection_logs: [],
      timeline: [],
    })
    mock.onGet(ENDPOINTS.alerts.timeline(ALERT_ID)).reply(200, [])
    let sentBody: Record<string, unknown> | null = null
    mock.onPost(ENDPOINTS.alerts.assign(ALERT_ID)).reply((config) => {
      sentBody = JSON.parse(config.data as string)
      return [409, { detail: 'The assignment changed since you read the alert' }]
    })

    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /giao cho analyst/i }),
    )
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(
      within(dialog).getByLabelText(/uuid analyst/i),
      '11111111-1111-4111-8111-111111111111',
    )
    await userEvent.click(within(dialog).getByRole('button', { name: /^giao$/i }))

    await waitFor(() => expect(sentBody).not.toBeNull())
    expect(sentBody?.['expected_assigned_to_id']).toBeNull()
    // On 409 the dialog closes so the user must re-open after reload.
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(await screen.findByText(/phân công đã thay đổi/i)).toBeInTheDocument()
  })

  it('distinguishes applied vs already_applied and refreshes timeline on 200', async () => {
    let timelineReads = 0
    mock.onGet(ENDPOINTS.alerts.detail(ALERT_ID)).reply(200, makeAlert())
    mock.onGet(ENDPOINTS.alerts.evidence(ALERT_ID)).reply(200, {
      alert: makeAlert(),
      login_attempt: null,
      risk_assessment: null,
      detection_logs: [],
      timeline: [],
    })
    mock.onGet(ENDPOINTS.alerts.timeline(ALERT_ID)).reply(() => {
      timelineReads += 1
      return [200, []]
    })
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).replyOnce((config) => {
      const body = JSON.parse(config.data as string)
      return [
        200,
        {
          status: 'already_applied',
          action: 'REQUIRE_MFA',
          details: { deduplicated: true, operation_id: body.operation_id },
          enforcement: 'applied',
          operation_id: body.operation_id,
          operation_state: 'already_applied',
        },
        {
          'X-Sentinel-Operation-Id': body.operation_id,
          'X-Sentinel-Operation-State': 'already_applied',
        },
      ]
    })

    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Retry check')
    const readsBefore = timelineReads
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    expect(
      await screen.findByText(/HÀNH ĐỘNG ĐÃ ĐƯỢC THỰC HIỆN TRƯỚC ĐÓ/i),
    ).toBeInTheDocument()
    await waitFor(() => expect(timelineReads).toBeGreaterThan(readsBefore))
  })

  it('treats 409 without X-Sentinel-Operation-State as unknown and keeps operation_id', async () => {
    mockReads()
    const sent: Array<Record<string, unknown>> = []
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      const body = JSON.parse(config.data as string)
      sent.push(body)
      if (sent.length === 1) {
        return [409, { detail: 'conflict without state header' }]
      }
      return [
        200,
        {
          status: 'applied',
          action: 'REQUIRE_MFA',
          details: {},
          enforcement: 'applied',
          operation_id: body.operation_id,
          operation_state: 'applied',
        },
      ]
    })

    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    let dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Check')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    expect(await screen.findByText(/KHÔNG XÁC ĐỊNH ĐƯỢC KẾT QUẢ/i)).toBeInTheDocument()
    expect(screen.queryByText(/HÀNH ĐỘNG BỊ TỪ CHỐI/i)).not.toBeInTheDocument()

    await userEvent.click(await screen.findByRole('button', { name: /hành động bảo vệ/i }))
    dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Check')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    await waitFor(() => expect(sent.length).toBe(2))
    expect(sent[1].operation_id).toBe(sent[0].operation_id)
  })

  it('treats 502 without X-Sentinel-Operation-State as unknown and keeps operation_id', async () => {
    mockReads()
    const sent: Array<Record<string, unknown>> = []
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      const body = JSON.parse(config.data as string)
      sent.push(body)
      if (sent.length === 1) {
        return [502, { detail: 'gateway error without state' }]
      }
      return [
        200,
        {
          status: 'applied',
          action: 'REQUIRE_MFA',
          details: {},
          enforcement: 'applied',
          operation_id: body.operation_id,
          operation_state: 'applied',
        },
      ]
    })

    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    let dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Check')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    expect(await screen.findByText(/KHÔNG XÁC ĐỊNH ĐƯỢC KẾT QUẢ/i)).toBeInTheDocument()
    expect(screen.queryByText(/HÀNH ĐỘNG KHÔNG ĐƯỢC ÁP DỤNG/i)).not.toBeInTheDocument()

    await userEvent.click(await screen.findByRole('button', { name: /hành động bảo vệ/i }))
    dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Check')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    await waitFor(() => expect(sent.length).toBe(2))
    expect(sent[1].operation_id).toBe(sent[0].operation_id)
  })

  it('shows operation_conflict and keeps the operation_id visible in the notice', async () => {
    mockReads()
    let usedOpId = ''
    mock.onPost(ENDPOINTS.alerts.actions(ALERT_ID)).reply((config) => {
      const body = JSON.parse(config.data as string)
      usedOpId = body.operation_id as string
      return [
        409,
        { detail: `operation_id '${usedOpId}' was already used for 'LOCK_USER'` },
        {
          'X-Sentinel-Operation-Id': usedOpId,
          'X-Sentinel-Operation-State': 'operation_conflict',
        },
      ]
    })

    renderDetail()
    await userEvent.click(
      await screen.findByRole('button', { name: /hành động bảo vệ/i }),
    )
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/lý do/i), 'Conflict check')
    await userEvent.click(within(dialog).getByRole('button', { name: /chạy hành động/i }))

    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent(/MÃ THAO TÁC ĐÃ DÙNG CHO HÀNH ĐỘNG KHÁC/i)
    expect(notice).toHaveTextContent(usedOpId)
  })
})
