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
import {
  createAlert,
  pointAlertSubjectAt,
  updateAlertLive,
} from './support/fixtureBridge'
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
    body: {
      assigned_to_id: socAnalystId,
      notes: 'E2E-12',
      expected_assigned_to_id: null,
    },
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
  summary: string,
  reasoning: string,
  noActionRationale: string,
) {
  await page.getByRole('button', { name: 'Bắt đầu điều tra' }).click()
  await expect(page.getByLabel('Tóm tắt điều tra')).toBeVisible({ timeout: 15_000 })
  await page.getByLabel('Tóm tắt điều tra').fill(summary)
  await page.getByLabel('Lập luận').fill(reasoning)
  await page
    .getByLabel('Lý do không hành động (nếu không có hành động bảo vệ)')
    .fill(noActionRationale)
  await page.getByRole('button', { name: 'Gửi Manager xem xét' }).click()
  await expect(page.getByText('Chờ xem xét').first()).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText(new RegExp(`Vòng điều tra #${round} đã gửi`))).toBeVisible({
    timeout: 15_000,
  })
}

interface InvestigationDto {
  id: string
  round_number: number
  summary: string
  reasoning: string
  proposed_conclusion: string
  evidence_snapshot: {
    risk_level?: string
    detection_reason?: string
    investigation_round?: number
  } | null
}

interface ReviewDto {
  id: string
  investigation_id: string
  decision: string
  approved_conclusion: string | null
  review_comment: string | null
}

test.describe('E2E-12 — M16 governance', () => {
  test('the Manager alone decides; the SOC never can; reinvestigation keeps round 1', async ({
    browser,
    baseURL,
    manifest,
  }) => {
    const alert = await createAlert(ALERT_KEY, 'critical', 'open')
    const analystToken = await prepareOwnedAlert(manifest, alert.alert_id)
    const managerSession = await apiLogin(
      manifest.core.users.manager.username,
      passwordOf('manager'),
    )
    const managerToken = managerSession.accessToken

    // Verify the two actors are distinct accounts with distinct roles.
    const socMe = await apiRequest('/auth/me', { token: analystToken })
    const mgrMe = await apiRequest('/auth/me', { token: managerToken })
    expect(socMe.status).toBe(200)
    expect(mgrMe.status).toBe(200)
    expect((socMe.body as { id?: string }).id).not.toBe(
      (mgrMe.body as { id?: string }).id,
    )

    const socContext = await browser.newContext({ baseURL })
    const managerContext = await browser.newContext({ baseURL })
    try {
      const socPage = await socContext.newPage()
      const managerPage = await managerContext.newPage()

      // --- Round 1: SOC submits in its own BrowserContext ------------------
      await loginAndWait(socPage, manifest, 'analyst')
      await navigateTo(socPage, '/alerts')
      await openAlertDetail(socPage, alert.alert_id, `(${ALERT_KEY})`)
      const round1Summary = 'E2E-12 round 1: đăng nhập bất thường ban đầu'
      const round1Reasoning = 'E2E-12 round 1: IP lạ và thiết bị chưa đăng ký.'
      await submitRound(
        socPage,
        1,
        round1Summary,
        round1Reasoning,
        'E2E-12 round 1: chưa thực hiện hành động bảo vệ nào.',
      )

      // The round is frozen and the SOC has no decision control.
      await expect(socPage.getByLabel('Tóm tắt điều tra')).toHaveCount(0)
      await expect(socPage.getByRole('button', { name: 'Phê duyệt kết luận' }))
        .toHaveCount(0)

      // The backend refuses the SOC's decision, even with a valid token.
      const invAfterR1 = await apiRequest(`/alerts/${alert.alert_id}/investigations`, {
        token: analystToken,
      })
      expect(invAfterR1.status, invAfterR1.raw).toBe(200)
      const r1Rows = (invAfterR1.body ?? []) as InvestigationDto[]
      expect(r1Rows).toHaveLength(1)
      const round1Id = r1Rows[0].id
      expect(r1Rows[0].round_number).toBe(1)
      expect(r1Rows[0].evidence_snapshot?.risk_level).toBe('critical')
      expect(r1Rows[0].evidence_snapshot?.investigation_round).toBe(1)
      const r1SnapshotReason = r1Rows[0].evidence_snapshot?.detection_reason

      const socDecision = await apiRequest(`/alerts/${alert.alert_id}/approve`, {
        method: 'POST',
        token: analystToken,
        body: { investigation_id: round1Id },
      })
      expect(socDecision.status, socDecision.raw).toBe(403)

      // --- Manager (independent BrowserContext) requests reinvestigation ---
      await loginAndWait(managerPage, manifest, 'manager')
      await navigateTo(managerPage, '/alerts')
      await openAlertDetail(managerPage, alert.alert_id, `(${ALERT_KEY})`)
      await expect(managerPage.getByRole('heading', { name: 'Manager xem xét' }))
        .toBeVisible({ timeout: 15_000 })
      await managerPage.getByLabel('Yêu cầu điều tra lại').fill('E2E-12: làm rõ nguồn IP.')
      await managerPage.getByRole('button', { name: 'Yêu cầu điều tra lại' }).click()
      await expect(managerPage.getByText('Điều tra lại').first()).toBeVisible({ timeout: 15_000 })

      // Mutate LIVE alert data between round 1 and round 2 to prove snapshots
      // stay frozen per round while round 2 captures the new live values.
      const updatedReason = `m13-e2e-fixture: updated live reason (${ALERT_KEY})`
      await updateAlertLive(ALERT_KEY, 'high', updatedReason)

      // --- Round 2: SOC submits DIFFERENT content in its own context -------
      await socPage.reload()
      await expect(socPage.getByRole('button', { name: 'Bắt đầu điều tra' })).toBeVisible({
        timeout: 15_000,
      })
      const round2Summary = 'E2E-12 round 2: đã xác minh nguồn IP là tấn công'
      const round2Reasoning = 'E2E-12 round 2: đối chiếu nhật ký firewall sau mở lại.'
      await submitRound(
        socPage,
        2,
        round2Summary,
        round2Reasoning,
        'E2E-12 round 2: đã ghi nhận đầy đủ bằng chứng bổ sung.',
      )

      // --- Manager approves round 2 in its own context ---------------------
      await managerPage.reload()
      await expect(managerPage.getByRole('heading', { name: 'Manager xem xét' }))
        .toBeVisible({ timeout: 15_000 })
      await expect(managerPage.getByText(/Vòng điều tra #2/)).toBeVisible({ timeout: 15_000 })
      await managerPage.getByRole('button', { name: 'Phê duyệt kết luận' }).click()
      await expect(managerPage.getByText(/Đã duyệt|Đã đóng|Đã xử lý/i).first()).toBeVisible({
        timeout: 15_000,
      })

      // --- Server truth: 2 distinct immutable rounds, 2 linked reviews -----
      const alertState = await apiRequest(`/alerts/${alert.alert_id}`, {
        token: managerToken,
      })
      expect(alertState.status, alertState.raw).toBe(200)
      const finalAlert = alertState.body as { status?: string; resolution?: string }
      expect(finalAlert.status).toBe('resolved')
      expect(finalAlert.resolution).toBe('confirmed_attack')

      const allInvestigations = await apiRequest(`/alerts/${alert.alert_id}/investigations`, {
        token: managerToken,
      })
      expect(allInvestigations.status, allInvestigations.raw).toBe(200)
      const rounds = (allInvestigations.body ?? []) as InvestigationDto[]
      expect(rounds).toHaveLength(2)
      expect(rounds[0].id).toBe(round1Id)
      expect(rounds[1].id).not.toBe(round1Id)
      expect(rounds[0].round_number).toBe(1)
      expect(rounds[1].round_number).toBe(2)
      expect(rounds[0].summary).toBe(round1Summary)
      expect(rounds[0].reasoning).toBe(round1Reasoning)
      expect(rounds[1].summary).toBe(round2Summary)
      expect(rounds[1].reasoning).toBe(round2Reasoning)
      // Round 1 snapshot did NOT change when live alert changed; round 2 captured new live values.
      expect(rounds[0].evidence_snapshot?.risk_level).toBe('critical')
      expect(rounds[0].evidence_snapshot?.detection_reason).toBe(r1SnapshotReason)
      expect(rounds[0].evidence_snapshot?.investigation_round).toBe(1)
      expect(rounds[1].evidence_snapshot?.risk_level).toBe('high')
      expect(rounds[1].evidence_snapshot?.detection_reason).toBe(updatedReason)
      expect(rounds[1].evidence_snapshot?.investigation_round).toBe(2)

      const reviews = await apiRequest(`/alerts/${alert.alert_id}/reviews`, {
        token: managerToken,
      })
      expect(reviews.status, reviews.raw).toBe(200)
      const reviewRows = (reviews.body ?? []) as ReviewDto[]
      expect(reviewRows).toHaveLength(2)
      const r1Review = reviewRows.find((r) => r.investigation_id === rounds[0].id)
      const r2Review = reviewRows.find((r) => r.investigation_id === rounds[1].id)
      expect(r1Review?.decision).toBe('request_reinvestigation')
      expect(r1Review?.review_comment).toBe('E2E-12: làm rõ nguồn IP.')
      expect(r2Review?.decision).toBe('approved')
      expect(r2Review?.approved_conclusion).toBe('confirmed_attack')
    } finally {
      await managerContext.close()
      await socContext.close()
    }
  })

  test('a LOCK_USER against the last SECURITY_ADMIN is refused with the D11 reason', async ({
    page,
    manifest,
  }) => {
    const adminId = manifest.core.users.admin.id
    const adminUsername = manifest.core.users.admin.username
    const alert = await createAlert('e2e-12-d11', 'critical', 'open')
    await pointAlertSubjectAt(alert.login_attempt_id, adminId, 'e2e-12-d11', adminUsername)
    const analystToken = await prepareOwnedAlert(manifest, alert.alert_id)

    // Verify alert subject really points at the SECURITY_ADMIN login_attempt.
    const evidenceBefore = await apiRequest(`/alerts/${alert.alert_id}/evidence`, {
      token: analystToken,
    })
    expect(evidenceBefore.status, evidenceBefore.raw).toBe(200)
    const loginAttempt = (evidenceBefore.body as {
      login_attempt?: { id?: string; user_id?: string }
    }).login_attempt
    expect(loginAttempt?.id).toBe(alert.login_attempt_id)
    expect(loginAttempt?.user_id).toBe(adminId)

    // Snapshot timeline IDs BEFORE the action so we prove NEW events exist.
    const timelineBeforeRes = await apiRequest(`/alerts/${alert.alert_id}/timeline`, {
      token: analystToken,
    })
    expect(timelineBeforeRes.status, timelineBeforeRes.raw).toBe(200)
    const beforeIds = new Set(
      ((timelineBeforeRes.body ?? []) as Array<{ id: string }>).map((e) => e.id),
    )

    await loginAndWait(page, manifest, 'analyst')
    await navigateTo(page, '/alerts')
    await openAlertDetail(page, alert.alert_id, '(e2e-12-d11)')

    await page.getByRole('button', { name: 'Hành động bảo vệ' }).click()
    const actionDialog = page.getByRole('dialog')
    await expect(actionDialog).toBeVisible({ timeout: 15_000 })
    await actionDialog.locator('#alert-action').selectOption('LOCK_USER')
    await actionDialog.locator('#alert-action-reason').fill('E2E-12: D11 probe')

    const responsePromise = page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' &&
        res.url().includes(`/api/v1/alerts/${alert.alert_id}/actions`),
    )
    await actionDialog.getByRole('button', { name: 'Chạy hành động' }).click()
    const actionResp = await responsePromise
    const sentPayload = JSON.parse(actionResp.request().postData() || '{}') as {
      action?: string
    }
    expect(sentPayload.action).toBe('LOCK_USER')
    expect(actionResp.status()).toBe(409)
    expect(actionResp.headers()['x-sentinel-operation-state']).toBe('refused')
    expect(actionResp.headers()['x-sentinel-refusal-reason']).toBe('LAST_ACTIVE_ADMIN')

    // Scoped locator matches only the alert notice, never unrelated text.
    const notice = page.getByRole('alert').filter({ hasText: 'HÀNH ĐỘNG BỊ TỪ CHỐI' })
    await expect(notice).toBeVisible({ timeout: 15_000 })
    await expect(notice).toContainText('LAST_ACTIVE_ADMIN')
    await expect(page.getByText('HÀNH ĐỘNG ĐÃ ĐƯỢC ÁP DỤNG')).toHaveCount(0)

    // Verify the SECURITY_ADMIN remains active on Core.
    const adminSession = await apiLogin(adminUsername, passwordOf('admin'))
    const adminMe = await apiRequest('/auth/me', { token: adminSession.accessToken })
    expect(adminMe.status, adminMe.raw).toBe(200)
    expect((adminMe.body as { status?: string }).status).toBe('active')

    // Verify NEW action_refused event and NO NEW action_applied event.
    const timelineAfterRes = await apiRequest(`/alerts/${alert.alert_id}/timeline`, {
      token: analystToken,
    })
    expect(timelineAfterRes.status, timelineAfterRes.raw).toBe(200)
    const newEvents = (
      (timelineAfterRes.body ?? []) as Array<{ id: string; event_type: string }>
    ).filter((e) => !beforeIds.has(e.id))
    expect(newEvents.some((e) => e.event_type === 'action_refused')).toBe(true)
    expect(newEvents.some((e) => e.event_type === 'action_applied')).toBe(false)
  })
})
