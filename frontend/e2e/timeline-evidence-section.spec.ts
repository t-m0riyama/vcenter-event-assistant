import { expect, test } from './fixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/**
 * タイムラインのスナップショットの一覧から、発火時の材料の区画を開いて読み直し、閉じる（Issue #577 の PR F2b-1）。
 * 材料の行は通知が実際に発火しないと作られないため、一覧・スナップショット・材料の応答は差し替える。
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

test('スナップショットの一覧から材料の区画を開き、読み直して、閉じると行へ戻る', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 900 })
  const evidenceCalls: string[] = []
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: view }))
  await page.route('**/api/incident-timeline/snapshots/manual?*', (route) => route.fulfill({ json: { items: [item], total: 1, limit: 20, offset: 0 } }))
  await page.route(`**/api/incident-timeline/snapshots/manual/${SNAP}`, (route) => route.fulfill({ json: { ...item, result: null } }))
  await page.route(`**/api/incident-timeline/snapshots/manual/${SNAP}/evidence?*`, (route) => {
    evidenceCalls.push(new URL(route.request().url()).searchParams.get('time_zone') ?? '')
    return route.fulfill({ json: {
      snapshot_id: SNAP, capture_status: 'complete', capture_error: null, fired_at: view.to_utc, captured_at: view.to_utc,
      timeline_collected: true, narrowed: false, has_result: false, has_material: true,
      lines: ['- 材料の状態: 材料とタイムラインを集めました。'],
      running_tasks: { status: 'collected', as_of: view.to_utc, data: { vcenter: {}, items: [
        { operation: 'VirtualMachine.migrate', state: 'running', entity_moid: 'vm-1', entity_type: 'VirtualMachine', entity_name: 'guest-evidence', started_at: view.from_utc, progress: 30 },
      ] } },
      entity_states: null,
    } })
  })

  await page.goto('/#/timeline')
  await page.getByRole('button', { name: 'スナップショット', exact: true }).click()
  await expect(page.getByText('収集は終わりました', { exact: true })).toBeVisible()
  const row = page.getByRole('button', { name: 'CPU 高負荷の発火', exact: true })
  await row.click()

  const evidence = page.getByRole('region', { name: '発火時の材料（CPU 高負荷の発火）' })
  await expect(evidence.getByRole('listitem').first()).toHaveText('材料の状態: 材料とタイムラインを集めました。')
  await expect(evidence.getByRole('table', { name: /^発火時の実行中のタスク（\d{4}\/\d\d\/\d\d \d\d:\d\d:\d\d [+-]\d\d:\d\d の値。今の値ではありません）$/ }))
    .toContainText('guest-evidence (VirtualMachine, vm-1)')
  expect(evidenceCalls.every((zone) => zone !== '')).toBe(true)
  // 一覧の行を押したときは、区画へフォーカスを移さない（保存結果の知らせへ移る今までの動きのまま）
  await expect(evidence.locator(':focus')).toHaveCount(0)

  const before = evidenceCalls.length
  await evidence.getByRole('button', { name: '読み直す' }).click()
  await expect.poll(() => evidenceCalls.length).toBe(before + 1)

  await evidence.getByRole('button', { name: '閉じる' }).click()
  await expect(evidence).toHaveCount(0)
  await expect(row).toBeFocused()
})
