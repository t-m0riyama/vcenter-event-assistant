import { expect, test, type Route } from './fixtures'
import { INCIDENT_DETAIL, INCIDENT_ID, INCIDENT_LOG_LINKS } from '../src/test/incidentFixtures'

/**
 * ログの行からインシデントを作って紐付け、詳細に出たログを外す（Issue #548）。
 *
 * テスト用のサーバーは空の DB で、ログの行を作る HTTP の経路が無い（ログは収集でだけ入る）。そのため、ログの一覧と
 * インシデントの API を差し替え、画面の流れと送る要求の形を確かめる。サーバーの受け取りは
 * `tests/test_incident_logs_api.py` が受け持つ（一覧の `effective_at` をそのまま送って紐付けられることを含む）。
 */
const log = {
  id: 7001, vcenter_id: INCIDENT_ID, source_id: 'esx-source-1', host: 'e2e-esxi-01', log_kind: 'vmkernel',
  file_generation: 'gen-1', byte_offset: 100, occurred_at: '2026-03-22T00:05:00.123456Z',
  collected_at: '2026-03-22T00:05:02Z', effective_at: '2026-03-22T00:05:00.123456Z', severity: 'error',
  message: 'E2E: ストレージへの応答が遅れています',
}
const linked = {
  ...INCIDENT_LOG_LINKS[0], log_id: log.id, host: log.host, message: log.message,
  occurred_at: log.occurred_at, effective_at: log.effective_at,
}

test('ログの行から新しいインシデントを作って紐付け、詳細に出たログを外せる', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('vea.displayTimeZone', 'Asia/Tokyo'))
  const title = 'E2E ログの紐付け'
  let logs: (typeof linked)[] = []
  const detail = () => ({ ...INCIDENT_DETAIL, title, events: [], alerts: [], snapshots: [], entries: [], logs })
  const requests: { method: string; path: string; body: unknown }[] = []

  await page.route('**/api/logs?*', (route) => route.fulfill({ json: { items: [log], total: 1 } }))
  await page.route(/\/api\/incidents(\/|\?|$)/, async (route: Route) => {
    const request = route.request()
    const { pathname } = new URL(request.url())
    const method = request.method()
    if (method !== 'GET') requests.push({ method, path: pathname, body: request.postDataJSON() as unknown })
    if (pathname === '/api/incidents' && method === 'POST') {
      logs = [linked]
      return route.fulfill({
        status: 201,
        json: { incident: detail(), link_results: { events: [], alerts: [], snapshots: [], logs: [{ id: log.id, result: 'added', link_id: linked.id }] } },
      })
    }
    if (pathname === '/api/incidents') {
      return route.fulfill({ json: { items: [{ ...detail(), event_count: 0, alert_count: 0, snapshot_count: 0, log_count: logs.length }], total: 1 } })
    }
    if (pathname === `/api/incidents/${INCIDENT_ID}/logs/${linked.id}` && method === 'DELETE') {
      logs = []
      return route.fulfill({ status: 204 })
    }
    if (pathname === `/api/incidents/${INCIDENT_ID}/procedures`) return route.fulfill({ json: [] })
    if (pathname === `/api/incidents/${INCIDENT_ID}`) return route.fulfill({ json: detail() })
    return route.fulfill({ status: 404, json: { detail: 'Not Found' } })
  })

  await page.goto('/#/logs')
  const row = page.getByRole('row').filter({ hasText: log.host })
  // ボタンは本文を開いた中にある（閉じた行の高さを変えない）。
  await row.locator('summary').click()
  await row.getByRole('button', { name: 'インシデントに追加' }).click()
  const dialog = page.getByRole('dialog', { name: 'インシデントに追加' })
  await expect(dialog).toContainText(`${log.host}（${log.source_id}）`)
  await dialog.getByRole('combobox', { name: '追加先' }).selectOption('new')
  await dialog.getByRole('textbox', { name: '件名' }).fill(title)
  await dialog.getByRole('button', { name: '作成' }).click()
  await expect(dialog.getByRole('status')).toHaveText('インシデントを作成しました。1 件を追加しました')
  expect(requests).toEqual([{
    method: 'POST', path: '/api/incidents',
    body: { title, logs: [{ id: log.id, occurred_at: log.effective_at }] },
  }])

  await dialog.getByRole('link', { name: 'インシデントを開く' }).click()
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
  const section = page.getByRole('heading', { name: '紐付けたログ' }).locator('xpath=following-sibling::*[1]')
  const item = section.getByRole('listitem').filter({ hasText: log.host })
  await expect(item).toContainText(log.message)
  // 表示のタイムゾーン（Asia/Tokyo）での時刻。日付の書式はブラウザのロケールで変わるので、時刻だけを見る。
  await expect(item).toContainText('9:05:00')
  await expect(item.getByRole('link', { name: /の前後 5 分のログ$/ })).toBeVisible()

  await item.getByRole('button', { name: '外す' }).click()
  const confirm = page.getByRole('alertdialog', { name: 'ログの紐付けを外す' })
  await expect(confirm).toContainText('元のログには影響しません。')
  await confirm.getByRole('button', { name: '紐付けを外す' }).click()
  await expect(page.getByText('紐付けたログはありません。')).toBeVisible()
  expect(requests.at(-1)).toMatchObject({ method: 'DELETE', path: `/api/incidents/${INCIDENT_ID}/logs/${linked.id}` })
})
