import { expect, test, type Page } from './fixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/** PDL の照会の画面（Issue #562 の PR F1b）。検知のカードの折りたたみから、データストアと VM を引く。 */
const response = VIEW_RESPONSE_EXAMPLE
const start = Date.parse(response.from_utc)
const timestamp = (minute: number) => new Date(start + minute * 60_000).toISOString()
const DEVICE = 'naa.6000d31000mock000000000000000001'
const SUMMARY = 'このデバイスのデータストアと VM'

function pdlView() {
  const items = Array.from({ length: 30 }, (_, index) => ({
    ...response.items[0],
    id: `event:${index + 1}`,
    title: `出来事 ${index + 1}`,
    timestamp_utc: timestamp(index * 2),
    end_utc: null,
    count: 1,
    ref: { event_id: index + 1, event_type: 'VmPoweredOffEvent' },
  }))
  const pdl = {
    pattern_id: 'pdl', title: '永続的なデバイスの喪失（PDL）', description: 'ストレージのパスを確認してください。', level: 'critical',
    vcenter_id: '11111111-1111-1111-1111-111111111111', vcenter_name: 'vc-detail',
    entity_moid: 'host-1', entity_name: 'esxi-pdl-01.example.invalid', entity_type: 'HostSystem',
    first_utc: timestamp(5), last_utc: timestamp(5), event_count: 1, event_ids: [3],
    subject: 'device', device_id: DEVICE,
  }
  return {
    ...response,
    items,
    total_items: items.length,
    highlights: { ...response.highlights, detected_patterns: [pdl], detected_patterns_total: 1 },
  }
}

const LOOKUP = {
  vcenter_id: '11111111-1111-1111-1111-111111111111',
  device_id: DEVICE,
  at: timestamp(5),
  host_moid: 'host-1',
  datastore_status: 'ok',
  datastores_recorded_since: timestamp(-600),
  datastores_last_success_at: timestamp(0),
  datastores: [1, 2].map((n) => ({
    moid: `datastore-${n}`, name: `shared-datastore-for-production-workloads-with-a-long-name-0${n}`,
    scope: n === 2 ? 'local' : 'shared', valid_from: timestamp(-600), valid_to: null,
  })),
  vm_status: 'ok',
  vms_recorded_since: timestamp(-600),
  vms: {
    items: Array.from({ length: 8 }, (_, index) => ({ moid: `vm-${index + 1}`, name: `vm-with-a-long-name-for-the-lookup-${index + 1}` })),
    total: 230,
  },
}

async function openCard(page: Page, width: number, height = 900) {
  await page.setViewportSize({ width, height })
  await page.unroute('**/api/incident-timeline/view')
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: pdlView() }))
  await page.unroute('**/api/inventory/storage/device-lookup*')
  await page.route('**/api/inventory/storage/device-lookup*', (route) => route.fulfill({ json: LOOKUP }))
  const params = new URLSearchParams({ from: response.from_utc, to: response.to_utc })
  await page.goto('about:blank')
  await page.goto(`/#/timeline?${params}`)
  const patterns = page.getByRole('region', { name: '検知した障害パターン' })
  const card = patterns.getByRole('listitem').filter({ hasText: `デバイス ${DEVICE}` })
  await expect(card).toBeVisible()
  return card
}

test('PDL のカードの「このデバイスのデータストアと VM」を開くと、検知の時点とホストで照会して結果を出す', async ({ page }) => {
  const requests: URL[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/inventory/storage/device-lookup')) requests.push(new URL(request.url()))
  })
  const card = await openCard(page, 1366)
  expect(requests).toHaveLength(0)
  await card.getByText(SUMMARY).click()
  await expect(card.getByText('データストア（2 件）')).toBeVisible()
  await expect(card.getByText(/（検知のホストで区別するデバイス）$/)).toBeVisible()
  await expect(card.getByText('このホストの VM（230 件）')).toBeVisible()
  await expect(card.getByText('ほか 222 件')).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(requests[0].searchParams.get('device_id')).toBe(DEVICE)
  expect(requests[0].searchParams.get('host_moid')).toBe('host-1')
  expect(Date.parse(requests[0].searchParams.get('at')!)).toBe(Date.parse(timestamp(5)))
})

for (const theme of ['light', 'dark'] as const) {
  test(`PDL の照会を開いたカードは ${theme} の 4 つの横幅で横にはみ出さず、折りたたみは 768px で 44px ある`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme })
    const measured: Record<string, unknown>[] = []
    for (const width of [1920, 1366, 1024, 768]) {
      const card = await openCard(page, width)
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
      const closedHeight = Math.round((await card.boundingBox())!.height)
      const summary = card.locator('details.timeline-device-lookup > summary')
      const summaryHeight = Math.round((await summary.boundingBox())!.height)
      await summary.click()
      await expect(card.getByText('このホストの VM（230 件）')).toBeVisible()
      const metrics = await card.evaluate((el) => {
        const box = el.getBoundingClientRect()
        const overflowing = Array.from(el.querySelectorAll('*')).filter((child) => {
          const r = child.getBoundingClientRect()
          return r.width > 0 && (r.right > box.right + 0.5 || r.left < box.left - 0.5)
        }).length
        return {
          openHeight: Math.round(box.height),
          cardWidth: Math.round(box.width),
          overflowing,
          pageScrollX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        }
      })
      measured.push({ theme, width, closedHeight, summaryHeight, ...metrics })
      expect(metrics.overflowing).toBe(0)
      expect(metrics.pageScrollX).toBeLessThanOrEqual(0)
      if (width <= 768) expect(summaryHeight).toBeGreaterThanOrEqual(44)
    }
    console.log(JSON.stringify(measured))
  })
}

test('1366×768 で、PDL のカードがあっても出来事の一覧の見える行数を数える', async ({ page }) => {
  await openCard(page, 1366, 768)
  const list = page.getByRole('list', { name: '出来事の一覧' })
  await expect(list).toBeVisible()
  // 一覧を画面の上端に寄せてから、縦に収まっている行を数える（手掛かりの列のカードは別の列）。
  await list.evaluate((el) => el.scrollIntoView({ block: 'start' }))
  const visible = await list.evaluate((el) => Array.from(el.querySelectorAll('[data-item-id]')).filter((row) => {
    const r = row.getBoundingClientRect()
    return r.height > 0 && r.top >= 0 && r.bottom <= window.innerHeight
  }).length)
  console.log(JSON.stringify({ visibleRows1366x768: visible }))
  expect(visible).toBeGreaterThan(0)
})
