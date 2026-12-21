/**
 * E2E-04 — the protective actions.
 *
 * Request a protective action → verify the REAL Core state.
 *
 * The 502 case: the UI must report that the action was NOT applied.
 *
 * ---------------------------------------------------------------------------
 * WHY THE CORE STATE IS CHECKED BEHAVIOURALLY
 * ---------------------------------------------------------------------------
 *
 * `REQUIRE_MFA` sets `users.detection_mfa_once` in the CORE context —
 * a flag no endpoint exposes.  The only honest way to show that the
 * state really changed is to let the SUBJECT try to log in: the next
 * login must be held for an MFA challenge.
 *
 * That is a BEHAVIOURAL proof, and it is what the test uses.  A test
 * that only asserted "the request returned 200" would prove nothing
 * about the Core state.
 *
 * The second half of the scenario is the failure mode that matters most
 * for a security product: when Core CANNOT enforce the action, the
 * backend answers 502, and the UI must say — loudly — that the action
 * was NOT applied.  A UI that reported success would leave a locked-out
 * user believing they were protected when they were not.
 */

import { expect, test } from './support/fixtures'
import { loginAndWait, passwordOf, passwordOfUsername } from './support/login'
import { navigateTo, openAlertDetail } from './support/navigation'
import { createAlert, createOrphanAlert, setMfaGate } from './support/fixtureBridge'
import { apiLogin, apiRequest, probeLogin } from './support/api'

/** The key of the alert with a real subject. */
const ALERT_KEY = 'e2e-04-action'

/** The key of the alert whose subject Core does not know. */
const ORPHAN_KEY = 'e2e-04-orphan'

test.describe('E2E-04 — Protective actions', () => {
  test('applies a protective action and proves the Core state really changed', async ({
    page,
    manifest,
  }) => {
    const alert = await createAlert(ALERT_KEY, 'high', 'open')
    await setMfaGate(alert.subject_username, false)

    // Capture timeline event IDs BEFORE this action so we prove a NEW event.
    const analystSession = await apiLogin(
      manifest.core.users.analyst.username,
      passwordOf('analyst'),
    )
    const beforeTimelineRes = await apiRequest(`/alerts/${alert.alert_id}/timeline`, {
      token: analystSession.accessToken,
    })
    expect(beforeTimelineRes.status, beforeTimelineRes.raw).toBe(200)
    const beforeIds = new Set(
      ((beforeTimelineRes.body ?? []) as Array<{ id: string }>).map((e) => e.id),
    )

    await loginAndWait(page, manifest, 'analyst')

    await openAlertDetail(page, alert.alert_id, `(e2e-04-action)`)
    await expect(page.getByRole('heading', { name: 'Chi tiết cảnh báo' })).toBeVisible()
    await expect(
      page.getByRole('button', { name: 'Hành động bảo vệ' }),
    ).toBeEnabled({ timeout: 15_000 })

    await page.getByRole('button', { name: 'Hành động bảo vệ' }).click()

    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await expect(dialog.getByText('Chạy hành động bảo vệ?')).toBeVisible()

    await dialog.locator('#alert-action').selectOption('REQUIRE_MFA')
    await dialog.getByLabel('Lý do', { exact: true }).fill('M13.2 E2E-04 — force the MFA.')

    const responsePromise = page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' &&
        res.url().includes(`/api/v1/alerts/${alert.alert_id}/actions`),
    )
    await dialog.getByRole('button', { name: 'Chạy hành động' }).click()
    const actionResp = await responsePromise
    expect(actionResp.status()).toBe(200)
    expect(actionResp.headers()['x-sentinel-operation-state']).toBe('applied')

    const statusBanner = page
      .getByRole('status')
      .filter({ hasText: 'HÀNH ĐỘNG ĐÃ ĐƯỢC ÁP DỤNG' })
    await expect(statusBanner).toBeVisible({ timeout: 15_000 })
    await expect(statusBanner).toContainText(/REQUIRE_MFA · kết quả thực thi:/)

    // Prove a NEW action_applied event was written on this first attempt.
    const afterTimelineRes = await apiRequest(`/alerts/${alert.alert_id}/timeline`, {
      token: analystSession.accessToken,
    })
    expect(afterTimelineRes.status, afterTimelineRes.raw).toBe(200)
    const newEvents = (
      (afterTimelineRes.body ?? []) as Array<{ id: string; event_type: string }>
    ).filter((e) => !beforeIds.has(e.id))
    expect(newEvents.some((e) => e.event_type === 'action_applied')).toBe(true)

    // Prove Core state really changed behaviourally (flag was cleared before).
    const login = await probeLogin(
      alert.subject_username,
      passwordOfUsername(manifest, alert.subject_username),
    )

    expect(login.mfaRequired).toBe(true)
  })

  test('reports a 502 as "the action was NOT applied"', async ({ page, manifest }) => {
    const orphan = await createOrphanAlert(ORPHAN_KEY)
    const analystSession = await apiLogin(
      manifest.core.users.analyst.username,
      passwordOf('analyst'),
    )
    const beforeTimelineRes = await apiRequest(`/alerts/${orphan.alert_id}/timeline`, {
      token: analystSession.accessToken,
    })
    expect(beforeTimelineRes.status, beforeTimelineRes.raw).toBe(200)
    const beforeIds = new Set(
      ((beforeTimelineRes.body ?? []) as Array<{ id: string }>).map((e) => e.id),
    )

    await loginAndWait(page, manifest, 'analyst')

    await openAlertDetail(page, orphan.alert_id, `(e2e-04-orphan)`)
    await expect(page.getByRole('heading', { name: 'Chi tiết cảnh báo' })).toBeVisible()

    await page.getByRole('button', { name: 'Hành động bảo vệ' }).click()

    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()

    await dialog.locator('#alert-action').selectOption('REQUIRE_MFA')
    await dialog.getByLabel('Lý do').fill('M13.2 E2E-04 — orphan subject, Core cannot enforce.')

    const responsePromise = page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' &&
        res.url().includes(`/api/v1/alerts/${orphan.alert_id}/actions`),
    )
    await dialog.getByRole('button', { name: 'Chạy hành động' }).click()
    const actionResp = await responsePromise
    expect(actionResp.status()).toBe(502)
    expect(actionResp.headers()['x-sentinel-operation-state']).toBe('failed')

    const notice = page.getByRole('alert').filter({ hasText: 'HÀNH ĐỘNG KHÔNG ĐƯỢC ÁP DỤNG' })
    await expect(notice).toBeVisible({ timeout: 15_000 })
    await expect(notice).toContainText('chưa được áp dụng')

    const afterTimelineRes = await apiRequest(`/alerts/${orphan.alert_id}/timeline`, {
      token: analystSession.accessToken,
    })
    expect(afterTimelineRes.status, afterTimelineRes.raw).toBe(200)
    const newEvents = (
      (afterTimelineRes.body ?? []) as Array<{ id: string; event_type: string }>
    ).filter((e) => !beforeIds.has(e.id))
    expect(newEvents.some((e) => e.event_type === 'action_failed')).toBe(true)

    // The client keeps working after the failure.
    await navigateTo(page, '/alerts')
    await expect(page.getByRole('heading', { name: 'Hàng đợi cảnh báo' })).toBeVisible()
  })
})
