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

test('有効にすると、新しい発火をデスクトップ通知で 1 回だけ知らせる', async ({ page, context }) => {
  await context.grantPermissions(['notifications'])
  await page.addInitScript(() => {
    // ヘッドレスの Chromium は、許可しても Notification.permission が denied を返す。許可を求めた結果
    // （grantPermissions で granted になる）を差し替えの側で持つ
    const Real = window.Notification
    const created: { title: string; body?: string; tag?: string }[] = []
    ;(window as unknown as { __notifications: typeof created }).__notifications = created
    let permission = (sessionStorage.getItem('e2e.permission') as NotificationPermission | null) ?? 'default'
    class FakeNotification {
      static get permission() { return permission }
      static async requestPermission() {
        permission = await Real.requestPermission()
        sessionStorage.setItem('e2e.permission', permission)
        return permission
      }
      onclick: (() => void) | null = null
      constructor(title: string, options?: NotificationOptions) {
        created.push({ title, body: options?.body, tag: options?.tag })
      }
      close() {}
    }
    Object.defineProperty(window, 'Notification', { value: FakeNotification, configurable: true })
  })
  const server = { fired: [] as (typeof FIRED)[] }
  await routeAttention(page, server, [])

  const attentionResponse = () => page.waitForResponse((r) => r.url().includes('/api/dashboard/attention'))
  const poll = () => Promise.all([
    attentionResponse(),
    page.evaluate(() => window.dispatchEvent(new Event('online'))),
  ])
  const notifications = () => page.evaluate(() => (window as unknown as { __notifications: unknown[] }).__notifications)

  await Promise.all([attentionResponse(), page.goto('/#/settings/general')])
  const checkbox = page.getByRole('checkbox', { name: '新しいアラートをデスクトップに通知する' })
  await expect(checkbox).not.toBeChecked()
  // 許可を求める間は非同期なので、check() ではなく押してから待つ
  await checkbox.click()
  await expect(checkbox).toBeChecked()
  await expect(page.getByText('ブラウザの許可: 許可されています。')).toBeVisible()

  await openMainTab(page, 'イベント')
  await poll()
  server.fired = [FIRED]
  await poll()
  await expect.poll(notifications).toEqual([{ title: 'アラートが発火しました: E2E のルール', body: 'esx-e2e', tag: 'vea-new-alert-6-' }])
  // 同じ発火は、次の問い合わせでも知らせない
  await poll()
  expect(await notifications()).toHaveLength(1)

  // 読み直しても繰り返さない（読み直しで控えは空に戻るので、読み直した後の問い合わせで確かめる）
  await Promise.all([attentionResponse(), page.reload()])
  await poll()
  await expect(page).toHaveTitle(/^\(1\) /)
  expect(await notifications()).toEqual([])
})
