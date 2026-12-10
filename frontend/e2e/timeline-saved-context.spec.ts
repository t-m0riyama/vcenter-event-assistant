import { expect, test } from './fixtures'
import { incidentTimelineManualSnapshotDetailSchema } from '../src/api/schemas'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/**
 * 保存した結果の影響範囲・負荷の高い VM・期間のアラーム（Issue #578 の PR G2）。
 * 保存してから開き直すと、3 つの節を保存した値で出し、今の記録（別の値を返す）を引き直さない。応答は差し替える。
 */
const view = VIEW_RESPONSE_EXAMPLE
const start = Date.parse(view.from_utc)
const timestamp = (minute: number) => new Date(start + minute * 60_000).toISOString()
const VC = '11111111-1111-4111-8111-111111111111'
const HOST = { moid: 'host-1', entity_type: 'HostSystem', name: 'esx-saved.example.invalid' }
const SNAPSHOT_ID = '00000000-0000-4000-8000-0000000000cc'
const NOTE = '保存した 3 つの節'

const impactOf = (name: string) => ({
  target: HOST, at: timestamp(30), status: 'ok', recorded_since: timestamp(-600), last_success_at: timestamp(50),
  observed_before: null, observed_after: null,
  groups: [{ relation: 'vms', items: [{ moid: 'vm-1', entity_type: 'VirtualMachine', name, removed: false }], total: 1 }],
  changes: { items: [], total: 0 },
})
const topVmsOf = (name: string) => ({
  host_moid: HOST.moid, is_host: true,
  host_peaks: [{ metric_key: 'host.cpu.usage_pct', peak_value: 91, peak_at_utc: timestamp(20) }],
  metrics: [{ metric_key: 'vm.cpu.usage_pct', vms: [{ vm_moid: 'vm-1', name, peak_value: 88, peak_at_utc: timestamp(20), points: 3 }] }],
})
const interval = (name: string) => ({
  id: `iv-${name}`, vcenter_id: VC, vcenter_name: 'vc-main', alarm_key: 'k', alarm_name: name, alarm_moid: 'alarm-1',
  entity_name: HOST.name, entity_moid: HOST.moid, entity_type: 'HostSystem',
  triggered_at: timestamp(10), last_triggered_at: timestamp(10), first_seen_at: timestamp(10), last_seen_at: timestamp(20),
  ended_at: null, end_reason: null, gap_count: 0, max_severity: 'red', last_severity: 'red', acknowledged: false, state: 'open',
})

test('保存してから開き直すと、影響範囲・負荷の高い VM・期間のアラームを保存した値で出し、今の記録を引き直さない', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 900 })
  const range = { from: view.from_utc, to: view.to_utc }
  const viewRequest = { ...range, vcenter_id: VC, entity_moid: HOST.moid }
  const detail = {
    snapshot_id: SNAPSHOT_ID, ...range, timestamp_utc: view.to_utc, operator_note: NOTE,
    build_request_payload: range, view_request: viewRequest, has_result: true,
    result: {
      ...view,
      impact: impactOf('guest-saved'), top_vms: topVmsOf('guest-saved'), omitted_sections: [],
      alarm_intervals: { items: [interval('保存したアラーム')], total: 4, truncated: true, observations: [{ vcenter_id: VC, vcenter_name: 'vc-main', status: 'ready' }] },
    },
  }
  // 詳細のスキーマは読めない結果を null にするため、3 つの節まで読める形か確かめる。
  expect(incidentTimelineManualSnapshotDetailSchema.parse(detail).result).toMatchObject({ omitted_sections: [] })
  let saved = false
  const live: string[] = []
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: view }))
  // 今の記録は保存した値と違う名前で返す（混ざったら分かる）
  await page.route('**/api/inventory/impact?*', (route) => { live.push('impact'); return route.fulfill({ json: impactOf('guest-now') }) })
  await page.route('**/api/inventory/top-vms?*', (route) => { live.push('top-vms'); return route.fulfill({ json: topVmsOf('guest-now') }) })
  await page.route('**/api/alarms/history?*', (route) => {
    live.push('alarms')
    return route.fulfill({ json: { items: [interval('今のアラーム')], next_cursor: null, red_count: 1, yellow_count: 0 } })
  })
  await page.route('**/api/incident-timeline/snapshots/manual?*', (route) => route.fulfill({
    json: { items: saved ? [{ ...detail, result: undefined }] : [], total: saved ? 1 : 0, limit: 20, offset: 0 },
  }))
  await page.route('**/api/incident-timeline/snapshots/manual', (route) => {
    saved = true
    return route.fulfill({ status: 201, json: { snapshot_id: SNAPSHOT_ID, operator_note: NOTE, timestamp_utc: view.to_utc, build_request_payload: range } })
  })
  await page.route(`**/api/incident-timeline/snapshots/manual/${SNAPSHOT_ID}`, (route) => route.fulfill({ json: detail }))

  const params = new URLSearchParams({ ...range, vcenter_id: VC, entity_moid: HOST.moid })
  await page.goto(`/#/timeline?${params}`)
  // 今の表示は、今の記録から取る
  await expect(page.getByRole('region', { name: '影響範囲', exact: true }).getByRole('button', { name: 'guest-now で絞る' })).toBeVisible()

  const snapshots = page.getByRole('region', { name: 'スナップショット', exact: true })
  await snapshots.getByRole('button', { name: 'スナップショット', exact: true }).click()
  await snapshots.getByLabel('運用メモ（必須）').fill(NOTE)
  await snapshots.getByRole('button', { name: 'スナップショットを保存' }).click()
  await expect.poll(() => saved).toBe(true)
  await snapshots.getByRole('button', { name: NOTE, exact: true }).click()
  await expect(page.getByRole('note', { name: '保存結果を表示中' })).toBeVisible()
  live.length = 0

  const impact = page.getByRole('region', { name: '影響範囲', exact: true })
  await expect(impact.getByText('保存の時点の値です。時点は保存のときに決めたものです。')).toBeVisible()
  await expect(impact.getByRole('button', { name: 'guest-saved で絞る' })).toBeVisible()
  await expect(impact.getByText('guest-now')).toHaveCount(0)
  const topVms = page.getByRole('region', { name: '負荷の高い VM', exact: true })
  await expect(topVms.getByText(/guest-saved/)).toBeVisible()
  await expect(topVms.getByText(/guest-now/)).toHaveCount(0)
  // グラフの帯と件数も保存した区間から。上限で切れたことと、見出しの内訳が保存した分だけから数えたものと分かる
  await expect(page.getByRole('button', { name: '選択期間のアラームを見る（4 件）' })).toBeVisible()
  await expect(page.getByText('保存の時点の区間です（全 4 件のうち 1 件を保存しています）。')).toBeVisible()
  await page.getByText('保存の時点・警告 0 件（保存した 1 件から数えています。全 4 件）', { exact: true }).click()
  const alarms = page.getByRole('region', { name: '選択期間のアラーム', exact: true })
  await expect(alarms.getByText('保存したアラーム')).toBeVisible()
  await expect(alarms.getByText('今のアラーム')).toHaveCount(0)
  expect(live).toEqual([])
})
