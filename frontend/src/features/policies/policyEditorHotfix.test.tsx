/**
 * BUG-03 — Policy Editor hotfix regression suite.
 *
 * The five problems the technical lead named, each pinned by a test that
 * FAILS on the unfixed editor and PASSES on the fixed one:
 *
 *   B03-1  A successful save shows NO feedback at all.  The operator
 *          clicks "Lưu thay đổi", the request succeeds, and the screen
 *          looks exactly as it did before — no confirmation, no
 *          indication that anything happened.
 *
 *   B03-2  A failed save shows its error in a panel that is rendered
 *          AFTER the sticky save bar, far below the fold on a laptop
 *          screen.  The operator clicks the button and sees nothing
 *          change next to it.
 *
 *   B03-3  The backend answers a policy write with a STRUCTURED detail
 *          — {"message": ..., "problems": [...]}.  The frontend's error
 *          mapper only understands a plain string detail, so the
 *          operator sees the generic "Dữ liệu đã thay đổi so với phiên
 *          bản bạn đang xem." and the actionable "problems" list is
 *          thrown away.
 *
 *   B03-4  The draft is not synchronised with the server.  After a
 *          successful save the query cache is invalidated, the detail
 *          is re-read — but the editor keeps its OWN copy of the draft,
 *          initialised from the FIRST render's policy.  The saved value
 *          and the value on screen can differ, and `expected_updated_at`
 *          keeps pointing at the pre-save `updated_at`, so the SECOND
 *          save is refused with a spurious 409.
 *
 *   B03-5  A frozen policy is read-only in the EDITOR but the screen
 *          still offers "Kích hoạt chính sách" for a policy that was
 *          activated in the PAST — a policy whose rules are frozen
 *          because its history references them.  Worse, a frozen policy
 *          opened with `?edit=1` becomes EDITABLE again, which
 *          contradicts the banner that says it is frozen.
 *
 * The suite also pins the invariants that must survive the fix: the
 * optimistic-concurrency token is the raw string, the server-owned
 * fields are never sent, and Save and Activate stay two separate
 * operations.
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

import { PolicyDetailPage } from '@/features/policies/pages/PolicyDetailPage'

const POLICY_ID = 'p000000-0000-0000-0000-000000000001'
const UPDATED_AT = '2026-11-20T09:15:00.123456+00:00'
const SAVED_AT = '2026-11-21T10:20:30.654321+00:00'

let mock: MockAdapter

beforeEach(() => {
  __resetStore()
  __resetClientState()
  mock = new MockAdapter(apiClient)
})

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
    created_by: 'a000000-0000-0000-0000-000000000009',
    created_at: '2026-11-01T03:04:00.000000+00:00',
    updated_at: UPDATED_AT,
    activated_at: null,
    deactivated_at: null,
    ...overrides,
  }
}

function renderDetail(initialEntry = `/policies/${POLICY_ID}`) {
  return renderWithProviders(
    <Routes>
      <Route path="/policies/:policyId" element={<PolicyDetailPage />} />
    </Routes>,
    { initialEntries: [initialEntry] },
  )
}

// ---------------------------------------------------------------------------
// B03-1 — the successful save must be acknowledged
// ---------------------------------------------------------------------------

describe('B03-1 the successful save is acknowledged', () => {
  it('shows a confirmation after the save succeeded', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())
    mock.onPut(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ updated_at: SAVED_AT }),
    )

    const user = userEvent.setup()
    renderDetail()

    await screen.findByLabelText('Tên quy tắc')
    await user.click(screen.getByRole('button', { name: /lưu thay đổi/i }))

    // The operator must be told that the write happened.
    expect(
      await screen.findByText(/đã lưu/i, undefined, { timeout: 5000 }),
    ).toBeInTheDocument()
  })
})

// ---------------------------------------------------------------------------
// B03-2 — the failed save must be reported NEXT TO the button
// ---------------------------------------------------------------------------

describe('B03-2 the failed save is reported next to the button', () => {
  it('renders the failure inside the save bar, not far below it', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())
    mock.onPut(ENDPOINTS.policies.detail(POLICY_ID)).reply(409, {
      detail: {
        message: 'Policy was modified by someone else',
        problems: ['expected_updated_at does not match the current policy'],
      },
    })

    const user = userEvent.setup()
    renderDetail()

    await screen.findByLabelText('Tên quy tắc')
    await user.click(screen.getByRole('button', { name: /lưu thay đổi/i }))

    // The message must be visible.
    const failure = await screen.findByText(/policy was modified by someone else/i)

    // AND it must live in the same container as the save button, so the
    // operator sees it without scrolling.
    const saveButton = screen.getByRole('button', { name: /lưu thay đổi/i })
    const bar = saveButton.closest('div.sticky')
    expect(bar).not.toBeNull()
    expect(bar).toContainElement(failure)
  })
})

// ---------------------------------------------------------------------------
// B03-3 — the structured backend detail must be surfaced
// ---------------------------------------------------------------------------

describe('B03-3 the structured backend detail is surfaced', () => {
  it('shows the backend message AND its problems list', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())
    mock.onPut(ENDPOINTS.policies.detail(POLICY_ID)).reply(409, {
      detail: {
        message: 'Policy was modified by someone else',
        problems: ['expected_updated_at does not match the current policy'],
      },
    })

    const user = userEvent.setup()
    renderDetail()

    await screen.findByLabelText('Tên quy tắc')
    await user.click(screen.getByRole('button', { name: /lưu thay đổi/i }))

    expect(
      await screen.findByText(/policy was modified by someone else/i),
    ).toBeInTheDocument()
    expect(
      await screen.findByText(/expected_updated_at does not match/i),
    ).toBeInTheDocument()
  })

  it('shows the problems of a 400 policy validation failure', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())
    mock.onPut(ENDPOINTS.policies.detail(POLICY_ID)).reply(400, {
      detail: {
        message: 'Policy is invalid',
        problems: ['rule 0: unknown feature field "nope"'],
      },
    })

    const user = userEvent.setup()
    renderDetail()

    await screen.findByLabelText('Tên quy tắc')
    await user.click(screen.getByRole('button', { name: /lưu thay đổi/i }))

    expect(await screen.findByText(/policy is invalid/i)).toBeInTheDocument()
    expect(
      await screen.findByText(/unknown feature field/i),
    ).toBeInTheDocument()
  })
})

// ---------------------------------------------------------------------------
// B03-4 — the draft must follow the server
// ---------------------------------------------------------------------------

describe('B03-4 the draft follows the server', () => {
  it('sends the NEW updated_at on the second save', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())

    const bodies: Array<Record<string, unknown>> = []
    mock.onPut(ENDPOINTS.policies.detail(POLICY_ID)).reply((config) => {
      bodies.push(JSON.parse(config.data as string))
      // The server answers with the NEW updated_at.
      return [200, makeDetail({ updated_at: SAVED_AT })]
    })

    const user = userEvent.setup()
    renderDetail()

    await screen.findByLabelText('Tên quy tắc')

    await user.click(screen.getByRole('button', { name: /lưu thay đổi/i }))
    await waitFor(() => {
      expect(bodies).toHaveLength(1)
    })

    // The first save carried the token the client read.
    expect(bodies[0].expected_updated_at).toBe(UPDATED_AT)

    // The second save must carry the token the server just returned —
    // otherwise it is refused with a spurious 409.
    await user.click(screen.getByRole('button', { name: /lưu thay đổi/i }))
    await waitFor(() => {
      expect(bodies).toHaveLength(2)
    })

    expect(bodies[1].expected_updated_at).toBe(SAVED_AT)
  })

  it('shows the value the server stored after the save', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())
    mock.onPut(ENDPOINTS.policies.detail(POLICY_ID)).reply((config) => {
      const body = JSON.parse(config.data as string)
      return [
        200,
        makeDetail({
          // The server normalises the name.
          name: body.name ?? 'Phát hiện đăng nhập bất thường',
          updated_at: SAVED_AT,
        }),
      ]
    })

    const user = userEvent.setup()
    renderDetail()

    const nameField = await screen.findByLabelText('Tên quy tắc')
    await user.clear(nameField)
    await user.type(nameField, 'Tên đã chuẩn hoá')

    await user.click(screen.getByRole('button', { name: /lưu thay đổi/i }))

    // The draft must converge on what the server holds.
    await waitFor(
      () => {
        expect(screen.getByLabelText('Tên quy tắc')).toHaveValue(
          'Tên đã chuẩn hoá',
        )
      },
      { timeout: 5000 },
    )
  })
})

// ---------------------------------------------------------------------------
// B03-5 — a frozen policy stays read-only
// ---------------------------------------------------------------------------

describe('B03-5 a frozen policy stays read-only', () => {
  it('refuses to edit a frozen policy even with ?edit=1', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ activated_at: '2026-11-05T00:00:00.000000+00:00' }),
    )

    renderDetail(`/policies/${POLICY_ID}?edit=1`)

    await screen.findByLabelText('Tên quy tắc')

    // The editor offers no way to write.
    expect(screen.queryByRole('button', { name: /lưu thay đổi/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /thêm quy tắc/i })).toBeNull()
    expect(screen.getByLabelText('Tên quy tắc')).toBeDisabled()
    expect(screen.getByText(/chế độ chỉ đọc/i)).toBeInTheDocument()
  })

  it('does not offer the activation of a policy that was activated in the past', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ activated_at: '2026-11-05T00:00:00.000000+00:00' }),
    )

    renderDetail()

    await screen.findByLabelText('Tên quy tắc')

    // The policy is not in service, so the current code offers the
    // activation.  A policy that has ALREADY been activated is frozen:
    // re-activating it would silently reactivate a policy whose rules
    // back historical assessments, and the screen must not offer it.
    expect(
      screen.queryByRole('button', { name: /kích hoạt chính sách/i }),
    ).toBeNull()
  })

  it('still offers the activation for a policy that was NEVER activated', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())

    renderDetail()

    await screen.findByLabelText('Tên quy tắc')

    expect(
      screen.getByRole('button', { name: /kích hoạt chính sách/i }),
    ).toBeInTheDocument()
  })
})

// ---------------------------------------------------------------------------
// The invariants that must survive the fix
// ---------------------------------------------------------------------------

describe('the invariants survive the fix', () => {
  it('keeps the optimistic-concurrency token a raw string and never sends the server-owned fields', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())

    let body: Record<string, unknown> = {}
    mock.onPut(ENDPOINTS.policies.detail(POLICY_ID)).reply((config) => {
      body = JSON.parse(config.data as string)
      return [200, makeDetail({ updated_at: SAVED_AT })]
    })

    const user = userEvent.setup()
    renderDetail()

    await screen.findByLabelText('Tên quy tắc')
    await user.click(screen.getByRole('button', { name: /lưu thay đổi/i }))

    await waitFor(() => {
      expect(body).not.toEqual({})
    })

    expect(typeof body.expected_updated_at).toBe('string')
    expect(body).not.toHaveProperty('is_active')
    expect(body).not.toHaveProperty('created_by')
    expect(body).not.toHaveProperty('updated_at')
    expect(body).not.toHaveProperty('version')
  })

  it('keeps Save and Activate as two separate operations', async () => {
    mock.onGet(ENDPOINTS.policies.detail(POLICY_ID)).reply(200, makeDetail())
    mock.onPut(ENDPOINTS.policies.detail(POLICY_ID)).reply(
      200,
      makeDetail({ updated_at: SAVED_AT }),
    )
    mock.onPost(ENDPOINTS.policies.activate(POLICY_ID)).reply(
      200,
      makeDetail({ is_active: true }),
    )

    const user = userEvent.setup()
    renderDetail()

    await screen.findByLabelText('Tên quy tắc')

    // The save does not activate anything.
    await user.click(screen.getByRole('button', { name: /lưu thay đổi/i }))
    await waitFor(() => {
      expect(mock.history.post).toHaveLength(0)
    })

    // The activation asks first, and only then does it call the endpoint.
    await user.click(screen.getByRole('button', { name: /kích hoạt chính sách/i }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: /kích hoạt/i }))

    await waitFor(() => {
      expect(mock.history.post).toHaveLength(1)
    })
  })
})
