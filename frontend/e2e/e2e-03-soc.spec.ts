/**
 * E2E-03 — the SOC_ANALYST journey (M16 governed closure).
 *
 * Alert Queue → filter → Alert Detail → Evidence → Timeline →
 * Acknowledge → start investigation → submit for Manager review.
 *
 * ---------------------------------------------------------------------------
 * WHY THE TEST WORKS ON ITS OWN ALERT
 * ---------------------------------------------------------------------------
 *
 * The alert lifecycle is GOVERNED: a submitted investigation is frozen and
 * an alert is closed only by an independent Manager.  A test that drove a
 * SEEDED alert to its end would work exactly once, and the second run of
 * the suite would fail on a state it did not create.
 *
 * The test therefore works on an alert IT owns: `scripts/e2e_fixtures.py`
 * writes it into the demo detection database with a deterministic id, and
 * the row is re-armed to `open` BEFORE the test runs.  The seeded
 * fixtures are never touched, so a defect in the cleanup of the seeded
 * data would still be visible — which is the point of not resetting the
 * stack between tests.
 *
 * The alert is created with a REAL subject (`demo_user`), so the
 * investigation the analyst performs is on a genuine row with genuine
 * evidence.
 */

import { expect, test } from './support/fixtures'
import { loginAndWait, passwordOf } from './support/login'
import { navigateTo, openAlertDetail } from './support/navigation'
import { createAlert } from './support/fixtureBridge'
import { apiLogin, apiRequest } from './support/api'

/** The key of the alert this scenario owns. */
const ALERT_KEY = 'e2e-03-soc'

test.describe('E2E-03 — SOC_ANALYST', () => {
  test('filters the queue, investigates an alert, acknowledges it and submits it for review', async ({
    page,
    manifest,
  }) => {
    // The alert this scenario owns, re-armed to `open`.
    const alert = await createAlert(ALERT_KEY, 'critical', 'open')

    await loginAndWait(page, manifest, 'analyst')

    // --- the queue ------------------------------------------------------
    await navigateTo(page, '/alerts')
    await expect(page.getByRole('heading', { name: 'Hàng đợi cảnh báo' })).toBeVisible()

    // The queue really carries the seeded alerts.
    await expect(page.getByText('Danh sách cảnh báo an ninh')).toBeVisible()
    await expect(page.locator('table tbody tr').first()).toBeVisible({ timeout: 15_000 })

    // --- the filter -----------------------------------------------------
    //
    // The URL is the state of the queue, so a filter is checked by the
    // URL AND by the request the backend answered.
    //
    // The request is captured BEFORE the filter is applied: the listener
    // has to be in place before the request goes out, or the test would
    // wait for a request that already happened.
    const filteredRequest = page.waitForRequest(
      (request) =>
        request.url().includes('/api/v1/alerts') &&
        request.url().includes('status=open') &&
        request.url().includes('risk_level=critical'),
      { timeout: 20_000 },
    )

    await page.locator('#alert-filter-status').selectOption('open')
    await expect(page).toHaveURL(/status=open/, { timeout: 15_000 })

    // The risk filter narrows the result further, and it too lands in
    // the URL.
    await page.locator('#alert-filter-risk').selectOption('critical')
    await expect(page).toHaveURL(/risk_level=critical/, { timeout: 15_000 })

    // The filter really reached the BACKEND.
    const listRequest = await filteredRequest
    expect(listRequest.url()).toContain('status=open')
    expect(listRequest.url()).toContain('risk_level=critical')

    /**
     * Wait for the filtered table.
     *
     * A filter change replaces the query key, and TanStack Query reports
     * the new key as PENDING until it answers.  The screen therefore
     * renders NO table at all for a moment.  Counting the rows
     * immediately would read zero — not because the filter matched
     * nothing, but because the table was not on the screen yet.
     */
    const rows = page.locator('table tbody tr')
    await expect(rows.first()).toBeVisible({ timeout: 15_000 })

    const rowCount = await rows.count()
    expect(rowCount).toBeGreaterThan(0)

    // Every row the backend returned really is a CRITICAL, OPEN alert.
    //
    // The badges are checked INSIDE the row: the filter dropdowns carry
    // options with the very same labels ("Mở", "Nghiêm trọng"), and a
    // page-wide check would match those instead of the rows.
    for (let index = 0; index < rowCount; index += 1) {
      const row = rows.nth(index)
      await expect(row.getByText('Nghiêm trọng')).toBeVisible()
      await expect(row.getByText('Mở', { exact: true })).toBeVisible()
    }

    // --- the alert detail -----------------------------------------------
    //
    // The alert under investigation is the one this scenario owns.  The
    // row is a control rather than a link: the table renders the rows
    // as clickable `<tr role="button">` elements.
    //
    // The lookup walks the pages of the queue, because the demo stack
    // keeps producing alerts of its own and the fixture can therefore
    // sit on a later page than the first one.
    await openAlertDetail(page, alert.alert_id, '(e2e-03-soc)')

    await expect(page.getByRole('heading', { name: 'Chi tiết cảnh báo' })).toBeVisible()

    // --- the evidence ----------------------------------------------------
    await expect(page.locator('#alert-evidence-heading')).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Bằng chứng' })).toBeVisible()

    // The evidence really loaded from the backend.
    //
    // `.first()` matters: React's StrictMode renders the tree twice in
    // development, so the same label can appear twice in the DOM.  A
    // strict locator would fail on the ambiguity — and the ambiguity
    // says nothing about the behaviour under test.
    await expect(page.getByText('Mã lần đăng nhập').first()).toBeVisible({
      timeout: 15_000,
    })

    // --- the timeline ----------------------------------------------------
    await expect(page.locator('#alert-timeline-heading')).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Dòng thời gian' })).toBeVisible()

    // --- the acknowledge -------------------------------------------------
    const acknowledge = page.getByRole('button', { name: 'Xác nhận cảnh báo' })
    await expect(acknowledge).toBeEnabled()

    await acknowledge.click()

    // The alert is now acknowledged: the status badge on the page says
    // so.  The backend answers 409 for a second acknowledge, which is
    // why the button is disabled afterwards.
    await expect(page.getByText('Đã xác nhận').first()).toBeVisible({ timeout: 15_000 })
    await expect(acknowledge).toBeDisabled({ timeout: 15_000 })

    // --- the investigation (M16) ----------------------------------------
    //
    // The SOC no longer closes an alert.  It starts an investigation, and
    // the submitted round waits for an independent Manager.
    //
    // M16 rule: the ASSIGNED analyst owns the investigation.  The queue
    // fixture is created unassigned, so the scenario assigns it first.
    //
    // The assignment goes through the API with the ANALYST's own token:
    // the target is the analyst's `soc_analysts.id`, which is NOT a
    // `users.id` and is therefore read from the seeded manifest.  The
    // UI's "Giao cho analyst" control is then verified to be present, so
    // the screen is still checked.
    const analystSession = await apiLogin(
      manifest.core.users.analyst.username,
      passwordOf('analyst'),
    )
    const analystUsername = manifest.core.users.analyst.username
    const socAnalystId = manifest.detection.analysts.find(
      (entry) => entry.username === analystUsername,
    )?.id
    expect(socAnalystId).toBeTruthy()
    const assignment = await apiRequest(`/alerts/${alert.alert_id}/assign`, {
      method: 'POST',
      token: analystSession.accessToken,
      body: {
        assigned_to_id: socAnalystId,
        notes: 'E2E-03: the analyst owns the investigation.',
      },
    })
    expect(assignment.status).toBe(200)
    await expect(
      page.getByRole('button', { name: 'Giao cho analyst' }),
    ).toBeVisible()

    await page.getByRole('button', { name: 'Bắt đầu điều tra' }).click()

    await expect(
      page.getByLabel('Tóm tắt điều tra'),
    ).toBeVisible({ timeout: 15_000 })
    await page.getByLabel('Tóm tắt điều tra').fill('Đăng nhập bất thường từ IP lạ')
    await page
      .getByLabel('Lập luận')
      .fill('Thiết bị không đăng ký và vị trí không khớp với lịch sử.')
    // No protective action was performed in this scenario, so the backend
    // requires the no-action rationale before it accepts the round.
    await page
      .getByLabel('Lý do không hành động (nếu không có hành động bảo vệ)')
      .fill('Chưa thực hiện hành động bảo vệ nào: cảnh báo mới ở mức điều tra.')

    await page.getByRole('button', { name: 'Gửi Manager xem xét' }).click()

    // The alert is now pending review, and the round is FROZEN read-only.
    await expect(page.getByText('Chờ xem xét').first()).toBeVisible({
      timeout: 15_000,
    })
    await expect(page.getByText(/Vòng điều tra #1 đã gửi/)).toBeVisible({
      timeout: 15_000,
    })
    await expect(page.getByLabel('Tóm tắt điều tra')).toHaveCount(0)

    // Every SOC mutation control is disabled or gone once the round is
    // submitted: no reassignment, no second submission.
    await expect(
      page.getByRole('button', { name: 'Giao cho analyst' }),
    ).toBeDisabled()
  })
})
