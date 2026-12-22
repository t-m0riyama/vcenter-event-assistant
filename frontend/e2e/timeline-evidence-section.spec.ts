import { expect, test, type Page } from './fixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'
import { INCIDENT_DETAIL, INCIDENT_ID } from '../src/test/incidentFixtures'

/**
 * タイムラインのスナップショットの一覧から、発火時の材料の区画を開いて読み直し、閉じる（Issue #577 の PR F2b-1）。
 * 材料の行は通知が実際に発火しないと作られないため、一覧・スナップショット・材料・インシデントの応答は差し替える。
 */
const view = VIEW_RESPONSE_EXAMPLE
const VC = '11111111-1111-4111-8111-111111111111'
const SNAP = '00000000-0000-4000-8000-0000000000ef'
const range = { from: view.from_utc, to: view.to_utc }
const item = {
  snapshot_id: SNAP, ...range, timestamp_utc: view.to_utc, created_at: view.to_utc, operator_note: 'CPU 高負荷の発火',
  snapshot_kind: 'auto', build_request_payload: range, view_request: { ...range, vcenter_id: VC }, has_result: false,
  capture_status: 'complete', capture_error: null, evidence_saved: true, linkable: true,
}
const TASKS = 105

async function routeEvidence(page: Page, evidenceCalls: string[]) {
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: view }))
  await page.route('**/api/incident-timeline/snapshots/manual?*', (route) => route.fulfill({ json: { items: [item], total: 1, limit: 20, offset: 0 } }))
  await page.route(`**/api/incident-timeline/snapshots/manual/${SNAP}`, (route) => route.fulfill({ json: { ...item, result: null } }))
  await page.route(`**/api/incident-timeline/snapshots/manual/${SNAP}/evidence?*`, (route) => {
    evidenceCalls.push(new URL(route.request().url()).searchParams.get('time_zone') ?? '')
    return route.fulfill({ json: {
      snapshot_id: SNAP, capture_status: 'complete', capture_error: null, fired_at: view.to_utc, captured_at: view.to_utc,
      timeline_collected: true, narrowed: false, has_result: false, has_material: true,
      lines: ['- 材料の状態: 材料とタイムラインを集めました。'],
      running_tasks: { status: 'collected', as_of: view.to_utc, data: { vcenter: {}, items: Array.from({ length: TASKS }, (_, index) => (
        { operation: 'VirtualMachine.migrate', state: 'running', entity_moid: `vm-${index}`, entity_type: 'VirtualMachine', entity_name: `guest-${index}`, started_at: view.from_utc, progress: 30 }
      )) } },
      entity_states: null,
    } })
  })
  // インシデントの詳細の「紐付いたスナップショット」から同じスナップショットを開く経路
  const detail = { ...INCIDENT_DETAIL, snapshots: [{ id: 1, snapshot_id: SNAP, operator_note: item.operator_note, snapshot_kind: 'auto', from_time: range.from, to_time: range.to, created_at: view.to_utc, has_result: false }] }
  await page.route(/\/api\/incidents(\/|\?|$)/, (route) => {
    const { pathname } = new URL(route.request().url())
    if (pathname === '/api/incidents') return route.fulfill({ json: { items: [{ ...detail, event_count: 1, alert_count: 1, snapshot_count: 1, log_count: 0 }], total: 1 } })
    if (pathname === `/api/incidents/${INCIDENT_ID}`) return route.fulfill({ json: detail })
    if (pathname.endsWith('/procedures')) return route.fulfill({ json: [] })
    return route.fulfill({ json: { items: [], total: 0 } })
  })
}

test('スナップショットの一覧から材料の区画を開き、読み直して、閉じると行へ戻る。インシデントから開き直すとまた出る', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 900 })
  const evidenceCalls: string[] = []
  await routeEvidence(page, evidenceCalls)

  await page.goto('/#/timeline')
  await page.getByRole('button', { name: 'スナップショット', exact: true }).click()
  await expect(page.getByText('収集は終わりました', { exact: true })).toBeVisible()
  const row = page.getByRole('button', { name: 'CPU 高負荷の発火', exact: true })
  await row.click()

  const evidence = page.getByRole('region', { name: '発火時の材料（CPU 高負荷の発火）' })
  await expect(evidence.getByRole('listitem').first()).toHaveText('材料の状態: 材料とタイムラインを集めました。')
  const tasks = evidence.getByRole('table', { name: /^発火時の実行中のタスク（\d{4}\/\d\d\/\d\d \d\d:\d\d:\d\d [+-]\d\d:\d\d の値。今の値ではありません）$/ })
  await expect(tasks).toContainText('guest-0 (VirtualMachine, vm-0)')
  expect(evidenceCalls.every((zone) => zone !== '')).toBe(true)
  // 一覧の行から開いたときは、区画へは移らず、読み込みの知らせへフォーカスを移す（インシデントから開いたときと同じ）
  const notice = page.getByRole('note', { name: '読み込みの注記' })
  await expect(notice).toBeFocused()
  await expect(evidence.locator(':focus')).toHaveCount(0)

  // 「読み直す」をキーボードで押すと読み直し、フォーカスは同じボタンに残る
  const before = evidenceCalls.length
  const reload = evidence.getByRole('button', { name: '読み直す' })
  await reload.focus()
  await page.keyboard.press('Enter')
  await expect.poll(() => evidenceCalls.length).toBe(before + 1)
  await expect(evidence.getByRole('listitem').first()).toBeVisible()
  await expect(reload).toBeFocused()

  // 「ほか N 件を表示」を押すと、新しく出た最初の行へフォーカスが移る
  const more = evidence.getByRole('button', { name: 'ほか 5 件を表示' })
  await more.focus()
  await page.keyboard.press('Enter')
  await expect(tasks.getByRole('row').nth(101)).toBeFocused()
  await expect(tasks.getByRole('row').nth(101)).toContainText('guest-100')

  await evidence.getByRole('button', { name: '閉じる' }).click()
  await expect(evidence).toHaveCount(0)
  await expect(row).toBeFocused()

  // 閉じた後、インシデントの「タイムラインで開く」から同じスナップショットを開くと、区画がまた出る
  await page.evaluate((id) => { window.location.hash = `#/incidents/${id}` }, INCIDENT_ID)
  await page.getByRole('button', { name: 'タイムラインで開く' }).first().click()
  await expect(evidence.getByRole('listitem').first()).toBeVisible()
  await expect(notice).toBeFocused()
})

test('集めている途中の材料を開き、収集が終わってから区画を閉じずに同じ行を押し直すと、今の材料を読み直す', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 900 })
  await routeEvidence(page, [])
  // 後から足した差し替えが先に効く。一覧の行は集めている途中のまま、材料の応答だけを途中で変える
  const partial = { ...item, capture_status: 'partial' }
  await page.route('**/api/incident-timeline/snapshots/manual?*', (route) => route.fulfill({ json: { items: [partial], total: 1, limit: 20, offset: 0 } }))
  let status = 'partial'
  let calls = 0
  await page.route(`**/api/incident-timeline/snapshots/manual/${SNAP}/evidence?*`, (route) => {
    calls += 1
    return route.fulfill({ json: {
      snapshot_id: SNAP, capture_status: status, capture_error: null, fired_at: view.to_utc, captured_at: view.to_utc,
      has_material: true, lines: [status === 'partial' ? '- 材料の状態: まだ集めています。' : '- 材料の状態: 材料とタイムラインを集めました。'],
      running_tasks: null, entity_states: null,
    } })
  })

  await page.goto('/#/timeline')
  await page.getByRole('button', { name: 'スナップショット', exact: true }).click()
  const row = page.getByRole('button', { name: 'CPU 高負荷の発火', exact: true })
  await row.click()
  const evidence = page.getByRole('region', { name: '発火時の材料（CPU 高負荷の発火）' })
  await expect(evidence.getByRole('listitem').first()).toHaveText('材料の状態: まだ集めています。')
  expect(calls).toBe(1)

  status = 'complete'
  await row.click()
  await expect(evidence.getByRole('listitem').first()).toHaveText('材料の状態: 材料とタイムラインを集めました。')
  expect(calls).toBe(2)
})

test('通知履歴の「発火時の材料」から区画へ移り、「通知履歴に戻る」で同じ行のボタンへ戻る', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 900 })
  await routeEvidence(page, [])
  const alert = (id: number, reason: string | null) => ({
    id, rule_id: 1, rule_name: 'CPU 高負荷', rule_type: 'metric_threshold', alert_level: 'warning', state: 'firing',
    context_key: `host-${id}`, entity_name: `esxi-${id}`, vcenter_id: VC, notified_at: view.to_utc, occurred_at: view.to_utc,
    channel: 'email', success: true, error_message: null, delivery_status: 'succeeded', attempt_count: 1,
    last_attempt_at: null, next_attempt_at: null, can_resolve: false,
    evidence_snapshot_id: SNAP, evidence_status: reason ? 'partial' : 'complete', evidence_reason: reason,
    evidence_saved: true, evidence_linkable: true,
  })
  // 戻る行が画面の下の方に来るよう、行を並べる
  const items = Array.from({ length: 30 }, (_, index) => alert(index + 1, index === 28 ? 'vCenter に接続できません' : null))
  await page.route('**/api/alerts/history?*', (route) => route.fulfill({ json: { items, total: items.length } }))

  await page.goto('/#/alerts')
  const retrying = page.getByRole('button', { name: /^発火時の材料.*esxi-29（/ })
  await expect(retrying).toHaveAccessibleDescription('前の試みの失敗: vCenter に接続できません（やり直しています）')
  const button = page.getByRole('button', { name: /^発火時の材料.*esxi-30（/ })
  await button.focus()
  await page.keyboard.press('Enter')

  const evidence = page.getByRole('region', { name: /^発火時の材料（/ })
  await expect(evidence.getByRole('listitem').first()).toHaveText('材料の状態: 材料とタイムラインを集めました。')
  // 読み込みの注記が後から出ても、上の欄が読み込まれても、見出しにフォーカスがあり、画面に見えている
  await expect(page.getByRole('note', { name: '読み込みの注記' })).toBeAttached()
  const heading = evidence.getByRole('heading')
  await expect(page.locator('.timeline-results')).toHaveAttribute('aria-busy', 'false')
  await expect(heading).toBeFocused()
  await expect(heading).toBeInViewport({ ratio: 1 })
  // 固定の調査の見出しの裏に隠れていない
  const bar = (await page.locator('.timeline-investigation-header').boundingBox())!
  await expect.poll(async () => (await heading.boundingBox())!.y).toBeGreaterThanOrEqual(bar.y + bar.height)
  // 見出しだけでなく、材料の最初の行と戻る操作も、何も操作しなくても見えている
  await expect(evidence.getByRole('listitem').first()).toBeInViewport({ ratio: 1 })
  await expect(evidence.getByRole('button', { name: '通知履歴に戻る' })).toBeInViewport({ ratio: 1 })

  await evidence.getByRole('button', { name: '通知履歴に戻る' }).click()
  await expect(page).toHaveURL(/#\/alerts$/)
  await expect(button).toBeFocused()
  await expect(button).toBeInViewport({ ratio: 1 })
})
