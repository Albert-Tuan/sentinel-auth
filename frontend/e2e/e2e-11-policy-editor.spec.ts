/**
 * BUG-03 — Policy Editor hotfix: the browser acceptance.
 *
 * ---------------------------------------------------------------------------
 * THE FLOW UNDER TEST
 * ---------------------------------------------------------------------------
 *
 *   1. the admin opens a DRAFT policy in the editor
 *   2. the admin adds a rule through the UI
 *   3. the admin saves — and the screen CONFIRMS the save
 *   4. F5 — and the added rule is STILL THERE (the draft persisted)
 *   5. the admin edits the rule a second time and saves again
 *   6. the second save SUCCEEDS (no spurious 409 — this is the draft
 *      sync: the concurrency token follows the server)
 *   7. the admin activates the policy — a SEPARATE, confirmed operation
 *   8. the policy is now the ACTIVE one, and it is FROZEN
 *   9. a real login happens, and the Detection Engine scores it with
 *      the policy that was just activated
 *
 * ---------------------------------------------------------------------------
 * WHY THE POLICY IS THE ADMIN'S OWN
 * ---------------------------------------------------------------------------
 *
 * The test creates its OWN draft policy through the real API and edits
 * it.  It never touches the seeded policies: the seeded "active" one is
 * in service, and the seeded "draft" one is the owner's own row.  A test
 * that edited either of them would change the state of the stack it
 * runs against, and the run would not be repeatable.
 *
 * The test does activate its own policy at the end, because that IS the
 * behaviour under test — but it activates the policy it created, and it
 * deactivates nothing it did not activate itself.  The activation
 * replaces the previously active policy, which is the documented
 * behaviour of the endpoint (only one policy may be active at a time).
 */

import { expect, test, type ApiClient } from './support/fixtures'
import { apiLogin, apiRequest } from './support/api'
import { loginAndWait, passwordOf } from './support/login'
import { otpOffset, waitForCode } from './support/otp'
import { readSessionState } from './support/sessionState'
import { resetRateLimits, restoreActivePolicy } from './support/fixtureBridge'

/**
 * The version prefix of the policy the test creates.
 *
 * The exact version is derived from the clock, so two runs never collide
 * on the unique constraint the backend puts on `version`.
 */
const TEST_VERSION_PREFIX = 'v3'

/**
 * The live access token of a context.
 *
 * Every full page load restores the session, and the restore REFRESHES
 * it — the refresh rotates both tokens, so a token captured before a
 * `page.goto()` is dead by the time the test uses it.  The token is read
 * at the moment of the call.
 */
async function liveAccessToken(page: import('@playwright/test').Page): Promise<string> {
  const state = await readSessionState(page)
  expect(state.accessToken, 'the page holds no access token').not.toBe('')
  return state.accessToken
}

/**
 * A version string that is unique for the run, so the test is repeatable.
 *
 * The backend only accepts the `v<major>[.<minor>…]` shape, so the
 * uniqueness has to come from the numbers and not from a suffix.
 */
function uniqueVersion(): string {
  const stamp = Date.now()
  return `${TEST_VERSION_PREFIX}.${Math.floor(stamp / 1000) % 1000}.${stamp % 1000}`
}

test.describe('BUG-03 — the policy editor persists, syncs and freezes', () => {
  /**
   * Put the stack back the way the scenario found it.
   *
   * The activation is the behaviour under test, and its side effect is
   * that the policy that WAS in service is no longer in service — that
   * is what "only one policy may be active at a time" means.
   *
   * The cleanup is therefore REQUIRED, not optional: this scenario
   * activates a policy that scores EVERY login as "high", and the
   * pre-token gate holds the token of every such login.  Without the
   * restore, the stack would keep that policy in service and every later
   * scenario of the suite would be challenged for MFA — the suite would
   * report failures that have nothing to do with the scenarios
   * themselves.
   *
   * `afterEach` runs after every test, including a failed one, so a
   * scenario that dies half-way through still leaves the stack with
   * exactly one active policy.
   */
  test.afterEach(async () => {
    await restoreActivePolicy()
  })

  /**
   * The scenario needs a stack whose policy in service does NOT gate the
   * logins.
   *
   * The scenario itself activates a policy that scores every login as
   * "high", and the pre-token gate then holds the token of every login.
   * If a previous run died before its cleanup, the stack would still
   * have that policy in service, and the admin's own login would be
   * challenged for MFA — the scenario would fail on its very first step,
   * for a reason that has nothing to do with the editor.
   *
   * The restore therefore runs BEFORE the scenario as well: the
   * precondition is established by the suite, not inherited from
   * whatever the last run left behind.
   */
  test.beforeEach(async () => {
    await restoreActivePolicy()
  })

  test('add a rule, save, reload, edit again, activate, and let the detection score a real login', async ({
    browser,
    manifest,
    api,
  }) => {
    const context = await browser.newContext()
    const page = await context.newPage()

    try {
      // -------------------------------------------------------------------
      // 1. The admin signs in.
      // -------------------------------------------------------------------
      await loginAndWait(page, manifest, 'admin')

      /**
       * The admin's live token.
       *
       * Every full page load restores the session, and the restore
       * REFRESHES it — the refresh rotates both tokens, so a token
       * captured before a `page.goto()` is dead by the time the test
       * uses it, and the API answers 401 for a session that is perfectly
       * alive.  The token is therefore read at the moment of the call.
       */
      const adminToken = () => liveAccessToken(page)

      // -------------------------------------------------------------------
      // 2. The test creates its OWN draft policy through the real API.
      // -------------------------------------------------------------------
      const version = uniqueVersion()
      const createResponse = await api.request('/policies', {
        method: 'POST',
        token: await adminToken(),
        body: {
          version,
          name: 'BUG-03 E2E policy',
          description: 'Created by the BUG-03 browser acceptance.',
          rules: [
            {
              // A rule on a feature that is ALWAYS non-negative, with a
              // weight of 1.0.  The point is to make the score of this
              // policy DETERMINISTIC: the test activates the policy and
              // then needs a CRITICAL verdict for the alert to exist, and
              // a rule that depends on the account's history would make
              // the outcome depend on what the stack did before the test
              // ran.  The rule is valid — the backend accepts it, and the
              // backend's own validators are what the editor mirrors.
              name: 'fail_count_24h',
              field: 'fail_count_24h',
              operator: '>=',
              value: 0,
              weight: 1.0,
              score: 0.9,
              enabled: true,
              description: null,
            },
          ],
          config: {
            weights: { rule: 0.4, ml: 0.6 },
            // The thresholds are chosen so the verdict is DETERMINISTIC.
            //
            // The rule above fires on every attempt, so the rule score is
            // 0.9 before the editor adds its own rule, and the two rules
            // together are normalised by their total weight.  With the
            // canonical thresholds (0.25 / 0.5 / 0.75) that lands on
            // "medium", and an alert is only created for "high" and
            // "critical" — the test would then time out waiting for an
            // alert that the DESIGN says must not exist.
            //
            // Lowering the "high" boundary to 0.5 makes the same score
            // land on "high", which is the level the Detection Engine
            // alerts on.  The thresholds are part of the policy the
            // backend validates, so this is a legal policy — not a
            // relaxed assertion.
            thresholds: { low: 0.25, medium: 0.4, high: 0.5 },
          },
        },
      })
      expect(createResponse.status).toBe(201)
      const created = createResponse.body as { id: string; updated_at: string }
      const policyId = created.id

      // The policy starts INACTIVE — the activation is a separate step.
      const afterCreate = await api.request(`/policies/${policyId}`, {
        token: await adminToken(),
      })
      expect(afterCreate.status).toBe(200)
      const draft = afterCreate.body as {
        id: string
        is_active: boolean
        activated_at: string | null
        rules: Array<{ name: string; value: unknown }>
      }
      expect(draft.is_active).toBe(false)
      expect(draft.activated_at).toBeNull()
      expect(draft.rules).toHaveLength(1)

      // -------------------------------------------------------------------
      // 3. The admin opens the policy in the editor.
      // -------------------------------------------------------------------
      await page.goto(`/policies/${policyId}`)
      await expect(
        page.getByRole('heading', { name: 'Cấu hình chính sách' }),
      ).toBeVisible({ timeout: 20_000 })

      // -------------------------------------------------------------------
      // 4. The admin adds a rule through the UI.
      // -------------------------------------------------------------------
      await page.getByRole('button', { name: /thêm quy tắc/i }).click()
      await expect(page.getByText(/\[RULE 02\]/)).toBeVisible({ timeout: 10_000 })

      // The new rule is filled in through the real form controls.
      await page.getByLabel('Tên quy tắc').nth(1).fill('new_device')
      await page.getByLabel('Trường dữ liệu').nth(1).selectOption('new_device')
      await page.getByLabel('Giá trị').nth(1).fill('true')
      await page.getByLabel('Trọng số [0.0-1.0]').nth(1).fill('0.5')
      await page.getByLabel('Điểm [0.0-1.0]').nth(1).fill('0.9')

      // -------------------------------------------------------------------
      // 5. The admin saves — and the screen CONFIRMS the save.
      // -------------------------------------------------------------------
      await page.getByRole('button', { name: /lưu thay đổi/i }).click()

      // The confirmation is the fix for "no feedback after a save".
      await expect(
        page.getByText(/đã lưu thay đổi/i).first(),
      ).toBeVisible({ timeout: 20_000 })

      // The backend has TWO rules now.
      const afterSave = await api.request(`/policies/${policyId}`, {
        token: await adminToken(),
      })
      expect(afterSave.status).toBe(200)
      const saved = afterSave.body as {
        rules: Array<{ name: string; field: string; value: unknown }>
        updated_at: string
      }
      expect(saved.rules).toHaveLength(2)
      expect(saved.rules.map((rule) => rule.name)).toContain('new_device')

      // -------------------------------------------------------------------
      // 6. F5 — and the added rule is STILL THERE.
      // -------------------------------------------------------------------
      await page.reload()
      await expect(
        page.getByRole('heading', { name: 'Cấu hình chính sách' }),
      ).toBeVisible({ timeout: 20_000 })

      await expect(page.getByText(/\[RULE 02\]/)).toBeVisible({ timeout: 20_000 })
      await expect(page.getByLabel('Tên quy tắc').nth(1)).toHaveValue('new_device')

      // -------------------------------------------------------------------
      // 7. The admin edits the rule a SECOND time and saves again.
      // -------------------------------------------------------------------
      //
      // This is the draft-sync check: the second save must carry the
      // `updated_at` the server returned by the FIRST save.  A draft
      // that kept the pre-save token would be refused with a 409
      // "Policy was modified by someone else" — a conflict with nobody.
      await page.getByLabel('Điểm [0.0-1.0]').nth(1).fill('0.95')
      await page.getByRole('button', { name: /lưu thay đổi/i }).click()

      await expect(
        page.getByText(/đã lưu thay đổi/i).first(),
      ).toBeVisible({ timeout: 20_000 })

      const afterSecondSave = await api.request(`/policies/${policyId}`, {
        token: await adminToken(),
      })
      expect(afterSecondSave.status).toBe(200)
      const twice = afterSecondSave.body as {
        rules: Array<{ name: string; score: number }>
      }
      expect(twice.rules).toHaveLength(2)
      const newDeviceRule = twice.rules.find((rule) => rule.name === 'new_device')
      expect(newDeviceRule).toBeDefined()
      expect(newDeviceRule!.score).toBeCloseTo(0.95, 5)

      // The error panel must NOT be on screen: the second save worked.
      await expect(page.getByText(/không thể lưu chính sách/i)).toHaveCount(0)

      // -------------------------------------------------------------------
      // 8. The analyst's token is taken BEFORE the activation.
      //
      // The activation puts a policy in service that scores every login
      // as "high", and the pre-token gate holds the token of every login
      // that is judged "high".  An analyst who signed in AFTER the
      // activation would therefore be challenged for MFA and could not
      // read the alerts at all — the check would be impossible to run,
      // not merely inconvenient.
      //
      // The token is taken while the previous policy is still in service,
      // so the analyst signs in normally.
      const analystToken = await apiLogin(
        manifest.core.users.analyst.username,
        passwordOf('analyst'),
      )

      const beforeAlerts = await countAlerts(api, analystToken.accessToken)

      // -------------------------------------------------------------------
      // 9. The admin activates the policy — a SEPARATE, confirmed operation.
      //
      // M15: the activation requires an APPROVED revision.  The Admin
      // submits, an INDEPENDENT Manager approves that exact revision,
      // and the Admin then activates it.  The roles are the real ones.
      // -------------------------------------------------------------------
      const adminBearer = await adminToken()
      const current = await api.request(`/policies/${policyId}`, {
        token: adminBearer,
      })
      expect(current.status, current.raw).toBe(200)
      const submitted = await api.request(`/policies/${policyId}/submit`, {
        method: 'POST',
        token: adminBearer,
        body: {
          change_reason: 'BUG-03 browser acceptance',
          // M15: the mandatory content-concurrency token.
          expected_updated_at: (current.body as { updated_at: string }).updated_at,
        },
      })
      expect(submitted.status, submitted.raw).toBe(201)
      const revisionId = (
        submitted.body as { current_revision: { id: string } }
      ).current_revision.id

      // The Manager is held for MFA on a fresh device, so the helper
      // completes the real handshake through the SMTP sink.
      const managerToken = await bearerTokenOf('manager', manifest)

      const approved = await api.request(`/policies/${policyId}/approve`, {
        method: 'POST',
        token: managerToken,
        body: {
          expected_revision_id: revisionId,
          review_comment: 'BUG-03: approved by an independent Manager',
        },
      })
      expect(approved.status, approved.raw).toBe(200)

      // -------------------------------------------------------------------
      // 9b. The M15 approval-invalidation contract, through the real API.
      //
      //   a. A MEANINGFUL edit of the approved policy is ACCEPTED, clears the
      //      approval and returns the policy to draft; the old revision can
      //      no longer be activated (409), and the edit's stored token moves.
      //   b. A NO-OP edit of the re-approved policy preserves the approval.
      //   c. A STALE submit token is rejected with 409.
      // -------------------------------------------------------------------
      const approvedDetail = await api.request(`/policies/${policyId}`, {
        token: await adminToken(),
      })
      expect(approvedDetail.status, approvedDetail.raw).toBe(200)
      const approvedToken = (approvedDetail.body as { updated_at: string }).updated_at
      expect((approvedDetail.body as { status: string }).status).toBe('approved')

      const meaningful = await api.request(`/policies/${policyId}`, {
        method: 'PUT',
        token: await adminToken(),
        body: {
          expected_updated_at: approvedToken,
          description: 'a meaningful edit invalidates the approval',
        },
      })
      expect(meaningful.status, meaningful.raw).toBe(200)
      const invalidated = meaningful.body as {
        status: string
        approved: boolean
        approval_state: string
        updated_at: string
      }
      expect(invalidated.status).toBe('draft')
      expect(invalidated.approved).toBe(false)
      expect(invalidated.approval_state).toBe('approval_invalidated')
      expect(invalidated.updated_at).not.toBe(approvedToken)

      const staleActivation = await api.request(`/policies/${policyId}/activate`, {
        method: 'POST',
        token: await adminToken(),
        body: { expected_revision_id: revisionId },
      })
      expect(staleActivation.status, staleActivation.raw).toBe(409)

      const staleSubmit = await api.request(`/policies/${policyId}/submit`, {
        method: 'POST',
        token: await adminToken(),
        body: {
          change_reason: 'stale token',
          expected_updated_at: approvedToken,
        },
      })
      expect(staleSubmit.status, staleSubmit.raw).toBe(409)

      const resubmitted = await api.request(`/policies/${policyId}/submit`, {
        method: 'POST',
        token: await adminToken(),
        body: {
          change_reason: 'resubmission after the edit',
          expected_updated_at: invalidated.updated_at,
        },
      })
      expect(resubmitted.status, resubmitted.raw).toBe(201)
      const secondRevision = (
        resubmitted.body as { current_revision: { id: string } }
      ).current_revision.id
      expect(secondRevision).not.toBe(revisionId)

      const reapproved = await api.request(`/policies/${policyId}/approve`, {
        method: 'POST',
        token: managerToken,
        body: { expected_revision_id: secondRevision },
      })
      expect(reapproved.status, reapproved.raw).toBe(200)
      const reapprovedDetail = await api.request(`/policies/${policyId}`, {
        token: await adminToken(),
      })
      const reapprovedToken = (reapprovedDetail.body as { updated_at: string }).updated_at

      // A NO-OP edit (the same name) preserves the valid approval.
      const noop = await api.request(`/policies/${policyId}`, {
        method: 'PUT',
        token: await adminToken(),
        body: {
          expected_updated_at: reapprovedToken,
          name: (reapprovedDetail.body as { name: string }).name,
        },
      })
      expect(noop.status, noop.raw).toBe(200)
      expect((noop.body as { status: string }).status).toBe('approved')
      expect((noop.body as { approved: boolean }).approved).toBe(true)

      await page.reload()
      await page.getByRole('button', { name: /kích hoạt chính sách/i }).click()

      const dialog = page.getByRole('dialog')
      await expect(dialog).toBeVisible({ timeout: 15_000 })
      await expect(
        dialog.getByText(/chỉ một chính sách có thể được kích hoạt/i),
      ).toBeVisible()

      await dialog.getByRole('button', { name: /^Kích hoạt$/ }).click()

      // The policy is in service now.
      await expect(page.getByText('ĐANG ÁP DỤNG').first()).toBeVisible({
        timeout: 20_000,
      })

      const afterActivate = await api.request(`/policies/${policyId}`, {
        token: await adminToken(),
      })
      expect(afterActivate.status).toBe(200)
      const active = afterActivate.body as {
        is_active: boolean
        activated_at: string | null
      }
      expect(active.is_active).toBe(true)
      expect(active.activated_at).not.toBeNull()

      // -------------------------------------------------------------------
      // 10. The activated policy is FROZEN: the editor refuses to write.
      // -------------------------------------------------------------------
      await expect(page.getByText(/chế độ chỉ đọc/i)).toBeVisible({
        timeout: 20_000,
      })
      await expect(
        page.getByRole('button', { name: /lưu thay đổi/i }),
      ).toHaveCount(0)

      // And the frozen policy does not offer the activation either.
      await expect(
        page.getByRole('button', { name: /kích hoạt chính sách/i }),
      ).toHaveCount(0)

      // -------------------------------------------------------------------
      // 11. A REAL login, scored by the policy that was just activated.
      // -------------------------------------------------------------------
      //
      // The detection must use the policy the test activated.  The proof
      // is the `policy_id` the Detection Engine wrote on the alert: the
      // alert references the policy that scored it.
      //
      // The victim logs in with a WRONG password, so the attempt fails
      // and the policy scores the failure.
      const loginResponse = await api.request('/auth/login', {
        method: 'POST',
        body: {
          username: manifest.core.users.user.username,
          password: 'definitely-not-the-password',
        },
      })
      expect(loginResponse.status).toBe(401)

      // The delivery is asynchronous, so the alert is polled for a short
      // while instead of being assumed.
      const alert = await waitForAlert(
        api,
        analystToken.accessToken,
        beforeAlerts,
        policyId,
      )
      expect(alert).not.toBeNull()
      expect(alert!.policy_id).toBe(policyId)
      expect(alert!.risk_level).toBeTruthy()    } finally {
      await context.close()
    }
  })
})

/** The number of alerts the Detection Engine holds. */
async function countAlerts(api: ApiClient, token: string): Promise<number> {
  const response = await api.request('/alerts?limit=100', { token })
  if (response.status !== 200) return 0
  const body = response.body as { alerts?: unknown[]; total?: number }
  return body.total ?? body.alerts?.length ?? 0
}

/**
 * The bearer token of a demo account, through the REAL handshake.
 *
 * `apiLogin` can only handle an account that is not held for MFA.  The
 * Manager (and the Admin) can be challenged, so this helper completes
 * the OTP step through the SMTP sink when the login asks for it --
 * exactly the way the browser does.
 */
async function bearerTokenOf(
  key: 'admin' | 'manager',
  manifest: { core: { users: Record<string, { username: string; email: string }> } },
): Promise<string> {
  const account = manifest.core.users[key]
  const offset = otpOffset()
  await resetRateLimits()

  const login = await apiRequest('/auth/login', {
    method: 'POST',
    body: { username: account.username, password: passwordOf(key) },
  })
  const body = (login.body ?? {}) as Record<string, unknown>
  if (!body.mfa_required) return String(body.access_token ?? '')

  const code = await waitForCode(account.email, offset)
  const verified = await apiRequest('/auth/mfa/verify', {
    method: 'POST',
    body: { session_id: body.session_id, mfa_code: code },
  })
  expect(verified.status, verified.raw).toBe(200)
  return String((verified.body as Record<string, unknown>).access_token ?? '')
}

/**
 * Wait for a NEW alert that references the policy the test activated.
 *
 * The delivery from Core to Detection is asynchronous and best-effort,
 * so the alert is polled for a bounded time.  A timeout is a failure,
 * not a reason to relax the assertion.
 */
async function waitForAlert(
  api: ApiClient,
  token: string,
  before: number,
  policyId: string,
): Promise<{ policy_id: string | null; risk_level: string } | null> {
  const deadline = Date.now() + 30_000
  while (Date.now() < deadline) {
    const response = await api.request('/alerts?limit=100', { token })
    if (response.status === 200) {
      const body = response.body as {
        alerts?: Array<{
          policy_id: string | null
          risk_level: string
        }>
        total?: number
      }
      const alerts = body.alerts ?? []
      const total = body.total ?? alerts.length
      if (total > before) {
        const match = alerts.find((entry) => entry.policy_id === policyId)
        if (match) return match
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 1000))
  }
  return null
}
