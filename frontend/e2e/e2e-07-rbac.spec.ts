/**
 * E2E-07 — Role Based Access Control.
 *
 * The route guards of the frontend AND the authorization of the
 * backend, for every role of the demo stack.
 *
 * ---------------------------------------------------------------------------
 * WHY BOTH LAYERS ARE TESTED
 * ---------------------------------------------------------------------------
 *
 * The frontend guard and the backend authorization are TWO INDEPENDENT
 * lines of defence, and a test that only exercises one of them proves
 * nothing about the other:
 *
 *   - the frontend guard decides whether the SCREEN is shown;
 *   - the backend decides whether the DATA is served.
 *
 * A guard that let a user open the URL of a section they may not enter
 * would show an empty screen and a 403 in the console — the user sees
 * nothing and cannot tell what happened.  A backend that served the
 * data anyway would leak it.  The scenario therefore checks both:
 * what the user SEES, and what the API ANSWERS.
 *
 * ---------------------------------------------------------------------------
 * WHY THE 401 CASE IS CHECKED AGAINST THE REAL API
 * ---------------------------------------------------------------------------
 *
 * A 401 is the answer to a request without a valid session.  The
 * frontend cannot produce that request through the UI — it would never
 * make it — so the check goes to the API directly, with and without a
 * token.  A test that only checked "the browser was sent to the login
 * screen" would never touch the backend's own answer.
 */

import { expect, test } from './support/fixtures'
import { loginAndWait, logoutVia, passwordOf } from './support/login'
import { navigateClientSide, navigateTo } from './support/navigation'
import { apiRequest } from './support/api'
import { otpOffset, waitForCode } from './support/otp'
import { resetRateLimits } from './support/fixtureBridge'
import type { FixtureManifest } from './support/manifest'
import type { Page } from '@playwright/test'

/**
 * The guarded sections of the route table.
 *
 * The table is the SINGLE SOURCE OF TRUTH of the frontend
 * (`src/app/router/policy.ts`), and the backend contracts mirror it
 * one-to-one after M14 (decisions D01 and D09):
 *
 *   /alerts            → SOC_ANALYST | SECURITY_MANAGER
 *   /policies          → SECURITY_ADMIN | SECURITY_MANAGER | SOC_ANALYST
 *                        (D09: the SOC and the Manager may READ the
 *                         policies; only the Admin may WRITE them)
 *   /admin/users       → SECURITY_ADMIN
 *   /admin/audit-logs  → SECURITY_ADMIN | SECURITY_MANAGER
 *                        (D09: the Manager may read the audit trail)
 *   /manager/*         → SECURITY_MANAGER
 *   /sessions, /devices, /profile → every authenticated user
 */
interface Section {
  /** The section id of the route table. */
  id: string
  /** The path of the section's landing page. */
  path: string
  /** The heading the landing page shows. */
  heading: string
}

const SECTIONS = {
  alerts: { id: 'alerts', path: '/alerts', heading: 'Hàng đợi cảnh báo' },
  policies: { id: 'policies', path: '/policies', heading: 'Chính sách phát hiện' },
  adminUsers: { id: 'admin-users', path: '/admin/users', heading: 'Quản lý người dùng' },
  auditLogs: {
    id: 'audit-logs',
    path: '/admin/audit-logs',
    heading: 'Nhật ký kiểm toán',
  },
  manager: {
    id: 'manager',
    path: '/manager/dashboard',
    heading: 'Bảng điều khiển quản lý',
  },
  selfService: { id: 'self-service', path: '/sessions', heading: 'Phiên đăng nhập' },
} satisfies Record<string, Section>

/** Every guarded section: a plain USER may enter none of them. */
const GUARDED_SECTIONS: Section[] = [
  SECTIONS.alerts,
  SECTIONS.policies,
  SECTIONS.adminUsers,
  SECTIONS.auditLogs,
  SECTIONS.manager,
]

/** The heading of the forbidden screen the guard redirects to. */
const FORBIDDEN_HEADING = 'Không đủ quyền truy cập'

/**
 * A minimal VALID policy rule.
 *
 * The RBAC probes must reach the authorization layer: a malformed body would
 * be refused with 422 by schema validation before RBAC is consulted, and the
 * test would pass or fail for the wrong reason. `fail_count_24h` is a real
 * detection feature, always non-negative.
 */
const VALID_PROBE_RULE = {
  name: 'fail_count_24h',
  field: 'fail_count_24h',
  operator: '>=',
  value: 0,
  weight: 1.0,
  score: 0.5,
  enabled: true,
}

/**
 * A unique, schema-valid policy version.
 *
 * A fixed version would collide with any policy another spec created first
 * (the API answers 409), and the probe needs a 201 to have a draft to test.
 */
function uniqueProbeVersion(): string {
  const stamp = Date.now()
  return `v9.${Math.floor(stamp / 1000) % 1000}.${stamp % 1000}`
}

/** Assert that the guard redirected the browser to the forbidden screen. */
async function expectForbidden(page: Page): Promise<void> {
  await expect(page).toHaveURL(/\/forbidden/, { timeout: 20_000 })
  await expect(page.getByRole('heading', { name: FORBIDDEN_HEADING })).toBeVisible()
}

test.describe('E2E-07 — RBAC', () => {
  test('hides the sections a role may not enter and shows the forbidden screen', async ({
    page,
    manifest,
  }) => {
    await loginAndWait(page, manifest, 'user')

    // The plain user reaches the self-service screens.
    await navigateTo(page, SECTIONS.selfService.path)
    await expect(
      page.getByRole('heading', { name: SECTIONS.selfService.heading }),
    ).toBeVisible({ timeout: 20_000 })

    // The sidebar offers NOTHING of the guarded sections: a link that
    // would answer 403 is not shown in the first place.
    for (const section of GUARDED_SECTIONS) {
      await expect(
        page.locator(`a[href="${section.path}"]`),
        `the sidebar offers '${section.path}' to a plain USER`,
      ).toHaveCount(0)
    }

    // --- and the URL is refused too ----------------------------------
    //
    // A hidden link is not a guard.  The URL is opened from INSIDE the
    // document, so this exercises the ROLE guard independently of the
    // SESSION-LITE restoration flow.
    for (const section of GUARDED_SECTIONS) {
      await navigateClientSide(page, section.path)
      await expectForbidden(page)
    }
  })

  test('lets each privileged role into its own sections and refuses the others', async ({
    page,
    manifest,
  }) => {
    // ----------------------------------------------------------------
    // The analyst: the alert queue, and a READ-ONLY policy section (D09)
    // ----------------------------------------------------------------
    await loginAndWait(page, manifest, 'analyst')

    await navigateTo(page, SECTIONS.alerts.path)
    await expect(page.getByRole('heading', { name: SECTIONS.alerts.heading })).toBeVisible({
      timeout: 20_000,
    })

    // D09: the SOC reads the policies.  The heading proves the screen is
    // really rendered, not just that the URL stayed.
    await navigateTo(page, SECTIONS.policies.path)
    await expect(page.getByRole('heading', { name: SECTIONS.policies.heading })).toBeVisible({
      timeout: 20_000,
    })

    // The analyst may read an existing policy detail (D09)...
    const policyId = manifest.detection.policies.active.id
    await navigateClientSide(page, `/policies/${policyId}`)
    await expect(page).toHaveURL(new RegExp(`/policies/${policyId}($|\\?)`), {
      timeout: 20_000,
    })
    // ...and the editor is read-only there: no write control is offered.
    await expect(page.locator('#policy-name')).toBeDisabled({ timeout: 20_000 })
    await expect(page.getByText('Chế độ chỉ đọc', { exact: false }).first()).toBeVisible()
    await expect(page.getByRole('button', { name: 'Kích hoạt chính sách' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Lưu thay đổi' })).toHaveCount(0)

    // The sections the analyst may NOT enter.
    for (const section of [SECTIONS.adminUsers, SECTIONS.auditLogs, SECTIONS.manager]) {
      await navigateClientSide(page, section.path)
      await expectForbidden(page)
    }

    // The refusal does not end the session: the analyst is still signed
    // in and can go back to a screen it may use.  The forbidden screen
    // has no shell of its own, so the way back is the self-service
    // section.
    await navigateClientSide(page, SECTIONS.selfService.path)
    await expect(
      page.getByRole('heading', { name: SECTIONS.selfService.heading }),
    ).toBeVisible({ timeout: 20_000 })

    // ----------------------------------------------------------------
    // The manager: analytics, alerts, policies (read) and the audit trail
    // ----------------------------------------------------------------
    //
    // The forbidden screen has no shell of its own, so the way back to
    // a screen with the top bar is the self-service section.
    await navigateClientSide(page, SECTIONS.selfService.path)
    await logoutVia(page)
    await loginAndWait(page, manifest, 'manager')

    for (const section of [
      SECTIONS.alerts,
      SECTIONS.policies,
      SECTIONS.manager,
      SECTIONS.auditLogs,
    ]) {
      await navigateTo(page, section.path)
      await expect(page.getByRole('heading', { name: section.heading })).toBeVisible({
        timeout: 20_000,
      })
    }

    // D09 grants the Manager the audit TRAIL only, never the IAM surface.
    await navigateClientSide(page, SECTIONS.adminUsers.path)
    await expectForbidden(page)

    // ----------------------------------------------------------------
    // The admin: the IAM surface, both of its sections
    // ----------------------------------------------------------------
    await navigateClientSide(page, SECTIONS.selfService.path)
    await logoutVia(page)
    await loginAndWait(page, manifest, 'admin')

    for (const section of [SECTIONS.policies, SECTIONS.adminUsers, SECTIONS.auditLogs]) {
      await navigateTo(page, section.path)
      await expect(page.getByRole('heading', { name: section.heading })).toBeVisible({
        timeout: 20_000,
      })
    }

    await navigateClientSide(page, SECTIONS.alerts.path)
    await expectForbidden(page)
  })

  test('answers 401 without a token and 403 with the wrong role', async ({
    manifest,
  }) => {
    // --- 401: no session at all -------------------------------------
    for (const path of [
      '/admin/users',
      '/admin/audit-logs',
      '/alerts',
      '/policies',
      '/manager/dashboard',
      '/auth/sessions',
    ]) {
      const anonymous = await apiRequest(path)
      expect(anonymous.status, `${path} answered ${anonymous.raw}`).toBe(401)
    }

    // --- 403: a valid session of the wrong role ----------------------
    const userToken = await tokenFor(manifest, 'user')

    for (const path of [
      '/admin/users',
      '/admin/audit-logs',
      '/alerts',
      '/policies',
      '/manager/dashboard',
    ]) {
      const wrongRole = await apiRequest(path, { token: userToken })
      expect(wrongRole.status, `${path} answered ${wrongRole.raw}`).toBe(403)
    }

    // --- and 200 with the right role ---------------------------------
    const analystToken = await tokenFor(manifest, 'analyst')

    const allowed = await apiRequest('/alerts', { token: analystToken })
    expect(allowed.status, allowed.raw).toBe(200)

    const stillForbidden = await apiRequest('/admin/users', { token: analystToken })
    expect(stillForbidden.status, stillForbidden.raw).toBe(403)

    // --- the SOC may READ a draft policy but never MUTATE one ---------
    //
    // The target is an EDITABLE draft: a SOC refusal on an already-active
    // policy would only prove that active policies are immutable, not
    // that the SOC is restricted.
    const adminToken = await tokenFor(manifest, 'admin')
    const draft = await apiRequest('/policies', {
      method: 'POST',
      token: adminToken,
      body: {
        version: uniqueProbeVersion(),
        name: 'SOC read-only probe',
        rules: [VALID_PROBE_RULE],
        config: {},
      },
    })
    expect(draft.status, draft.raw).toBe(201)
    const draftId = (draft.body as { id: string }).id
    const draftDetail = await apiRequest(`/policies/${draftId}`, {
      token: adminToken,
    })
    const token = (draftDetail.body as { updated_at: string }).updated_at

    const socRead = await apiRequest(`/policies/${draftId}`, { token: analystToken })
    expect(socRead.status, socRead.raw).toBe(200)

    for (const [path, method, body] of [
      [`/policies/${draftId}`, 'PUT', { expected_updated_at: token, name: 'soc wrote' }],
      [`/policies/${draftId}/submit`, 'POST', {
        change_reason: 'soc', expected_updated_at: token,
      }],
      [`/policies/${draftId}/activate`, 'POST', {
        expected_revision_id: '00000000-0000-0000-0000-000000000000',
      }],
      [`/policies/${draftId}/approve`, 'POST', {
        expected_revision_id: '00000000-0000-0000-0000-000000000000',
      }],
    ] as const) {
      const refused = await apiRequest(path, { method, token: analystToken, body })
      expect(refused.status, `${method} ${path} answered ${refused.raw}`).toBe(403)
    }

    // The SOC cannot CREATE either.
    const socCreate = await apiRequest('/policies', {
      method: 'POST',
      token: analystToken,
      body: { version: uniqueProbeVersion(), name: 'soc', rules: [VALID_PROBE_RULE], config: {} },
    })
    expect(socCreate.status, socCreate.raw).toBe(403)

    // The draft was not changed by any of it.
    const after = await apiRequest(`/policies/${draftId}`, { token: adminToken })
    expect((after.body as { name: string }).name).toBe('SOC read-only probe')
    expect((after.body as { status: string }).status).toBe('draft')

    // --- the Manager reads the audit trail, never the IAM surface ----
    const managerToken = await tokenFor(manifest, 'manager')
    const auditRead = await apiRequest('/admin/audit-logs', { token: managerToken })
    expect(auditRead.status, auditRead.raw).toBe(200)
    const usersRead = await apiRequest('/admin/users', { token: managerToken })
    expect(usersRead.status, usersRead.raw).toBe(403)
    // There is no user-CREATE route; the role grant is the privileged
    // write. The body is valid-shaped so a 403 proves the RBAC refusal
    // rather than a schema rejection.
    const userCreate = await apiRequest(`/admin/users/${manifest.core.user_ids.user}/roles`, {
      method: 'POST',
      token: managerToken,
      body: { role_ids: ['SECURITY_ADMIN'] },
    })
    expect(userCreate.status, userCreate.raw).toBe(403)

    // --- a GARBAGE token is a 401, not a 403 -------------------------
    //
    // The distinction matters: a malformed token is an UNAUTHENTICATED
    // request, while a valid token of a wrong role is an unauthorized
    // one.  A backend that answered 403 for both would tell a client
    // with an expired session that it needs different roles — and the
    // client would then try to log in with a role it does not have.
    const garbage = await apiRequest('/alerts', { token: 'not-a-real-token' })
    expect(garbage.status, garbage.raw).toBe(401)
  })
})

/**
 * The bearer token of a demo account.
 *
 * The account is held for an MFA challenge by the risk gate on a fresh
 * device, so the helper completes the handshake through the SMTP sink —
 * exactly the way the browser does.
 */
async function tokenFor(
  manifest: FixtureManifest,
  key: 'user' | 'analyst' | 'admin' | 'manager',
): Promise<string> {
  const account = manifest.core.users[key]
  const offset = otpOffset()

  await resetRateLimits()

  const login = await apiRequest('/auth/login', {
    method: 'POST',
    body: { username: account.username, password: passwordOf(key) },
  })

  const body = (login.body ?? {}) as Record<string, unknown>
  if (!body.mfa_required) {
    return String(body.access_token ?? '')
  }

  const code = await waitForCode(account.email, offset)
  const verified = await apiRequest('/auth/mfa/verify', {
    method: 'POST',
    body: { session_id: body.session_id, mfa_code: code },
  })

  expect(verified.status, verified.raw).toBe(200)
  return String((verified.body as Record<string, unknown>).access_token ?? '')
}
