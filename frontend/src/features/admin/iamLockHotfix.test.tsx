/**
 * IAM LOCK HOTFIX — T16 and T17.
 *
 * T16  the directory shows the LOCKED status and offers the UNLOCK action
 *      after a successful lock — and the list is refetched, so the row
 *      reflects the server's answer rather than a local guess;
 * T17  a failed lock surfaces the API's REAL message and does NOT pretend
 *      the account was locked.
 *
 * The two tests are the frontend half of the hotfix: the backend fix
 * removed the spurious 409, but a UI that swallowed the error or that
 * marked the row as locked optimistically would still be wrong.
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

import { UserManagementPage } from '@/features/admin/pages/UserManagementPage'

const USER_ID = 'u000000-0000-0000-0000-000000000001'

let mock: MockAdapter

beforeEach(() => {
  __resetStore()
  __resetClientState()
  mock = new MockAdapter(apiClient)
})

function makeUser(overrides: Record<string, unknown> = {}) {
  return {
    id: USER_ID,
    username: 'demo_user',
    email: 'demo_user@example.test',
    full_name: 'Demo User',
    status: 'active',
    admin_mfa_required: false,
    roles: ['USER'],
    last_login_at: '2026-12-01T07:59:00.000000+00:00',
    failed_login_count: 0,
    locked_at: null,
    created_at: '2026-01-02T03:04:00.000000+00:00',
    ...overrides,
  }
}

function mockUsers(users: unknown[], total = users.length) {
  mock.onGet(ENDPOINTS.admin.users).reply(() => [
    200,
    { users, total, page: 1, limit: 20 },
  ])
}

function renderUsers() {
  return renderWithProviders(
    <Routes>
      <Route path="/admin/users" element={<UserManagementPage />} />
    </Routes>,
    { initialEntries: ['/admin/users'] },
  )
}

/** The row of the user directory that belongs to `username`. */
function rowOf(username: string): HTMLElement {
  const cell = screen.getByText(username)
  const row = cell.closest('tr')
  if (!row) throw new Error('the user row is not on screen')
  return row as HTMLElement
}

describe('T16 — the locked status after a successful lock', () => {
  it('shows the locked status and offers the unlock action', async () => {
    // The list answers ACTIVE first, then LOCKED after the mutation.
    let locked = false
    mock.onGet(ENDPOINTS.admin.users).reply(() => [
      200,
      {
        users: [
          makeUser(
            locked
              ? { status: 'locked', locked_at: '2026-12-03T10:00:00.000000+00:00' }
              : {},
          ),
        ],
        total: 1,
        page: 1,
        limit: 20,
      },
    ])
    mock.onPost(ENDPOINTS.admin.userLock(USER_ID)).reply(() => {
      locked = true
      return [
        200,
        makeUser({
          status: 'locked',
          locked_at: '2026-12-03T10:00:00.000000+00:00',
        }),
      ]
    })

    renderUsers()

    // Before the lock the row is active and offers the lock action.
    await screen.findByText('demo_user')
    expect(within(rowOf('demo_user')).getByText('Hoạt động')).toBeInTheDocument()
    expect(
      within(rowOf('demo_user')).getByRole('button', { name: /^khoá$/i }),
    ).toBeInTheDocument()

    await userEvent.click(
      within(rowOf('demo_user')).getByRole('button', { name: /^khoá$/i }),
    )

    const dialog = await screen.findByRole('dialog')
    await userEvent.click(
      within(dialog).getByRole('button', { name: /^khoá$/i }),
    )

    // T16 — the row now shows the LOCKED status and offers the UNLOCK
    // action instead of the lock action.
    await waitFor(() => {
      expect(within(rowOf('demo_user')).getByText('Bị khoá')).toBeInTheDocument()
    })
    expect(
      within(rowOf('demo_user')).getByRole('button', { name: /mở khoá/i }),
    ).toBeInTheDocument()
    expect(
      within(rowOf('demo_user')).queryByRole('button', { name: /^khoá$/i }),
    ).not.toBeInTheDocument()
  })

  it('sends the correct user UUID to the POST lock endpoint', async () => {
    mockUsers([makeUser()])
    let requestedUrl = ''
    mock.onPost(ENDPOINTS.admin.userLock(USER_ID)).reply((config) => {
      requestedUrl = config.url ?? ''
      return [200, makeUser({ status: 'locked' })]
    })

    renderUsers()

    await userEvent.click(await screen.findByRole('button', { name: /^khoá$/i }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(
      within(dialog).getByRole('button', { name: /^khoá$/i }),
    )

    await waitFor(() => expect(requestedUrl).not.toBe(''))
    expect(requestedUrl).toBe(`/admin/users/${USER_ID}/lock`)
  })

  it('refetches the user list after a successful lock', async () => {
    mockUsers([makeUser()])
    mock.onPost(ENDPOINTS.admin.userLock(USER_ID)).reply(200, makeUser({ status: 'locked' }))

    let listCalls = 0
    mock.onGet(ENDPOINTS.admin.users).reply(() => {
      listCalls += 1
      return [200, { users: [makeUser()], total: 1, page: 1, limit: 20 }]
    })

    renderUsers()

    await screen.findByText('demo_user')
    const before = listCalls

    await userEvent.click(await screen.findByRole('button', { name: /^khoá$/i }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(
      within(dialog).getByRole('button', { name: /^khoá$/i }),
    )

    // The directory is invalidated and refetched, so the row reflects the
    // server's state instead of a local guess.
    await waitFor(() => expect(listCalls).toBeGreaterThan(before))
  })
})

describe('T17 — a failed lock surfaces the real API error', () => {
  it('shows the backend message and does not mark the account as locked', async () => {
    mockUsers([makeUser()])
    mock.onPost(ENDPOINTS.admin.userLock(USER_ID)).reply(409, {
      detail: 'Cannot remove or lock the last active SECURITY_ADMIN',
    })

    renderUsers()

    await userEvent.click(await screen.findByRole('button', { name: /^khoá$/i }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(
      within(dialog).getByRole('button', { name: /^khoá$/i }),
    )

    // T17 — the REAL message from the API is on screen.
    expect(
      await screen.findByText(/Cannot remove or lock the last active SECURITY_ADMIN/i),
    ).toBeInTheDocument()

    // And the UI does NOT pretend the lock succeeded: the row still shows
    // the active status and still offers the lock action.
    await waitFor(() => {
      expect(within(rowOf('demo_user')).getByText('Hoạt động')).toBeInTheDocument()
    })
    expect(within(rowOf('demo_user')).queryByText('Bị khoá')).not.toBeInTheDocument()
    expect(
      within(rowOf('demo_user')).getByRole('button', { name: /^khoá$/i }),
    ).toBeInTheDocument()
  })

  it('does not show the generic concurrency message for a business rejection', async () => {
    mockUsers([makeUser()])
    mock.onPost(ENDPOINTS.admin.userLock(USER_ID)).reply(409, {
      detail: 'Cannot remove or lock the last active SECURITY_ADMIN',
    })

    renderUsers()

    await userEvent.click(await screen.findByRole('button', { name: /^khoá$/i }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(
      within(dialog).getByRole('button', { name: /^khoá$/i }),
    )

    await screen.findByText(/Cannot remove or lock the last active SECURITY_ADMIN/i)
    expect(
      screen.queryByText(/Dữ liệu đã thay đổi so với phiên bản bạn đang xem/i),
    ).not.toBeInTheDocument()
  })

  it('surfaces a 403 from a non-admin caller', async () => {
    mockUsers([makeUser()])
    mock.onPost(ENDPOINTS.admin.userLock(USER_ID)).reply(403, {
      detail: 'Insufficient permissions',
    })

    renderUsers()

    await userEvent.click(await screen.findByRole('button', { name: /^khoá$/i }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(
      within(dialog).getByRole('button', { name: /^khoá$/i }),
    )

    expect(await screen.findByText(/Insufficient permissions/i)).toBeInTheDocument()
  })
})
