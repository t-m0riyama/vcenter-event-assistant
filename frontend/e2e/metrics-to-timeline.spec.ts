import { expect, test, type Page, type Request } from './fixtures'
import { openMainTab } from './helpers'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/**
 * グラフの時刻から、タイムラインへ（Issue #548）。
 * ホストの指標で対象（ホスト）を選び、最大値の時刻のリンクをキーボードで開くと、
 * タイムラインがその時刻を起点・同じ vCenter・同じ対象で読み込む。
 *
 * 応答は API の形（`MetricSeriesResponse`・`MetricKeysResponse`・`VCenterRead`）に合わせて差し替える。
 */
const VC = '11111111-1111-4111-8111-111111111111'
const NOW = '2026-03-22T01:00:30.000Z'
const PEAK = '2026-03-22T00:20:00Z'
const METRIC = 'host.cpu.usage_pct'

function point(at: string, moid: string, name: string, value: number) {
  return { sampled_at: at, value, entity_name: name, entity_moid: moid, metric_key: METRIC, vcenter_id: VC, collector_id: 'builtin' }
}

async function routeApis(page: Page) {
  await page.route('**/api/vcenters', (route) => route.fulfill({
    json: [{
      id: VC, name: 'e2e-graph-vc', host: 'vc.example.local', protocol: 'https', port: 443, username: 'operator',
      is_enabled: true, verify_ssl: true, created_at: '2026-12-08T00:00:00Z',
    }],
  }))
  await page.route('**/api/metrics/keys**', (route) => route.fulfill({ json: { metric_keys: [METRIC] } }))
  await page.route(/\/api\/metrics\?/, (route) => {
    const entity = new URL(route.request().url()).searchParams.get('entity_moid')
    const points = [
      point('2026-03-22T00:10:00Z', 'host-1', 'esx-01', 40),
      point(PEAK, 'host-1', 'esx-01', 91.5),
      point('2026-03-22T00:10:00Z', 'host-2', 'esx-02', 30),
      point('2026-03-22T00:30:00Z', 'host-2', 'esx-02', 35),
    ].filter((p) => !entity || p.entity_moid === entity)
    return route.fulfill({ json: { points, total: points.length } })
  })
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: VIEW_RESPONSE_EXAMPLE }))
}

test('ホストを選んで最大値の時刻のリンクを Enter で開くと、その時刻・vCenter・ホストでタイムラインを読み込む', async ({ page }) => {
  await page.clock.setFixedTime(new Date(NOW))
  await routeApis(page)
  const bodies: Record<string, unknown>[] = []
  page.on('request', (request: Request) => {
    if (new URL(request.url()).pathname === '/api/incident-timeline/view' && request.method() === 'POST') {
      bodies.push(request.postDataJSON() as Record<string, unknown>)
    }
  })
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto('/#/metrics')
  await openMainTab(page, 'グラフ')

  const panel = page.locator('.panel', { has: page.locator('.toolbar__metric-select') }).filter({ visible: true })
  const target = panel.getByRole('combobox', { name: '対象', exact: true })
  // 選べない間も、理由が読み上げられるよう Tab で届く（disabled にせず aria-disabled）
  await expect(target).toHaveAttribute('aria-disabled', 'true')
  // Playwright の toBeEnabled は aria-disabled も押せないとみなすので、disabled の属性が無いことで確かめる
  await expect(target).not.toHaveAttribute('disabled')
  await target.focus()
  await expect(target).toBeFocused()
  await expect(target.locator('option:checked')).toHaveText('vCenter を選ぶと選べます')

  await panel.getByRole('combobox', { name: 'vCenter', exact: true }).selectOption(VC)
  await panel.getByRole('combobox', { name: 'メトリクスキー', exact: true }).selectOption(METRIC)
  await expect(target).not.toHaveAttribute('aria-disabled')
  await expect(target.locator('option')).toHaveText(['すべて', 'esx-01（host-1）', 'esx-02（host-2）'])
  await target.selectOption('host-1')

  const times = panel.getByRole('group', { name: 'グラフの時刻', exact: true })
  await expect(times).toContainText('esx-01')
  const link = times.getByRole('link', { name: /^最大値の時刻（.+）のタイムライン$/ })
  await link.focus()
  const before = bodies.length
  await page.keyboard.press('Enter')

  await expect(page).toHaveURL(/#\/timeline\?/)
  await expect.poll(() => bodies.length).toBeGreaterThan(before)
  const body = bodies.at(-1)!
  expect(body.anchor).toBe('2026-03-22T00:20:00.000Z')
  expect(body.vcenter_id).toBe(VC)
  expect(body.entity_moid).toBe('host-1')
  expect(Date.parse(String(body.from))).toBe(Date.parse('2026-03-21T23:50:00Z'))
  expect(Date.parse(String(body.to))).toBe(Date.parse('2026-03-22T00:50:00Z'))
})
