import { expect, test, type Page } from './fixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/** 対象の詳細画面の「過去の障害パターンの検知」と、タイムラインのカードからの入口（Issue #574 の PR C2）。 */
const VC = '11111111-1111-4111-8111-111111111111'
const response = VIEW_RESPONSE_EXAMPLE
const start = Date.parse(response.from_utc)
const timestamp = (minute: number) => new Date(start + minute * 60_000).toISOString()

const detection = {
  pattern_id: 'host-conn-flapping', title: 'ホストの切断の繰り返し', description: 'ホストの管理ネットワークを確認してください。',
  level: 'error', vcenter_id: VC, vcenter_name: 'vc-main', entity_moid: 'host-10', entity_name: 'esx-01',
  entity_type: 'HostSystem', first_utc: timestamp(5), last_utc: timestamp(20), event_count: 3, event_ids: [1, 2, 3],
  subject: null, device_id: null,
  history: {
    status: 'recorded', reason: null, count: 51, last_first_utc: timestamp(-600), last_last_utc: timestamp(-590),
    recorded_since: timestamp(-60 * 24 * 80), window_days: 90,
  },
}

const summary = {
  target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01', removed_at: null },
  vcenter: { id: VC, name: 'vc-main' }, status: 'ok', last_success_at: timestamp(0),
  recorded_since: timestamp(-60 * 24 * 7), last_seen_name: null,
}

const row = (n: number, extra: Record<string, unknown> = {}) => ({
  id: 1000 - n, pattern_id: 'host-conn-flapping', title: 'ホストの切断の繰り返し', level: 'error', unit_kind: 'entity',
  subject_key: 'host-10', device_id: n % 5 === 0 ? 'naa.6000d31000mock000000000000000001' : null, entity_type: 'HostSystem',
  name: 'esx-01', first_utc: timestamp(-60 * n), last_utc: timestamp(-60 * n + 15), event_count: n + 2, host_count: null,
  host_overflow: false, ...extra,
})

const firstPage = {
  status: 'recorded', reason: null, recorded_since: timestamp(-60 * 24 * 80), window_days: 90,
  items: Array.from({ length: 50 }, (_, i) => row(i + 1)), next_cursor: 'next-1',
}
const secondPage = { ...firstPage, items: [row(51)], next_cursor: null }

async function mockApis(page: Page, requests: URL[]) {
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: {
    ...response,
    highlights: {
      ...response.highlights, detected_patterns: [detection], detected_patterns_total: 1,
      detected_pattern_rows: [{ kind: 'detection', detection }], detected_pattern_rows_total: 1,
    },
  } }))
  await page.route('**/api/entities/summary?*', (route) => route.fulfill({ json: summary }))
  await page.route('**/api/event-patterns/history?*', (route) => {
    const url = new URL(route.request().url())
    requests.push(url)
    return route.fulfill({ json: url.searchParams.get('cursor') === 'next-1' ? secondPage : firstPage })
  })
}

async function openFromCard(page: Page, requests: URL[]) {
  await mockApis(page, requests)
  const params = new URLSearchParams({ from: response.from_utc, to: response.to_utc })
  await page.goto('about:blank')
  await page.goto(`/#/timeline?${params}`)
  // 回数の行そのものが入口（名前は見えている文とホスト名）
  await page.getByRole('region', { name: '検知した障害パターン' })
    .getByRole('link', { name: /^過去の検知: .*（esx-01 の過去の検知の一覧を開く）$/ }).click()
  const section = page.getByRole('region', { name: '過去の障害パターンの検知' })
  await expect(section.getByRole('table')).toBeVisible()
  return section
}

test('カードの「過去の検知を見る」から、そのパターンで絞った対象の詳細の一覧を開き、続きと読み直しができる', async ({ page }) => {
  const requests: URL[] = []
  const section = await openFromCard(page, requests)
  await expect(page).toHaveURL(new RegExp(`#/entity/${VC}/host-10\\?(.*&)?pattern=host-conn-flapping`))
  // 入口から開いたら、読み込んだ後に区画を画面に入れ、区画の見出しに焦点を置く（レビューの E2）
  const heading = section.getByRole('heading', { name: '過去の障害パターンの検知' })
  await expect(heading).toBeFocused()
  const box = (await section.boundingBox())!
  expect(box.y).toBeGreaterThanOrEqual(0)
  expect(box.y).toBeLessThan(page.viewportSize()!.height)
  expect(requests[0].searchParams.get('entity_moid')).toBe('host-10')
  expect(requests[0].searchParams.get('pattern')).toBe('host-conn-flapping')
  await expect(section.getByText('パターン「ホストの切断の繰り返し」の検知だけを出しています。')).toBeVisible()
  await expect(section.getByRole('row')).toHaveCount(51)
  await section.getByRole('button', { name: '続きを読み込む' }).click()
  await expect(section.getByRole('row')).toHaveCount(52)
  await expect(section.getByRole('button', { name: '続きを読み込む' })).toHaveCount(0)
  await section.getByRole('button', { name: '先頭から読み直す' }).click()
  await expect(section.getByRole('row')).toHaveCount(51)
  expect(requests.map((url) => url.searchParams.get('cursor'))).toEqual([null, 'next-1', null])
  // 絞りを外すと、パターンを付けずに先頭から読み直す
  await section.getByRole('link', { name: 'すべてのパターンを表示' }).click()
  await expect(section.getByText(/の検知だけを出しています/)).toHaveCount(0)
  await expect.poll(() => requests.length).toBe(4)
  expect(requests[3].searchParams.get('pattern')).toBeNull()
  expect(requests[3].searchParams.get('cursor')).toBeNull()
})

test('パターンで絞った詳細で期間を変えても絞りを保ち、読み直しても同じ絞りで開く（レビューの E1）', async ({ page }) => {
  const requests: URL[] = []
  await mockApis(page, requests)
  await page.goto('about:blank')
  await page.goto(`/#/entity/${VC}/host-10?pattern=host-conn-flapping`)
  const section = page.getByRole('region', { name: '過去の障害パターンの検知' })
  await expect(section.getByText(/の検知だけを出しています/)).toBeVisible()
  await page.getByRole('combobox', { name: '期間' }).selectOption('6h')
  await expect(page).toHaveURL(new RegExp(`#/entity/${VC}/host-10\\?range=6h&pattern=host-conn-flapping$`))
  await expect(section.getByText(/の検知だけを出しています/)).toBeVisible()
  await page.reload()
  await expect(section.getByRole('table')).toBeVisible()
  await expect(section.getByText(/の検知だけを出しています/)).toBeVisible()
  expect(requests.every((url) => url.searchParams.get('pattern') === 'host-conn-flapping')).toBe(true)
})

for (const theme of ['light', 'dark'] as const) {
  test(`過去の検知の区画は ${theme} の 4 つの横幅で画面を横にはみ出さず、注記のコントラストを保つ`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme })
    const results: Record<string, unknown>[] = []
    for (const width of [1366, 1280, 1024, 768]) {
      await page.setViewportSize({ width, height: 900 })
      const section = await openFromCard(page, [])
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
      const note = section.getByText(/ページを送る間に記録が延びると/)
      const metrics = await note.evaluate((el) => {
        const parse = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number)
        const luminance = ([r, g, b]: number[]) => {
          const channel = (c: number) => { const v = c / 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4 }
          return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
        }
        let node: Element | null = el
        let background = [255, 255, 255]
        while (node) {
          const rgba = parse(getComputedStyle(node).backgroundColor)
          if (rgba.length >= 3 && (rgba.length < 4 || rgba[3] > 0)) { background = rgba.slice(0, 3); break }
          node = node.parentElement
        }
        const [hi, lo] = [luminance(parse(getComputedStyle(el).color).slice(0, 3)), luminance(background)].sort((a, b) => b - a)
        const region = el.closest('section')!
        const box = region.getBoundingClientRect()
        const buttons = Array.from(region.querySelectorAll('button')).map((b) => Math.round(b.getBoundingClientRect().height))
        return {
          contrast: Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100,
          sectionOverflow: box.right > document.documentElement.clientWidth + 0.5,
          scrollX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
          buttons,
        }
      })
      results.push({ theme, width, ...metrics })
      expect(metrics.sectionOverflow).toBe(false)
      expect(metrics.scrollX).toBe(false)
      expect(metrics.contrast).toBeGreaterThanOrEqual(4.5)
    }
    console.log(`entity-detection-history-metrics ${JSON.stringify(results)}`)
  })
}
