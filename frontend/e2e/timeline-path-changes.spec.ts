import { expect, test, type Page } from './fixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/**
 * 影響範囲の「パスと LUN の変化」（Issue #562 の PR F2）。起点がホストのとき、今の LUN と期間中のパスと LUN の変化を出す。
 * 合否は環境に依らない性質だけで決める（px と行数の絶対値はフォントで変わるので、値はログに出して報告に書く）。
 */
const response = VIEW_RESPONSE_EXAMPLE
const start = Date.parse(response.from_utc)
const timestamp = (minute: number) => new Date(start + minute * 60_000).toISOString()
const VC = '11111111-1111-1111-1111-111111111111'
const HOST = { moid: 'host-1', entity_type: 'HostSystem', name: 'esxi-paths-01.example.invalid' }
const SUMMARY = 'パスと LUN の変化'

function view() {
  const items = Array.from({ length: 30 }, (_, index) => ({
    ...response.items[0],
    id: `event:${index + 1}`,
    title: `出来事 ${index + 1}`,
    timestamp_utc: timestamp(index * 2),
    end_utc: null,
    count: 1,
    ref: { event_id: index + 1, event_type: 'VmPoweredOffEvent' },
  }))
  return { ...response, items, total_items: items.length }
}

const recording = {
  status: 'ok', first_success_at: timestamp(-600), last_started_at: timestamp(50), last_success_at: timestamp(50),
  last_failure_at: null, last_error: null, last_warning: null, last_warning_at: null,
}

const impact = {
  target: HOST, at: timestamp(30), status: 'ok', recorded_since: timestamp(-600), last_success_at: timestamp(50),
  observed_before: timestamp(25), observed_after: timestamp(35), groups: [], changes: { items: [], total: 0 },
}

const mounts = { ...recording, target: HOST, recorded_since: timestamp(-600), mounts: [], mounts_total: 0, changes: [], changes_total: 0 }

/** LUN 200 件（上限）・変化 195 件で、全体はそれより多い応答。デバイス ID は長い。 */
const paths = {
  ...recording, target: HOST, recorded_since: timestamp(-600), full_interval_seconds: 3600,
  full_read_at: timestamp(40), full_status: 'ok', paths_verified_at: timestamp(55),
  luns: Array.from({ length: 200 }, (_, index) => ({
    device_id: `naa.60002ac0000000000000000000${String(index).padStart(6, '0')}`, host_scoped: index % 7 === 0,
    operational: ['ok'], policy: 'VMW_PSP_RR', path_count: 4, path_states: { active: 2, standby: 1, dead: 1 },
    verified_at: timestamp(40),
  })),
  luns_total: 230, paths_total: 920, hidden_path_names: 12, hidden_luns: 0,
  changes: Array.from({ length: 195 }, (_, index) => ({
    id: 1000 - index, key: index % 5 === 0 ? 'lun' : 'path', kind: 'change',
    path_name: index % 5 === 0 || index % 3 === 0 ? null : `vmhba${index % 4}:C0:T${index}:L1`,
    adapter: index % 5 === 0 ? null : `vmhba${index % 4}`,
    device_id: `naa.60002ac0000000000000000000${String(index).padStart(6, '0')}`, host_scoped: false,
    old_value: index % 5 === 0 ? { operational: ['ok'], policy: 'VMW_PSP_RR', path_count: 4 } : { state: 'active' },
    new_value: index % 5 === 0 ? { operational: ['lostCommunication'], policy: 'VMW_PSP_RR', path_count: 3 } : { state: 'dead' },
    truncated: false, changed_after: timestamp(10), observed_at: timestamp(20),
  })),
  changes_total: 260, hidden_change_names: 53, hidden_change_devices: 0, summary_over: 20,
}

async function openTimeline(page: Page, width: number, height = 900) {
  await page.setViewportSize({ width, height })
  await page.unroute('**/api/incident-timeline/view')
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: view() }))
  await page.unroute('**/api/inventory/impact?*')
  await page.route('**/api/inventory/impact?*', (route) => route.fulfill({ json: impact }))
  await page.unroute('**/api/inventory/storage/mounts?*')
  await page.route('**/api/inventory/storage/mounts?*', (route) => route.fulfill({ json: mounts }))
  await page.unroute('**/api/inventory/storage/paths?*')
  await page.route('**/api/inventory/storage/paths?*', (route) => route.fulfill({ json: paths }))
  const params = new URLSearchParams({ from: response.from_utc, to: response.to_utc, vcenter_id: VC, entity_moid: HOST.moid })
  await page.goto('about:blank')
  await page.goto(`/#/timeline?${params}`)
  const section = page.getByRole('region', { name: '影響範囲', exact: true })
  await expect(section.getByText(/の関係（/)).toBeVisible()
  return section
}

test('ホストの影響範囲の「パスと LUN の変化」を開くと、ホストと期間で読み、LUN と変化を畳んで出す', async ({ page }) => {
  const requests: URL[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/inventory/storage/paths')) requests.push(new URL(request.url()))
  })
  const section = await openTimeline(page, 1366)
  expect(requests).toHaveLength(0)
  await section.getByText(SUMMARY, { exact: true }).click()
  await expect(section.getByText('今の LUN（230 件・パス 920 本）')).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(requests[0].searchParams.get('vcenter_id')).toBe(VC)
  expect(requests[0].searchParams.get('host_moid')).toBe(HOST.moid)
  expect(requests[0].searchParams.has('from') && requests[0].searchParams.has('to')).toBe(true)
  await expect(section.getByText(`${SUMMARY}（260 件）`)).toBeVisible()
  await expect(section.getByRole('list', { name: '今の LUN（230 件・パス 920 本）' }).getByRole('listitem')).toHaveCount(10)
  await expect(section.getByRole('list', { name: '期間中の変化（260 件）' }).getByRole('listitem')).toHaveCount(10)
  // 残りはキーボードで開ける。中の折りたたみの開閉では読み直さない。
  const more = section.getByText('ほか 190 件を表示')
  await more.focus()
  await page.keyboard.press('Enter')
  await expect(section.getByRole('list', { name: '今の LUN（230 件・パス 920 本）の残り' }).getByRole('listitem')).toHaveCount(190)
  expect(requests).toHaveLength(1)
  await expect(section.getByText('今のパスのうち 12 本は、名前が vmhbaN:CN:TN:LN の形でないため、名前を出していません。')).toBeVisible()
})

for (const theme of ['light', 'dark'] as const) {
  test(`パスと LUN の変化を開いた影響範囲は ${theme} の 4 つの横幅で横にはみ出さず、新しい折りたたみは 768px で 44px ある`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme })
    for (const width of [1920, 1366, 1024, 768]) {
      const section = await openTimeline(page, width)
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
      const details = section.locator('details.timeline-path-changes')
      const measure = () => section.evaluate((el) => {
        const box = el.getBoundingClientRect()
        const overflowing = Array.from(el.querySelectorAll('*')).filter((child) => {
          const r = child.getBoundingClientRect()
          return r.width > 0 && (r.right > box.right + 0.5 || r.left < box.left - 0.5)
        }).length
        const summaries = Array.from(el.querySelectorAll('.timeline-path-changes > summary, .timeline-path-changes__more > summary'))
          .map((item) => Math.round(item.getBoundingClientRect().height))
        return {
          height: Math.round(box.height),
          width: Math.round(box.width),
          overflowing,
          summaries,
          pageScrollX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        }
      })
      const closed = await measure()
      await details.locator('> summary').click()
      await expect(section.getByText('今の LUN（230 件・パス 920 本）')).toBeVisible()
      const opened = await measure()
      for (const more of await section.locator('.timeline-path-changes__more > summary').all()) await more.click()
      const expanded = await measure()
      console.log(JSON.stringify({ theme, width, closed, opened, expanded: { height: expanded.height, overflowing: expanded.overflowing } }))
      for (const state of [closed, opened, expanded]) {
        expect(state.overflowing).toBe(0)
        expect(state.pageScrollX).toBeLessThanOrEqual(0)
      }
      expect(opened.summaries).toHaveLength(3)
      // 畳むと、全部を開いたときより短い。
      expect(opened.height).toBeLessThan(expanded.height)
      if (width <= 768) for (const height of opened.summaries) expect(height).toBeGreaterThanOrEqual(44)
    }
  })
}

/**
 * 一覧を上端に寄せたとき、貼り付く調査の見出しの下に収まる行の数。
 * - 行の位置の差で数える。一覧の文書上の位置には小数があり、スクロールは整数の px で止まるので、
 *   画面上の位置で数えると境界の 1 行が上のカードの高さやフォント次第で出入りする（PR #647 の CI で 768 幅が割れた原因）。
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

// この検査が見るのは、欄を開いたときに一覧の行の高さ（列の幅が変わって折り返すなど）と貼り付く見出しの高さが変わらないこと。
// 欄が一覧を下へ送ることは見ない（1366 幅では欄は別の列にあり一覧は動かない。768 幅は 1 列で、送られた一覧はスクロールで上端に寄せて読む）。
// 見える行数の絶対値は環境のフォントで変わるので条件にしない（開発機での変更の前後の値は報告に書く）。
for (const width of [1366, 768]) {
  test(`${width}×768 で、パスと LUN の変化を開いても出来事の一覧の見える行数が閉じたときより減らない`, async ({ page }) => {
    const section = await openTimeline(page, width, 768)
    const count = () => visibleRows(page)
    const closed = await count()
    console.log(JSON.stringify({ width, height: 768, visibleRowsClosed: closed }))
    expect(closed).toBeGreaterThanOrEqual(1)
    await section.getByText(SUMMARY, { exact: true }).click()
    await expect(section.getByText('今の LUN（230 件・パス 920 本）')).toBeVisible()
    const opened = await count()
    console.log(JSON.stringify({ width, height: 768, visibleRowsOpened: opened }))
    expect(opened).toBeGreaterThanOrEqual(closed)
  })
}
