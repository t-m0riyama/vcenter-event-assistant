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
  // 上限（200 件）まで返し、全体はそれより多い。
  vms: {
    items: Array.from({ length: 200 }, (_, index) => ({ moid: `vm-${index + 1}`, name: `vm-with-a-long-name-for-the-lookup-${index + 1}` })),
    total: 230,
  },
}

/** データストアも多い応答（10 件を出して残りを畳む）。 */
const MANY = {
  ...LOOKUP,
  datastores: Array.from({ length: 15 }, (_, index) => ({
    moid: `datastore-${index + 1}`, name: `shared-datastore-for-production-workloads-with-a-long-name-${index + 1}`,
    scope: 'shared', valid_from: timestamp(-600), valid_to: null,
  })),
}

async function openCard(page: Page, width: number, height = 900, lookup: object = LOOKUP) {
  await page.setViewportSize({ width, height })
  await page.unroute('**/api/incident-timeline/view')
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: pdlView() }))
  await page.unroute('**/api/inventory/storage/device-lookup*')
  await page.route('**/api/inventory/storage/device-lookup*', (route) => route.fulfill({ json: lookup }))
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
  // VM は 10 件だけを出し、残りは折りたたみ。キーボードで開ける。
  await expect(card.getByRole('list', { name: 'このホストの VM（230 件）' }).getByRole('listitem')).toHaveCount(10)
  const more = card.getByText('ほか 190 件を表示')
  await more.focus()
  await page.keyboard.press('Enter')
  await expect(card.getByRole('list', { name: 'このホストの VM（230 件）の残り' }).getByRole('listitem')).toHaveCount(190)
  await expect(card.getByText('ほか 30 件は一覧に出していません（一覧は 200 件まで）。')).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(requests[0].searchParams.get('device_id')).toBe(DEVICE)
  expect(requests[0].searchParams.get('host_moid')).toBe('host-1')
  expect(Date.parse(requests[0].searchParams.get('at')!)).toBe(Date.parse(timestamp(5)))
})

for (const theme of ['light', 'dark'] as const) {
  test(`PDL の照会を開いたカードは ${theme} の 4 つの横幅で横にはみ出さず、折りたたみは 768px で 44px ある`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme })
    for (const width of [1920, 1366, 1024, 768]) {
      // VM 200 件・データストア 15 件の応答で測る。
      const card = await openCard(page, width, 900, MANY)
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
      const closedHeight = Math.round((await card.boundingBox())!.height)
      const summary = card.locator('details.timeline-device-lookup > summary')
      const summaryHeight = Math.round((await summary.boundingBox())!.height)
      await summary.click()
      await expect(card.getByText('このホストの VM（230 件）')).toBeVisible()
      const metrics = () => card.evaluate((el) => {
        const box = el.getBoundingClientRect()
        const overflowing = Array.from(el.querySelectorAll('*')).filter((child) => {
          const r = child.getBoundingClientRect()
          return r.width > 0 && (r.right > box.right + 0.5 || r.left < box.left - 0.5)
        }).length
        const more = Array.from(el.querySelectorAll('.timeline-device-lookup__more > summary'))
          .map((item) => Math.round(item.getBoundingClientRect().height))
        return {
          height: Math.round(box.height),
          cardWidth: Math.round(box.width),
          overflowing,
          moreSummaryHeights: more,
          pageScrollX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        }
      })
      const opened = await metrics()
      console.log(JSON.stringify({ theme, width, closedHeight, summaryHeight, opened }))
      expect(opened.overflowing).toBe(0)
      expect(opened.pageScrollX).toBeLessThanOrEqual(0)
      expect(opened.moreSummaryHeights).toHaveLength(2)
      if (width <= 768) {
        expect(summaryHeight).toBeGreaterThanOrEqual(44)
        for (const height of opened.moreSummaryHeights) expect(height).toBeGreaterThanOrEqual(44)
      }
      // 残りを全部開いても、横にははみ出さない。
      for (const more of await card.locator('.timeline-device-lookup__more > summary').all()) await more.click()
      const expanded = await metrics()
      console.log(JSON.stringify({ theme, width, expanded: { height: expanded.height, overflowing: expanded.overflowing } }))
      expect(expanded.overflowing).toBe(0)
      expect(expanded.pageScrollX).toBeLessThanOrEqual(0)
      // 畳むと、全部を開いたときより短い（px の絶対値はフォントで変わるので条件にしない。値は報告に書く）。
      expect(opened.height).toBeLessThan(expanded.height)
    }
  })
}

/**
 * 一覧を上端に寄せたとき、貼り付く調査の見出しの下に収まる行の数。
 * - 行の位置の差で数える。一覧の文書上の位置には小数があり、スクロールは整数の px で止まるので、
 *   画面上の位置で数えると境界の 1 行が上のカードの高さ次第で出入りする（CI で 768 幅が 10 と 9 に割れた原因）。
 * - 見出しはスクロールのあとで非同期に縮むので、見出しの位置と数が 2 回続けて同じになるまで待つ。
 */
async function visibleRows(page: Page) {
  const list = page.getByRole('list', { name: '出来事の一覧' })
  await expect(list).toBeVisible()
  await list.evaluate((el) => el.scrollIntoView({ block: 'start' }))
  const measure = () => list.evaluate((el) => {
    const header = document.querySelector('.timeline-investigation-header')
    const headerBottom = header ? Math.max(0, header.getBoundingClientRect().bottom) : 0
    const rows = Array.from(el.querySelectorAll('[data-item-id]'))
      .map((row) => row.getBoundingClientRect())
      .filter((r) => r.height > 0)
    const room = window.innerHeight - headerBottom
    const rowsFit = rows.filter((r) => r.bottom - rows[0].top <= room + 1).length
    return JSON.stringify({ headerBottom: Math.round(headerBottom), rowsFit })
  })
  let previous = ''
  await expect.poll(async () => {
    const now = await measure()
    const settled = now === previous
    previous = now
    return settled
  }, { intervals: [100, 200, 300] }).toBe(true)
  return (JSON.parse(previous) as { rowsFit: number }).rowsFit
}

// この検査が見るのは、照会を開いたときに一覧の行の高さ（列の幅が変わって折り返すなど）と貼り付く見出しの高さが変わらないこと。
// カードが一覧を下へ送ることは見ない（768 幅は 1 列で、送られた一覧はスクロールで上端に寄せて読む）。
// 見える行数の絶対値は環境のフォントで変わるので条件にしない（開発機での変更の前後の値は報告に書く）。
for (const width of [1366, 768]) {
  test(`${width}×768 で、PDL の照会を開いても出来事の一覧の見える行数が閉じたときより減らない`, async ({ page }) => {
    const card = await openCard(page, width, 768, MANY)
    const count = () => visibleRows(page)
    const closed = await count()
    await card.getByText(SUMMARY).click()
    await expect(card.getByText('このホストの VM（230 件）')).toBeVisible()
    const opened = await count()
    console.log(JSON.stringify({ width, height: 768, visibleRowsClosed: closed, visibleRowsOpened: opened }))
    expect(closed).toBeGreaterThanOrEqual(1)
    expect(opened).toBeGreaterThanOrEqual(closed)
  })
}
