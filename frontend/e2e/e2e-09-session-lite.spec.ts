/** Real browser acceptance: run ONLY against a verified disposable demo stack. */
import { expect, test, type ApiClient } from './support/fixtures'
import { loginAndWait, logoutVia } from './support/login'
import { navigateTo } from './support/navigation'
import { expireSession } from './support/fixtureBridge'
import { readSessionState } from './support/sessionState'
import type { Page } from '@playwright/test'

const KEY = 'sentinel-auth.session-lite.v1'
const cases = [
  { key: 'user', path: '/sessions' },
  { key: 'admin', path: '/admin/users' },
  { key: 'analyst', path: '/alerts' },
  { key: 'manager', path: '/manager/dashboard' },
] as const

/**
 * Read the BACKEND's own view of the current session.
 *
 * ---------------------------------------------------------------------------
 * WHY THE READ GOES THROUGH THE API AND NOT THROUGH THE BROWSER
 * ---------------------------------------------------------------------------
 *
 * The obvious way to capture it is to wait for the browser's own
 * `GET /auth/sessions` response and read its body.  That read is a RACE:
 *
 *   - the response body is only complete while the page stays on the
 *     document that issued it, and
 *   - `page.goto()` navigates away from that document, and
 *   - the DevTools protocol then refuses to hand out the body of a
 *     response whose document is gone ("Response body is not available
 *     for a response that was navigated away from").
 *
 * The race only bites the role whose landing page IS the session list
 * (`/sessions`), because only that page issues the request the test
 * waits for; the other roles wait for a request that never arrives.
 *
 * The API is a second, independent view of the SAME live system, and it
 * has no such race: the request is made from outside the page, the
 * response is read in place, and nothing navigates in between.  The
 * identity and the expiry are still the backend's own — which is exactly
 * what the assertion is about.
 */
async function serverSession(api: ApiClient, page: Page) {
  const live = await readSessionState(page)
  const response = await api.request('/auth/sessions', { token: live.accessToken })
  if (response.status !== 200) {
    throw new Error(`the session list answered ${response.status}`)
  }
  const body = response.body as { sessions: { id: string; expires_at: string; is_current: boolean }[] }
  const current = body.sessions.find(s => s.is_current)
  if (!current) throw new Error('No current server session')
  return { id: current.id, expires: current.expires_at }
}

for (const entry of cases) {
  test(`SESSION-LITE ${entry.key}: reload restores same identity, session and expiry`, async ({ page, manifest, api }) => {
    await loginAndWait(page, manifest, entry.key)
    // Capture the backend-owned ID and expiry of the session the browser holds.
    const before = await serverSession(api, page)
    if (entry.key === 'analyst') {
      await page.goto(`/alerts/${manifest.detection.alerts.critical_open.id}`)
      await expect(page.getByRole('heading', { name: 'Bằng chứng' })).toBeVisible({ timeout: 20_000 })
    } else if (entry.path !== '/sessions') {
      await navigateTo(page, entry.path)
    }
    const path = new URL(page.url()).pathname
    let loginRequests = 0
    let refreshRequests = 0
    page.on('request', r => {
      if (/\/auth\/(login|mfa\/verify)$/.test(r.url())) loginRequests += 1
      if (/\/auth\/refresh$/.test(r.url())) refreshRequests += 1
    })
    await page.reload()
    await expect(page.getByText(manifest.core.users[entry.key].username).first()).toBeVisible({ timeout: 20_000 })
    expect(new URL(page.url()).pathname).toBe(path)
    expect(loginRequests).toBe(0)
    expect(refreshRequests).toBe(1)
    await expect(page.locator('#mfa-code')).toHaveCount(0)
    const after = await serverSession(api, page)
    expect(after).toEqual(before)
    // Do not return or print raw credentials from browser storage.
    expect(await page.evaluate(key => {
      const raw = sessionStorage.getItem(key)
      if (!raw) return false
      const saved = JSON.parse(raw)
      return typeof saved.refreshToken === 'string' && !('accessToken' in saved) && localStorage.length === 0
    }, KEY)).toBe(true)
    await logoutVia(page)
    await page.reload()
    await expect(page).toHaveURL(/\/login$/)
    expect(await page.evaluate(key => sessionStorage.getItem(key) === null, KEY)).toBe(true)
  })
}

test('SESSION-LITE rejects a server-expired session after reload', async ({ page, manifest, api }) => {
  await loginAndWait(page, manifest, 'user')
  const before = await serverSession(api, page)
  await expireSession(before.id)
  await page.reload()
  await expect(page).toHaveURL(/\/login$/, { timeout: 25_000 })
  expect(await page.evaluate(key => sessionStorage.getItem(key) === null, KEY)).toBe(true)
})

test('SESSION-LITE rejects a server-revoked session after reload', async ({ page, manifest, api }) => {
  await loginAndWait(page, manifest, 'user')
  const before = await serverSession(api, page)
  const live = await readSessionState(page)
  const response = await api.request(`/auth/sessions/${before.id}`, { method: 'DELETE', token: live.accessToken })
  expect(response.status).toBe(204)
  await page.reload()
  await expect(page).toHaveURL(/\/login$/, { timeout: 25_000 })
  expect(await page.evaluate(key => sessionStorage.getItem(key) === null, KEY)).toBe(true)
})
