import { expect, test, type Page } from './fixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/** 検知のカードの「過去の検知」の 1 行（Issue #574 の PR C）。応答は差し替え、画面の出し分けと崩れを見る。 */
const response = VIEW_RESPONSE_EXAMPLE
const start = Date.parse(response.from_utc)
const timestamp = (minute: number) => new Date(start + minute * 60_000).toISOString()
const VC = '11111111-1111-1111-1111-111111111111'

const HISTORY = {
  status: 'recorded', reason: null, count: 12, last_first_utc: timestamp(-60 * 24 * 3),
  last_last_utc: timestamp(-60 * 24 * 3 + 10), recorded_since: timestamp(-60 * 24 * 80), window_days: 90,
}

function detection(moid: string, name: string, history: object | undefined) {
  return {
    pattern_id: 'host-conn-flapping', title: 'ホストの切断の繰り返し', description: 'ホストの管理ネットワークを確認してください。',
    level: 'error', vcenter_id: VC, vcenter_name: 'vc-detail', entity_moid: moid,
    entity_name: name, entity_type: 'HostSystem', first_utc: timestamp(5), last_utc: timestamp(20), event_count: 3,
    event_ids: [1, 2, 3], subject: null, device_id: null, ...(history ? { history } : {}),
  }
}

function view(withHistory: boolean) {
  const host = (n: number) => detection(`host-${n}`, `esxi-with-a-long-name-for-history-0${n}.example.invalid`, withHistory ? HISTORY : undefined)
  const single = host(1)
  const members = [host(2), host(3)].map((member) => ({ ...member, history: null }))
  const group = {
    group_id: 'g', pattern_id: 'host-conn-flapping', title: 'ホストの切断の繰り返し', description: 'ホストの管理ネットワークを確認してください。',
    level: 'error', vcenter_id: VC, vcenter_name: 'vc-detail', scope: { kind: 'cluster', moid: 'domain-c1', name: 'cluster-01' },
    host_count: 2, first_utc: timestamp(5), last_utc: timestamp(20), event_count: 6, members, members_total: 2,
    ...(withHistory ? { history: { ...HISTORY, status: 'not_recorded', reason: 'before_recorded_since', count: null } } : {}),
  }
  return {
    ...response,
    highlights: {
      ...response.highlights,
      detected_patterns: [single, host(2), host(3)], detected_patterns_total: 3,
      detected_pattern_rows: [{ kind: 'detection', detection: single }, { kind: 'group', group }],
      detected_pattern_rows_total: 2,
    },
  }
}

/** まとまりのカードの行の書き方（日付は 4 桁の年の長い形。前回に年の付かない今年の形）。 */
const GROUP_SAMPLES = {
  count: '過去の検知: まとまりとして 12/31/2026 以降に約 999 回',
  once: '過去の検知: まとまりとして 12/31/2026 以降に 1 回（目安）',
  first: '過去の検知: まとまりとしては、12/31/2026 以降の記録で初めて',
  disabled: '過去の検知: まとまりの回数は不明（記録を止めている）',
  noCursor: '過去の検知: まとまりの回数は不明（記録がまだ無い）',
  stale: '過去の検知: まとまりの回数は不明（記録ジョブが動いていない）',
  before: '過去の検知: まとまりの回数は不明（記録は 12/31/2026 から）',
  unknown: '過去の検知: まとまりの回数は不明（記録していない）',
}

async function open(page: Page, width: number, withHistory: boolean) {
  await page.setViewportSize({ width, height: 900 })
  await page.unroute('**/api/incident-timeline/view')
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: view(withHistory) }))
  const params = new URLSearchParams({ from: response.from_utc, to: response.to_utc })
  // 「前回」の日付は、今年でなければ年が付いて長くなる。実行した日に依らないよう、今を見本の期間に固定する。
  await page.clock.setFixedTime(new Date(response.to_utc))
  await page.goto('about:blank')
  await page.goto(`/#/timeline?${params}`)
  const patterns = page.getByRole('region', { name: '検知した障害パターン' })
  const single = patterns.getByRole('listitem').filter({ hasText: 'esxi-with-a-long-name-for-history-01' }).first()
  const group = patterns.getByRole('group', { name: /cluster-01/ })
  await expect(single).toBeVisible()
  await expect(group).toBeVisible()
  return { page, patterns, single, group }
}

test('単独の検知は回数と前回を、まとまりは記録していない理由を出し、メンバーには上位の検知の回数を添える', async ({ page }) => {
  const { single, group } = await open(page, 1366, true)
  await expect(single.getByText(/^過去の検知: \S+ 以降に約 12 回（前回 [^）]+）$/)).toBeVisible()
  await expect(group.getByText(/^過去の検知: まとまりの回数は不明（記録は \S+ から）$/)).toBeVisible()
  await expect(group.getByText(/初めて/)).toHaveCount(0)
  await group.getByText('ホストごとの検知（2 件）').click()
  await expect(group.getByText(/^過去の検知: \S+ 以降に約 12 回/)).toHaveCount(2)
})

for (const theme of ['light', 'dark'] as const) {
  test(`過去の検知の行は ${theme} の 4 つの横幅で 1 行分だけ高さを足し、はみ出さず、文字のコントラストを保つ`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme })
    const results: Record<string, unknown>[] = []
    for (const width of [1366, 1280, 1024, 768]) {
      const before = await open(page, width, false)
      const heightBefore = (await before.single.boundingBox())!.height
      const groupBefore = (await before.group.boundingBox())!.height
      const after = await open(page, width, true)
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
      // 回数の行（C2 では行の中がリンク）。段落の高さと余白を測る
      const line = after.single.getByText(/^過去の検知:/).locator('xpath=ancestor-or-self::p[1]')
      const metrics = await line.evaluate((el) => {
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
        const color = parse(getComputedStyle(el).color).slice(0, 3)
        const [hi, lo] = [luminance(color), luminance(background)].sort((a, b) => b - a)
        const box = el.getBoundingClientRect()
        const card = el.closest('li')!.getBoundingClientRect()
        const style = getComputedStyle(el)
        return {
          margin: parseFloat(style.marginTop) + parseFloat(style.marginBottom),
          textLine: parseFloat(style.lineHeight) || parseFloat(style.fontSize) * 1.5,
          contrast: Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100,
          overflow: box.right > card.right + 0.5 || el.scrollWidth > el.clientWidth + 1,
          lineHeight: box.height,
          scrollX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        }
      })
      const heightAfter = (await after.single.boundingBox())!.height
      const groupAfter = (await after.group.boundingBox())!.height
      // 一覧への入口は回数の行そのもので、操作の行（ここを起点にする など）には足さない（PR C2）。
      // 操作の行の段の数は記録だけ（main の「この出来事を説明させる」（Issue #557）で 1280・1366 でも 2 段になりうる）
      const actions = after.single.locator('.timeline-highlights__actions')
      await expect(actions.locator('a[href*="#/entity"]')).toHaveCount(0)
      const actionsRows = await actions.evaluate((el) => {
        const tops = new Set(Array.from(el.children).map((c) => Math.round(c.getBoundingClientRect().top)))
        return tops.size
      })
      console.log(JSON.stringify({ theme, width, actionsRows }))
      // まとまりのカードの行（レビューの C1-a）。今の文と、ほかの書き方に差し替えたときの行の数を測る
      const groupLine = after.group.getByText(/^過去の検知:/).first()
      const { lines: groupLines, widths: groupWidths } = await groupLine.evaluate((el, samples) => {
        const lineOf = () => Math.round(el.getBoundingClientRect().height / (parseFloat(getComputedStyle(el).lineHeight) || 1))
        const original = el.textContent
        const result: Record<string, number> = { current: lineOf() }
        const widths: Record<string, number> = { available: Math.round(el.clientWidth) }
        for (const [name, text] of Object.entries(samples)) {
          el.textContent = text
          result[name] = lineOf()
          const probe = document.createElement('span')
          probe.style.whiteSpace = 'nowrap'
          probe.textContent = text
          el.replaceChildren(probe)
          widths[name] = Math.round(probe.getBoundingClientRect().width)
        }
        el.textContent = original
        return { lines: result, widths }
      }, GROUP_SAMPLES)
      results.push({ theme, width, heightBefore, heightAfter, groupBefore, groupAfter, actionsRows, groupLines, ...metrics })
      console.log(`detection-history-group-lines ${theme} ${width} ${JSON.stringify({ groupLines, groupWidths })}`)
      // まとまりの行も 1366・1280 では 1 行（どの書き方でも）。足す高さは 1 行分まで
      if (width >= 1280) for (const lines of Object.values(groupLines)) expect(lines).toBe(1)
      if (width >= 1280) expect(groupAfter - groupBefore).toBeLessThanOrEqual(metrics.lineHeight + metrics.margin + 1)
      expect(metrics.overflow).toBe(false)
      expect(metrics.scrollX).toBe(false)
      expect(metrics.contrast).toBeGreaterThanOrEqual(4.5)
      // 足すのは過去の検知の 1 段落だけ（狭い幅で折り返しても 2 行分まで）。
      expect(heightAfter - heightBefore).toBeLessThanOrEqual(metrics.lineHeight + metrics.margin + 1)
      expect(metrics.lineHeight).toBeLessThanOrEqual(48)
      // 1366・1280 では 1 行に収める（日付だけにした。1024・768 で 2 行になるのは許す）。
      if (width >= 1280) expect(metrics.lineHeight).toBeLessThan(metrics.textLine * 1.5)
    }
    console.log(`detection-history-metrics ${JSON.stringify(results)}`)
  })
}
