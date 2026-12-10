import { expect, test, type Page } from './fixtures'
import { openMainTab } from './helpers'

/**
 * 画面を開いている間の新しいアラートの知らせ（Issue #556）。
 * attention の応答を差し替え、基準（`fired_after_id`）より後の発火だけを返す。問い合わせは 60 秒ごとなので、
 * オンラインに戻ったときの即時の問い合わせ（`online` イベント）で次の回を起こす。
 */
const FIRED = {
  id: 6, rule_id: 1, rule_name: 'E2E のルール', rule_type: 'event_score', alert_level: 'critical',
  context_key: 'ctx', occurred_at: '2026-12-10T01:00:00Z', vcenter_id: null, entity_moid: null,
  entity_name: 'esx-e2e', scope_name: null,
}

async function routeAttention(page: Page, server: { fired: (typeof FIRED)[] }, urls: string[]) {
  await page.route('**/api/dashboard/attention**', (route) => {
    const url = new URL(route.request().url())
    urls.push(url.search)
    const after = url.searchParams.get('fired_after_id')
    const fired = after === null ? [] : server.fired.filter((row) => row.id > Number(after))
    route.fulfill({
      json: {
        notable_events_last_24h: 0,
        firing_alerts: server.fired.length,
        latest_fired_history_id: Math.max(5, ...server.fired.map((row) => row.id)),
        latest_alarm_seen_at: null,
        new_fired: after === null ? null : { total: fired.length, items: fired },
        new_red_alarms: url.searchParams.has('red_alarms_after') ? { total: 0, items: [] } : null,
      },
    })
  })
}

test('新しい発火が出たらページのタイトルに件数が出て、読み直しても残り、通知履歴を読んだら消える', async ({ page }) => {
  const server = { fired: [] as (typeof FIRED)[] }
  const urls: string[] = []
  await routeAttention(page, server, urls)

  // 問い合わせの応答を待ってから確かめる（route に届く前に次の段へ進まない）
  const attentionResponse = () => page.waitForResponse((r) => r.url().includes('/api/dashboard/attention'))
  const poll = () => Promise.all([
    attentionResponse(),
    page.evaluate(() => window.dispatchEvent(new Event('online'))),
  ])
  // 最初の問い合わせで基準を取る（基準を付けない）
  await Promise.all([attentionResponse(), page.goto('/#/events')])
  const title = await page.title()
  expect(urls[0]).toBe('')
  // 次からは基準を付けて問い合わせる
  await poll()
  expect(urls.at(-1)).toContain('fired_after_id=5')

  server.fired = [FIRED]
  await poll()
  await expect(page).toHaveTitle(`(1) ${title}`)

  // 読み直しても件数は残る
  await Promise.all([attentionResponse(), page.reload()])
  await expect(page).toHaveTitle(`(1) ${title}`)

  // 通知履歴の一覧を読み終えたら消える（見た記憶から問い合わせ直す）
  await openMainTab(page, '通知履歴')
  await expect(page).toHaveTitle(title)
  await expect.poll(() => urls.at(-1)).toContain('fired_after_id=6')
})
