/** Real browser acceptance: run ONLY against a verified disposable demo stack. */
import { expect, test } from './support/fixtures'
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

async function serverSession(page: Page) {
  const response = await page.waitForResponse(r =>
    r.url().includes('/api/v1/auth/sessions') && r.request().method() === 'GET' && r.status() === 200,
  )
  const body = await response.json() as { sessions: { id: string; expires_at: string; is_current: boolean }[] }
  const current = body.sessions.find(s => s.is_current)
  if (!current) throw new Error('No current server session')
  return { id: current.id, expires: current.expires_at }
}

for (const entry of cases) {
  test(`SESSION-LITE ${entry.key}: reload restores same identity, session and expiry`, async ({ page, manifest }) => {
    await loginAndWait(page, manifest, entry.key)
    // Use an explicit reload of /sessions to capture backend-owned ID and expiry.
    const beforePromise = serverSession(page)
    await page.goto('/sessions')
    const before = await beforePromise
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
    const afterPromise = serverSession(page)
    await page.goto('/sessions')
    const after = await afterPromise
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

test('SESSION-LITE rejects a server-expired session after reload', async ({ page, manifest }) => {
  await loginAndWait(page, manifest, 'user')
  const beforePromise = serverSession(page)
  await page.goto('/sessions')
  const before = await beforePromise
  await expireSession(before.id)
  await page.reload()
  await expect(page).toHaveURL(/\/login$/, { timeout: 25_000 })
  expect(await page.evaluate(key => sessionStorage.getItem(key) === null, KEY)).toBe(true)
})

test('SESSION-LITE rejects a server-revoked session after reload', async ({ page, manifest, api }) => {
  await loginAndWait(page, manifest, 'user')
  const beforePromise = serverSession(page)
  await page.goto('/sessions')
  const before = await beforePromise
  const live = await readSessionState(page)
  const response = await api.request(`/auth/sessions/${before.id}`, { method: 'DELETE', token: live.accessToken })
  expect(response.status).toBe(204)
  await page.reload()
  await expect(page).toHaveURL(/\/login$/, { timeout: 25_000 })
  expect(await page.evaluate(key => sessionStorage.getItem(key) === null, KEY)).toBe(true)
})
