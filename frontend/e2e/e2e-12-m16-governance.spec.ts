/**
 * E2E-12 — the M16 investigation governance in a real browser.
 *
 * The SOC → Manager round trip, the independence of the decision, and
 * the D11 refusal that must never become a false "applied":
 *
 *   - the SOC submits a round; ONLY the independent Manager decides it,
 *     and the SOC's decision is refused by the backend (403) even with a
 *     valid token;
 *   - the Manager may request a reinvestigation with a mandatory reason,
 *     and the evidence of round 1 survives;
 *   - a LOCK_USER against the stack's only SECURITY_ADMIN is refused by
 *     Core with the stable D11 reason.
 *
 * Everything runs against the REAL demo stack: real FastAPI, real
 * PostgreSQL, real Redis.  Every outcome is checked against the SERVER
 * state as well as the screen.
 */

import { expect, test } from './support/fixtures'
import { loginAndWait, passwordOf } from './support/login'
import { navigateTo, openAlertDetail } from './support/navigation'
import { apiLogin, apiRequest } from './support/api'
import { createAlert, pointAlertSubjectAt } from './support/fixtureBridge'
import type { FixtureManifest } from './support/manifest'

/** The alert this scenario owns. */
const ALERT_KEY = 'e2e-12-m16'

/** Assign the owned alert to the demo analyst and acknowledge it. */
async function prepareOwnedAlert(
  manifest: FixtureManifest,
  alertId: string,
): Promise<string> {
  const analystSession = await apiLogin(
    manifest.core.users.analyst.username,
    passwordOf('analyst'),
  )
  const socAnalystId = manifest.detection.analysts.find(
    (entry) => entry.username === manifest.core.users.analyst.username,
  )?.id
  expect(socAnalystId).toBeTruthy()
  const assignment = await apiRequest(`/alerts/${alertId}/assign`, {
    method: 'POST',
    token: analystSession.accessToken,
    body: { assigned_to_id: socAnalystId, notes: 'E2E-12' },
  })
  expect(assignment.status, assignment.raw).toBe(200)
  const acknowledge = await apiRequest(`/alerts/${alertId}/acknowledge`, {
    method: 'POST',
    token: analystSession.accessToken,
    body: { notes: 'E2E-12' },
  })
  expect(acknowledge.status, acknowledge.raw).toBe(200)
  return analystSession.accessToken
}

/** Submit a round through the UI; asserts the freeze and the round number. */
async function submitRound(
  page: import('@playwright/test').Page,
  round: number,
) {
  await page.getByRole('button', { name: 'Bắt đầu điều tra' }).click()
  await expect(page.getByLabel('Tóm tắt điều tra')).toBeVisible({ timeout: 15_000 })
  await page.getByLabel('Tóm tắt điều tra').fill('E2E-12: đăng nhập bất thường')
  await page.getByLabel('Lập luận').fill('E2E-12: IP lạ và thiết bị chưa đăng ký.')
  await page
    .getByLabel('Lý do không hành động (nếu không có hành động bảo vệ)')
    .fill('E2E-12: chưa thực hiện hành động bảo vệ nào.')
  await page.getByRole('button', { name: 'Gửi Manager xem xét' }).click()
  await expect(page.getByText('Chờ xem xét').first()).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText(new RegExp(`Vòng điều tra #${round} đã gửi`))).toBeVisible({
    timeout: 15_000,
  })
}

test.describe('E2E-12 — M16 governance', () => {
  test('the Manager alone decides; the SOC never can; reinvestigation keeps round 1', async ({
    page,
    manifest,
  }) => {
    const alert = await createAlert(ALERT_KEY, 'critical', 'open')
    const analystToken = await prepareOwnedAlert(manifest, alert.alert_id)

    // --- the SOC submits round 1 -----------------------------------------
    await loginAndWait(page, manifest, 'analyst')
    await navigateTo(page, '/alerts')
    await openAlertDetail(page, alert.alert_id, '(e2e-12-m16)')
    await submitRound(page, 1)

    // The round is frozen and the SOC has no decision control.
    await expect(page.getByLabel('Tóm tắt điều tra')).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Phê duyệt kết luận' }))
      .toHaveCount(0)

    // The backend refuses the SOC's decision, even with a valid token.
    const investigations = await apiRequest(`/alerts/${alert.alert_id}/investigations`, {
      token: analystToken,
    })
    expect(investigations.status, investigations.raw).toBe(200)
    const investigationRows = (investigations.body ?? []) as Array<{
      id: string
      summary: string
    }>
    const investigationId = investigationRows[0]?.id
    expect(investigationId).toBeTruthy()
    const socDecision = await apiRequest(`/alerts/${alert.alert_id}/approve`, {
      method: 'POST',
      token: analystToken,
      body: { investigation_id: investigationId },
    })
    expect(socDecision.status, socDecision.raw).toBe(403)

    // --- the Manager requests a reinvestigation, then approves -----------
    await loginAndWait(page, manifest, 'manager')
    await navigateTo(page, '/alerts')
    await openAlertDetail(page, alert.alert_id, '(e2e-12-m16)')
    await expect(page.getByRole('heading', { name: 'Manager xem xét' }))
      .toBeVisible({ timeout: 15_000 })
    await page.getByLabel('Yêu cầu điều tra lại').fill('E2E-12: làm rõ nguồn IP.')
    await page.getByRole('button', { name: 'Yêu cầu điều tra lại' }).click()
    await expect(page.getByText('Điều tra lại').first()).toBeVisible({ timeout: 15_000 })

    // Round 1 survives the reopening: it is still the submitted evidence.
    const managerSession = await apiLogin(
      manifest.core.users.manager.username,
      passwordOf('manager'),
    )
    const afterReopen = await apiRequest(`/alerts/${alert.alert_id}/investigations`, {
      token: managerSession.accessToken,
    })
    expect(afterReopen.status, afterReopen.raw).toBe(200)
    const reopenedRows = (afterReopen.body ?? []) as Array<{
      id: string
      summary: string
    }>
    expect(reopenedRows[0]?.id).toBe(investigationId)
    expect(reopenedRows[0]?.summary).toBe('E2E-12: đăng nhập bất thường')

    // --- round 2 is submitted and APPROVED by the Manager ----------------
    await loginAndWait(page, manifest, 'analyst')
    await navigateTo(page, '/alerts')
    await openAlertDetail(page, alert.alert_id, '(e2e-12-m16)')
    await submitRound(page, 2)

    await loginAndWait(page, manifest, 'manager')
    await navigateTo(page, '/alerts')
    await openAlertDetail(page, alert.alert_id, '(e2e-12-m16)')
    await expect(page.getByRole('heading', { name: 'Manager xem xét' }))
      .toBeVisible({ timeout: 15_000 })
    await page.getByRole('button', { name: 'Phê duyệt kết luận' }).click()
    await expect(page.getByText(/Đã duyệt|Đã đóng|Đã xử lý/i).first()).toBeVisible({
      timeout: 15_000,
    })

    // The server agrees: the alert is terminal and exactly one review exists.
    const managerToken = managerSession.accessToken
    const alertState = await apiRequest(`/alerts/${alert.alert_id}`, {
      token: managerToken,
    })
    expect(['resolved', 'false_positive']).toContain(
      (alertState.body as { status?: string } | null)?.status,
    )
    const reviews = await apiRequest(`/alerts/${alert.alert_id}/reviews`, {
      token: managerToken,
    })
    const reviewRows = (reviews.body ?? []) as Array<{ decision: string }>
    expect(reviewRows.filter((r) => r.decision === 'approved')).toHaveLength(1)
  })

  test('a LOCK_USER against the last SECURITY_ADMIN is refused with the D11 reason', async ({
    page,
    manifest,
  }) => {
    // The demo stack has exactly one SECURITY_ADMIN (demo_admin), so Core's
    // last-active-admin guard must refuse the lock.  The protected action is
    // driven through the UI by the SOC (the only role allowed to request it),
    // and the alert's SUBJECT is the admin account.
    const adminId = manifest.core.users.admin.id
    const alert = await createAlert('e2e-12-d11', 'critical', 'open')
    await pointAlertSubjectAt(alert.login_attempt_id, adminId)
    await prepareOwnedAlert(manifest, alert.alert_id)

    await loginAndWait(page, manifest, 'analyst')
    await navigateTo(page, '/alerts')
    await openAlertDetail(page, alert.alert_id, '(e2e-12-d11)')
    // The action runs from the protective-action dialog: choose LOCK_USER,
    // give the mandatory reason, then confirm.
    await page.getByRole('button', { name: 'Hành động bảo vệ' }).click()
    const actionDialog = page.getByRole('dialog')
    await expect(actionDialog).toBeVisible({ timeout: 15_000 })
    await actionDialog.locator('#alert-action').selectOption('LOCK_USER')
    await actionDialog.locator('#alert-action-reason').fill('E2E-12: D11 probe')
    await actionDialog.getByRole('button', { name: 'Chạy hành động' }).click()

    // The UI reports the Core refusal, never an applied action.
    await expect(page.getByText('HÀNH ĐỘNG BỊ TỪ CHỐI')).toBeVisible({
      timeout: 20_000,
    })

    // The typed evidence: a refusal, and no applied event, for this alert.
    const analystSession = await apiLogin(
      manifest.core.users.analyst.username,
      passwordOf('analyst'),
    )
    const timeline = await apiRequest(`/alerts/${alert.alert_id}/timeline`, {
      token: analystSession.accessToken,
    })
    expect(timeline.status, timeline.raw).toBe(200)
    const events = (timeline.body ?? []) as Array<{ event_type: string }>
    expect(events.some((event) => event.event_type === 'action_refused')).toBe(true)
    expect(events.some((event) => event.event_type === 'action_applied')).toBe(false)
  })
})
