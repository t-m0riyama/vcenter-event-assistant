import { expect, test, type Page } from './fixtures'
import { openMainTab } from './helpers'

/**
 * グラフの最初の指標と、点が欠けたことの知らせ（Issue #563 の PR G）。
 * 応答は API の形（`MetricSeriesResponse`・`MetricCatalogResponse`・`VCenterRead`）に合わせて差し替える。
 */
const VC = '11111111-1111-4111-8111-111111111111'
const NOW = '2026-03-22T01:00:30.000Z'
const DEFAULT = 'datastore.space.used_bytes'
const LATENCY = 'datastore.latency.read_ms'
const HOST = 'host.cpu.usage_pct'
const NEWER = '点が多いため、新しい側を表示していません。'

async function routeApis(page: Page) {
  await page.route('**/api/vcenters', (route) => route.fulfill({
    json: [{
      id: VC, name: 'e2e-graph-vc', host: 'vc.example.local', protocol: 'https', port: 443, username: 'operator',
      is_enabled: true, verify_ssl: true, created_at: '2026-12-08T00:00:00Z',
    }],
  }))
  await page.route('**/api/metrics/catalog', (route) => route.fulfill({
    json: {
      metrics: [LATENCY, DEFAULT, HOST].map((key) => ({
        collector_id: 'builtin', key, display_name: key, unit: '', series_mode: 'entity', category: '', description: '',
        entity_type: key === HOST ? 'HostSystem' : 'Datastore',
      })),
    },
  }))
  await page.route('**/api/metrics/keys**', (route) => route.fulfill({ json: { metric_keys: [LATENCY, DEFAULT, HOST] } }))
  await page.route(/\/api\/metrics\?/, (route) => {
    const query = new URL(route.request().url()).searchParams
    const metric = query.get('metric_key')!
    const points = ['2026-03-22T00:10:00Z', '2026-03-22T00:15:00Z'].map((sampled_at, i) => ({
      sampled_at, value: 10 + i, entity_name: 'target-01', entity_moid: metric === HOST ? 'host-1' : 'datastore-1',
      metric_key: metric, vcenter_id: VC, collector_id: 'builtin',
    }))
    // 対象を 1 つに絞ると、全部の点が収まる
    return route.fulfill({ json: { points, total: query.has('entity_moid') ? points.length : 10_080 } })
  })
}

test('先頭に別の指標が並んでも最初の指標は変わらず、点が欠けたらできることだけを知らせる', async ({ page }) => {
  await page.clock.setFixedTime(new Date(NOW))
  await routeApis(page)
  await page.goto('/#/metrics')
  await openMainTab(page, 'グラフ')

  const panel = page.locator('.panel', { has: page.locator('.toolbar__metric-select') }).filter({ visible: true })
  const metric = panel.getByRole('combobox', { name: 'メトリクスキー', exact: true })
  await expect(metric.locator(`option[value="${LATENCY}"]`)).toHaveCount(1)
  await expect(metric).toHaveValue(DEFAULT)
  const notice = panel.getByRole('note')
  await expect(notice).toHaveText(`${NEWER}期間を短くしてください。vCenter を 1 つに絞ると減ることもあります。`)
  await expect(panel.getByText('条件一致: 10080 件（表示: 2 件まで）')).toBeVisible()

  await metric.selectOption(HOST)
  await expect(notice).toHaveText(`${NEWER}期間を短くするか、vCenter と対象を 1 つに絞ってください。`)
  await panel.getByRole('combobox', { name: 'vCenter', exact: true }).selectOption(VC)
  await expect(notice).toHaveText(`${NEWER}期間を短くするか、対象を 1 つに絞ってください。`)
  await panel.getByRole('combobox', { name: '対象', exact: true }).selectOption('host-1')
  await expect(panel.getByText('条件一致: 2 件（表示: 2 件まで）')).toBeVisible()
  await expect(notice).toHaveCount(0)
})
