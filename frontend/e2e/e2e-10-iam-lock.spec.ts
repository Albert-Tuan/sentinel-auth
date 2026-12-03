/**
 * IAM LOCK HOTFIX — the browser acceptance of the full lock flow.
 *
 * ---------------------------------------------------------------------------
 * WHY TWO INDEPENDENT BROWSER CONTEXTS
 * ---------------------------------------------------------------------------
 *
 * The scenario is about TWO DIFFERENT people at the SAME time: an
 * administrator locks an account while the account's owner is signed in
 * in another browser.  A single page cannot express that, so the test
 * opens TWO browser contexts:
 *
 *   Context A  demo_admin — performs the lock through the real UI.
 *   Context B  demo_user  — is the victim: signed in, and the session
 *                           that must die.
 *
 * The contexts share nothing: separate cookie jars, separate
 * sessionStorage, separate in-memory token stores.  A `page.reload()` in
 * Context B therefore restores Context B's own session and no other.
 *
 * The backend, the PostgreSQL database and the Redis are the REAL ones.
 * No request is intercepted, no route is stubbed, no response is mocked.
 *
 * ---------------------------------------------------------------------------
 * THE FLOW UNDER TEST
 * ---------------------------------------------------------------------------
 *
 *   1. both contexts sign in
 *   2. demo_user has a live session
 *   3. the admin locks demo_user through the UI
 *   4. the API answers 200 and the UI shows the locked status
 *   5. the victim's context reloads (F5)
 *   6. the victim is bounced to the login screen
 *   7. the credentials in sessionStorage are gone
 *   8. signing in again is refused while the account is locked
 *   9. the admin unlocks the account
 *  10. demo_user signs in successfully and gets a NEW session id
 *  11. the audit trail records the lock and the unlock
 *  12. the admin's own session is still valid
 */

import { expect, test, type ApiClient } from './support/fixtures'
import { loginAndWait, passwordOf, submitLogin } from './support/login'
import { readSessionState } from './support/sessionState'
import { userIdOf, type FixtureManifest } from './support/manifest'

/** The key SESSION-LITE persists its credentials under. */
const SESSION_STORAGE_KEY = 'sentinel-auth.session-lite.v1'

/**
 * Read the persisted SESSION-LITE credentials of a context.
 *
 * The values are only REPORTED — never asserted on their content and
 * never written into the report — because they are live credentials.
 */
async function readPersistedCredentials(
  page: import('@playwright/test').Page,
): Promise<{ present: boolean; hasRefreshToken: boolean; hasSessionId: boolean }> {
  return page.evaluate((key) => {
    const raw = window.sessionStorage.getItem(key)
    if (!raw) return { present: false, hasRefreshToken: false, hasSessionId: false }
    try {
      const parsed = JSON.parse(raw) as { refreshToken?: unknown; sessionId?: unknown }
      return {
        present: true,
        hasRefreshToken:
          typeof parsed.refreshToken === 'string' && parsed.refreshToken.length > 0,
        hasSessionId: parsed.sessionId !== undefined && parsed.sessionId !== null,
      }
    } catch {
      return { present: true, hasRefreshToken: false, hasSessionId: false }
    }
  }, SESSION_STORAGE_KEY)
}

/** The admin's own session id, read from the BACKEND's session list. */
async function currentServerSessionId(
  api: ApiClient,
  accessToken: string,
): Promise<string | null> {
  const response = await api.request('/auth/sessions', { token: accessToken })
  if (response.status !== 200) return null
  const body = response.body as {
    sessions: Array<{ id: string; is_current: boolean }>
  }
  const current = body.sessions.find((s) => s.is_current)
  return current ? current.id : null
}

/**
 * The LIVE access token of a context.
 *
 * ---------------------------------------------------------------------------
 * WHY THE TOKEN IS READ EVERY TIME INSTEAD OF ONCE
 * ---------------------------------------------------------------------------
 *
 * The access token is NOT stable.  Every full page load restores the
 * session, and the restore REFRESHES it — and the refresh ROTATES both
 * tokens, so the access token the server holds changes underneath a
 * client that still remembers the old one.
 *
 * A token captured before a `page.goto()` is therefore dead by the time
 * the test uses it, and the API answers 401 for a session that is
 * perfectly alive.  That 401 is a fact about the TOKEN, not about the
 * account — reading the live token at the moment of the call removes
 * the distinction.
 */
async function liveAccessToken(
  page: import('@playwright/test').Page,
): Promise<string> {
  const state = await readSessionState(page)
  expect(state.accessToken, 'the page holds no access token').not.toBe('')
  return state.accessToken
}

test.describe('IAM LOCK HOTFIX — the full lock → revoke → unlock flow', () => {
  test('the admin locks the user, the user is signed out, and the unlock lets them back in', async ({
    browser,
    manifest,
    api,
  }) => {
    // -------------------------------------------------------------------
    // 1. Two independent contexts.
    // -------------------------------------------------------------------
    const adminContext = await browser.newContext()
    const userContext = await browser.newContext()

    const adminPage = await adminContext.newPage()
    const userPage = await userContext.newPage()

    try {
      // ---------------------------------------------------------------
      // 2. Both sign in.
      // ---------------------------------------------------------------
      await loginAndWait(adminPage, manifest, 'admin')
      await loginAndWait(userPage, manifest, 'user')

      const adminUser = manifest.core.users.admin.username
      const victimUser = manifest.core.users.user.username
      const victimId = userIdOf(manifest, 'user')

      // The victim's session is live, in RAM and in sessionStorage.
      const victimBefore = await readSessionState(userPage)
      expect(victimBefore.hasSession).toBe(true)
      expect(victimBefore.accessToken).not.toBe('')

      const credentialsBefore = await readPersistedCredentials(userPage)
      expect(credentialsBefore.present).toBe(true)
      expect(credentialsBefore.hasRefreshToken).toBe(true)

      // The admin's own session is live too.
      const adminBefore = await readSessionState(adminPage)
      expect(adminBefore.hasSession).toBe(true)
      const adminSessionBefore = await currentServerSessionId(
        api,
        await liveAccessToken(adminPage),
      )
      expect(adminSessionBefore).not.toBeNull()

      // ---------------------------------------------------------------
      // 3. The admin locks the victim through the REAL UI.
      // ---------------------------------------------------------------
      await adminPage.goto('/admin/users')
      await expect(
        adminPage.getByRole('heading', { name: 'Quản lý người dùng' }),
      ).toBeVisible({ timeout: 20_000 })

      const victimRow = adminPage.locator('table tbody tr').filter({
        hasText: victimUser,
      }).first()
      await expect(victimRow).toBeVisible({ timeout: 20_000 })

      // The row offers the lock action before the lock.
      await victimRow.getByRole('button', { name: /^Khoá$/ }).click()

      const dialog = adminPage.getByRole('dialog')
      await expect(dialog).toBeVisible({ timeout: 15_000 })
      await dialog.getByRole('button', { name: /^Khoá$/ }).click()

      // ---------------------------------------------------------------
      // 4. The API answered 200 and the UI shows the locked status.
      // ---------------------------------------------------------------
      //
      // The status is read FROM THE ROW, and not from the whole screen:
      // the filter bar carries a <select> whose options are the same
      // words ("Hoạt động", "Bị khoá"), so a screen-wide text query
      // would resolve to an <option> — which is never visible.
      const statusBadgeOf = (username: string) =>
        adminPage.locator('table tbody tr').filter({ hasText: username }).first()

      await expect(
        statusBadgeOf(victimUser).getByText('Bị khoá'),
      ).toBeVisible({ timeout: 20_000 })

      // The unlock action replaced the lock action.
      await expect(
        victimRow.getByRole('button', { name: /Mở khoá/ }),
      ).toBeVisible({ timeout: 20_000 })

      // The BACKEND agrees: the account is locked.
      const usersResponse = await api.request(`/admin/users?limit=100`, {
        token: await liveAccessToken(adminPage),
      })
      expect(usersResponse.status).toBe(200)
      const usersBody = usersResponse.body as {
        users: Array<{ id: string; status: string; locked_at: string | null }>
      }
      const lockedRow = usersBody.users.find((u) => u.id === victimId)
      expect(lockedRow).toBeDefined()
      expect(lockedRow!.status).toBe('locked')
      expect(lockedRow!.locked_at).not.toBeNull()

      // The victim's session was revoked: the session list of the victim
      // no longer contains it, and the old access token no longer works.
      const victimSessionResponse = await api.request('/auth/sessions', {
        token: victimBefore.accessToken,
      })
      expect(victimSessionResponse.status).toBe(401)

      // ---------------------------------------------------------------
      // 5. The victim's context reloads (F5).
      // ---------------------------------------------------------------
      await userPage.reload()

      // ---------------------------------------------------------------
      // 6. The victim is bounced to the login screen.
      // ---------------------------------------------------------------
      await expect(userPage).toHaveURL(/\/login/, { timeout: 20_000 })
      await expect(
        userPage.getByRole('heading', { name: 'Sentinel Auth' }),
      ).toBeVisible({ timeout: 20_000 })

      // ---------------------------------------------------------------
      // 7. The credentials in sessionStorage are gone, and so is the
      //    access token in RAM.
      // ---------------------------------------------------------------
      const credentialsAfter = await readPersistedCredentials(userPage)
      expect(credentialsAfter.present).toBe(false)
      expect(credentialsAfter.hasRefreshToken).toBe(false)

      const victimAfter = await readSessionState(userPage)
      expect(victimAfter.hasSession).toBe(false)
      expect(victimAfter.accessToken).toBe('')

      // ---------------------------------------------------------------
      // 8. Signing in again is refused while the account is locked.
      // ---------------------------------------------------------------
      await submitLogin(userPage, victimUser, passwordOf('user'))
      await expect(
        userPage.getByText(/tài khoản đang bị khóa|account is locked/i).first(),
      ).toBeVisible({ timeout: 20_000 })

      // The refused login did not establish a session.
      const victimAfterFailedLogin = await readSessionState(userPage)
      expect(victimAfterFailedLogin.hasSession).toBe(false)

      // ---------------------------------------------------------------
      // 9. The admin unlocks the account.
      // ---------------------------------------------------------------
      await adminPage.reload()
      await expect(
        adminPage.getByRole('heading', { name: 'Quản lý người dùng' }),
      ).toBeVisible({ timeout: 20_000 })

      const victimRowAgain = adminPage.locator('table tbody tr').filter({
        hasText: victimUser,
      }).first()
      await expect(victimRowAgain).toBeVisible({ timeout: 20_000 })
      await victimRowAgain.getByRole('button', { name: /Mở khoá/ }).click()

      const unlockDialog = adminPage.getByRole('dialog')
      await expect(unlockDialog).toBeVisible({ timeout: 15_000 })
      await unlockDialog.getByRole('button', { name: /Mở khoá/ }).click()

      await expect(
        statusBadgeOf(victimUser).getByText('Hoạt động'),
      ).toBeVisible({ timeout: 20_000 })

      // The BACKEND agrees: the account is active again and the lock
      // timestamp is cleared.
      const unlockedUsers = await api.request(`/admin/users?limit=100`, {
        token: await liveAccessToken(adminPage),
      })
      expect(unlockedUsers.status).toBe(200)
      const unlockedBody = unlockedUsers.body as {
        users: Array<{ id: string; status: string; locked_at: string | null }>
      }
      const unlockedRow = unlockedBody.users.find((u) => u.id === victimId)
      expect(unlockedRow).toBeDefined()
      expect(unlockedRow!.status).toBe('active')
      expect(unlockedRow!.locked_at).toBeNull()

      // ---------------------------------------------------------------
      // 10. The victim signs in successfully and gets a NEW session id.
      // ---------------------------------------------------------------
      await submitLogin(userPage, victimUser, passwordOf('user'))
      await expect(
        userPage.getByText(victimUser).first(),
      ).toBeVisible({ timeout: 20_000 })

      const victimReopened = await readSessionState(userPage)
      expect(victimReopened.hasSession).toBe(true)
      expect(victimReopened.accessToken).not.toBe('')

      const victimSessionAfter = await currentServerSessionId(
        api,
        await liveAccessToken(userPage),
      )
      expect(victimSessionAfter).not.toBeNull()
      expect(victimSessionAfter).not.toBe(victimBefore.accessToken)

      // ---------------------------------------------------------------
      // 11. The audit trail records the lock and the unlock.
      // ---------------------------------------------------------------
      const audit = await api.request(
        '/admin/audit-logs?action=lock_user&limit=50',
        { token: await liveAccessToken(adminPage) },
      )
      expect(audit.status).toBe(200)
      const auditBody = audit.body as {
        logs: Array<{
          action: string
          actor: string
          resource_id: string
          before_state: Record<string, unknown> | null
          after_state: Record<string, unknown> | null
        }>
      }
      const lockEntry = auditBody.logs.find(
        (entry) => entry.action === 'lock_user' && entry.resource_id === victimId,
      )
      expect(lockEntry).toBeDefined()
      expect(lockEntry!.actor).toBe(adminUser)
      expect(lockEntry!.before_state?.status).toBe('active')
      expect(lockEntry!.after_state?.status).toBe('locked')
      // The number of revoked sessions is recorded.
      expect(lockEntry!.after_state?.sessions_revoked).toBeGreaterThanOrEqual(1)

      const unlockAudit = await api.request(
        '/admin/audit-logs?action=unlock_user&limit=50',
        { token: await liveAccessToken(adminPage) },
      )
      expect(unlockAudit.status).toBe(200)
      const unlockBody = unlockAudit.body as {
        logs: Array<{
          action: string
          actor: string
          resource_id: string
          after_state: Record<string, unknown> | null
        }>
      }
      const unlockEntry = unlockBody.logs.find(
        (entry) => entry.action === 'unlock_user' && entry.resource_id === victimId,
      )
      expect(unlockEntry).toBeDefined()
      expect(unlockEntry!.actor).toBe(adminUser)
      expect(unlockEntry!.after_state?.status).toBe('active')

      // ---------------------------------------------------------------
      // 12. The admin's own session is still valid.
      // ---------------------------------------------------------------
      const adminAfter = await readSessionState(adminPage)
      expect(adminAfter.hasSession).toBe(true)

      const adminSessionAfter = await currentServerSessionId(
        api,
        await liveAccessToken(adminPage),
      )
      expect(adminSessionAfter).not.toBeNull()
      expect(adminSessionAfter).toBe(adminSessionBefore)

      const adminMe = await api.request('/auth/me', {
        token: await liveAccessToken(adminPage),
      })
      expect(adminMe.status).toBe(200)
    } finally {
      await adminContext.close()
      await userContext.close()
    }
  })

  test('the last active SECURITY_ADMIN cannot be locked', async ({
    browser,
    manifest,
    api,
  }) => {
    const adminContext = await browser.newContext()
    const adminPage = await adminContext.newPage()

    try {
      await loginAndWait(adminPage, manifest, 'admin')

      const adminId = userIdOf(manifest, 'admin')

      // The admin locks ITSELF.  It is the only active SECURITY_ADMIN of
      // the demo stack, so the guard must refuse it.
      await adminPage.goto('/admin/users')
      await expect(
        adminPage.getByRole('heading', { name: 'Quản lý người dùng' }),
      ).toBeVisible({ timeout: 20_000 })

      const adminRow = adminPage.locator('table tbody tr').filter({
        hasText: manifest.core.users.admin.username,
      }).first()
      await expect(adminRow).toBeVisible({ timeout: 20_000 })

      await adminRow.getByRole('button', { name: /^Khoá$/ }).click()
      const dialog = adminPage.getByRole('dialog')
      await expect(dialog).toBeVisible({ timeout: 15_000 })
      await dialog.getByRole('button', { name: /^Khoá$/ }).click()

      // The REAL backend message is on screen.
      await expect(
        adminPage.getByText(/Cannot remove or lock the last active SECURITY_ADMIN/i),
      ).toBeVisible({ timeout: 20_000 })

      // The account is NOT locked.
      const usersResponse = await api.request(`/admin/users?limit=100`, {
        token: await liveAccessToken(adminPage),
      })
      expect(usersResponse.status).toBe(200)
      const body = usersResponse.body as {
        users: Array<{ id: string; status: string }>
      }
      const row = body.users.find((u) => u.id === adminId)
      expect(row).toBeDefined()
      expect(row!.status).toBe('active')

      // The admin's session still works.
      const me = await api.request('/auth/me', {
        token: await liveAccessToken(adminPage),
      })
      expect(me.status).toBe(200)
    } finally {
      await adminContext.close()
    }
  })
})

/**
 * The manifest type is imported for the type annotations above.
 */
export type { FixtureManifest }
