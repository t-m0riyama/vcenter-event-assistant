import { expect, test } from './fixtures'
import { ALARM_CLUES, ALARM_ID, alarmInterval } from '../src/test/alarmCluesFixtures'
import { emptyViewResponse } from '../src/test/timelineViewFixtures'

/**
 * ログをどう絞ったか（応答の `log_scope`）で、「集計していない」の注記を出し分ける（Issue #569 の PR C2）。
 * 対応の表と収集の設定がそろった状態は E2E のサーバーで作れないので、`/view` の応答だけを差し替える。
 */
const VC = '44444444-4444-4444-8444-444444444444'
const HOSTS = [
  ['長い FQDN', 'esxi-prod-datacenter-east-rack42-node0017.management.infrastructure.example.invalid'],
  ['IPv6', '2001:0db8:85a3:0000:0000:8a2e:0370:7334'],
] as const

for (const [label, host] of HOSTS) {
  test(`同名の対応を使えないとき（none）は未集計の理由を出し、対応で絞れた（linked）結果に替わると消す（${label}）`, async ({ page }) => {
    let scope = 'none'
    await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: emptyViewResponse({ log_scope: scope }) }))
    const params = new URLSearchParams({
      from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z', vcenter_id: VC, entity_moid: 'host-1', entity: host,
    })
    await page.goto(`/#/timeline?${params}`)
    const overview = page.getByRole('region', { name: '件数の推移' })
    const note = overview.getByText(/^対象名と同じ表記のログには、.*管理者がログのホストの対応を確かめ直してください。$/)
    const status = page.getByRole('status', { name: 'タイムラインの読み込み' })
    const items = page.getByRole('region', { name: '出来事の一覧' })
    await expect(note).toBeVisible()
    await expect(status).toContainText('ログはホストの対応を使えないため集計していません')
    await expect(items).toContainText('ログは集計していません。')
    await expect(items).not.toContainText('この期間に出来事はありません。')

    for (const width of [1440, 1100, 768, 390]) {
      await page.setViewportSize({ width, height: 900 })
      await expect(note).toBeVisible()
      expect(await note.evaluate((el) => el.scrollWidth <= el.clientWidth), `${width}px の注記`).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), `${width}px のページ`).toBe(true)
    }

    await page.setViewportSize({ width: 1440, height: 900 })
    scope = 'linked'
    await page.getByRole('button', { name: '更新', exact: true }).click()
    await expect(items).toContainText('この期間に出来事はありません。')
    await expect(note).toHaveCount(0)
    await expect(page.getByText(/ログ.*(集計|取得)していません/)).toHaveCount(0)
  })

  test(`アラームの手掛かりの見出しは、4 つの横幅ではみ出さない（${label}）`, async ({ page }) => {
    const target = { entity_name: host, entity_moid: 'host-1', entity_type: 'HostSystem' }
    await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: emptyViewResponse({ log_scope: 'none' }) }))
    await page.route('**/api/incident-timeline/alarm-clues', (route) => route.fulfill({ json: { ...ALARM_CLUES, ...target, log_scope: 'none' } }))
    await page.route('**/api/alarms/history?*', (route) => route.fulfill({
      json: { items: [alarmInterval(ALARM_ID, target)], next_cursor: null, red_count: 1, yellow_count: 0 },
    }))
    const params = new URLSearchParams({ from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z', vcenter_id: VC, entity_moid: 'host-1' })
    await page.goto(`/#/timeline?${params}`)
    await page.getByRole('combobox', { name: '手掛かりを探すアラーム' }).selectOption(ALARM_ID)
    const heading = page.getByRole('region', { name: 'アラームの手掛かり' }).getByRole('heading', { name: /^対象: / })
    for (const width of [1440, 1100, 768, 390]) {
      await page.setViewportSize({ width, height: 900 })
      await expect(heading).toBeVisible()
      expect(await heading.evaluate((el) => el.scrollWidth <= el.clientWidth), `${width}px の見出し`).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), `${width}px のページ`).toBe(true)
    }
  })
}
