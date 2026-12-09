import { expect, test, type Locator, type Page } from './fixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/** 直近 N 時間の自動更新（Issue #547）。設定の間隔を 1 分にし、Playwright の時計で進める。 */
const response = VIEW_RESPONSE_EXAMPLE
const start = Date.parse(response.from_utc)
const timestamp = (minute: number) => new Date(start + minute * 60_000).toISOString()

/** 前の期間の終わり（01:00）より後に始まる、新しい出来事の行。 */
const NEW_ROW = {
  ...response.items[0],
  id: 'event:9001',
  title: '新しく届いたイベント',
  timestamp_utc: '2026-03-22T01:02:00Z',
  end_utc: null,
  count: 1,
  ref: { event_id: 9001, event_type: 'HostConnectionLostEvent' },
}

/** 2 回目からは窓を 3 分進め（00:03〜01:03）、窓から外れた古い 3 行を落とし、新しい行を足す。 */
function view(withNew: boolean) {
  const items = Array.from({ length: 40 }, (_, index) => ({
    ...response.items[0],
    id: `event:${index + 1}`,
    title: `既存のイベント ${index + 1}`,
    timestamp_utc: timestamp(index),
    end_utc: null,
    count: 1,
    ref: { event_id: index + 1, event_type: 'VmPoweredOffEvent' },
  }))
  if (!withNew) return { ...response, items, total_items: items.length }
  const all = [...items.slice(3), NEW_ROW]
  return { ...response, from_utc: timestamp(3), to_utc: timestamp(63), items: all, total_items: all.length }
}

/** `newAfter` 回目の応答までは前の窓のまま返す（手の「更新」を挟むテストで 2 回目を前の窓にする）。 */
async function openTimeline(page: Page, width: number, height: number, fail = false, newAfter = 1) {
  await page.setViewportSize({ width, height })
  await page.addInitScript(() => {
    localStorage.setItem('vea.auto_refresh_enabled', 'true')
    localStorage.setItem('vea.auto_refresh_interval_minutes', '1')
  })
  await page.clock.install()
  let calls = 0
  await page.route('**/api/incident-timeline/view', (route) => {
    calls += 1
    if (fail && calls > 1) return route.fulfill({ status: 500, json: { detail: 'boom' } })
    return route.fulfill({ json: view(calls > newAfter) })
  })
  await page.goto('/#/timeline')
  const list = page.getByRole('list', { name: '出来事の一覧' })
  await expect(list.getByRole('button', { name: /既存のイベント 1(\D|$)/ })).toBeVisible()
  return { list, calls: () => calls }
}

/** 文字色と地の色のコントラスト比。色は canvas に塗って sRGB に直す（oklch などの書き方でも比べられる）。 */
async function contrast(locator: Locator) {
  return locator.evaluate((element) => {
    const canvas = document.createElement('canvas')
    canvas.width = canvas.height = 1
    const context = canvas.getContext('2d', { willReadFrequently: true })!
    const rgb = (color: string) => {
      context.clearRect(0, 0, 1, 1)
      context.fillStyle = color
      context.fillRect(0, 0, 1, 1)
      return Array.from(context.getImageData(0, 0, 1, 1).data.slice(0, 3))
    }
    const luminance = (color: string) => {
      const [r, g, b] = rgb(color).map((value) => {
        const c = value / 255
        return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
      })
      return 0.2126 * r + 0.7152 * g + 0.0722 * b
    }
    const style = getComputedStyle(element)
    const [light, dark] = [luminance(style.color), luminance(style.backgroundColor)].sort((a, b) => b - a)
    return (light + 0.05) / (dark + 0.05)
  })
}

async function expectInsideViewport(page: Page, locator: Locator, width: number) {
  await expect(locator).toBeInViewport({ ratio: 1 })
  const box = (await locator.boundingBox())!
  expect(box.x).toBeGreaterThanOrEqual(0)
  expect(box.x + box.width).toBeLessThanOrEqual(width)
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0)
  return box
}

/**
 * 最後までスクロールしたとき、パネルの末尾の操作と、作業台の列（幅 1024px 以上で別にスクロールする）の末尾が
 * 知らせに隠れないこと。測ったあとは元の位置に戻す。
 */
async function expectEndNotCovered(page: Page, notice: Locator) {
  const saved = await page.evaluate(() => window.scrollY)
  const noticeTop = (await notice.boundingBox())!.y
  const ends = await page.evaluate(() => {
    window.scrollTo(0, document.documentElement.scrollHeight)
    const bottoms: number[] = []
    const visible = (element: Element) => element.getClientRects().length > 0
    const controls = Array.from(document.querySelectorAll('.timeline-panel button, .timeline-panel select, .timeline-panel input'))
      .filter((element) => !element.closest('.timeline-auto-refresh') && visible(element))
    const last = controls.at(-1)
    if (last) bottoms.push(last.getBoundingClientRect().bottom)
    for (const column of Array.from(document.querySelectorAll('.timeline-workbench__column'))) {
      if (column.scrollHeight <= column.clientHeight) continue
      column.scrollTop = column.scrollHeight
      const lastChild = Array.from(column.querySelectorAll('*')).filter(visible)
        .reduce((max, element) => Math.max(max, element.getBoundingClientRect().bottom), 0)
      bottoms.push(Math.min(lastChild, column.getBoundingClientRect().bottom))
    }
    return bottoms
  })
  expect(ends.length).toBeGreaterThan(0)
  for (const bottom of ends) expect(bottom).toBeLessThanOrEqual(noticeTop)
  await page.evaluate((y) => window.scrollTo(0, y), saved)
}

/** スクロールの位置が 300 ms 変わらなくなるまで待つ。 */
async function expectScrollSettled(page: Page) {
  let previous = -1
  await expect.poll(async () => {
    const current = await page.evaluate(() => window.scrollY)
    const settled = current === previous
    previous = current
    return settled
  }, { intervals: [300] }).toBe(true)
}

const CASES = [
  { width: 1366, height: 768, theme: 'light' },
  { width: 768, height: 1024, theme: 'dark' },
  { width: 390, height: 844, theme: 'light' },
  { width: 390, height: 844, theme: 'dark' },
] as const

/** 調査の見出し。768px 以下では段の並びはメニューの中なので、見出し全体で「（要確認）」が無いことを見る。 */
const header = (page: Page) => page.getByRole('region', { name: '調査の見出し' })

test('直近 1 時間で開いたまま操作しないと、設定の間隔で新しい出来事が一覧に加わり、読んでいる行が動かない', async ({ page }) => {
  const { list, calls } = await openTimeline(page, 1366, 768)
  const reference = list.getByRole('button', { name: /既存のイベント 20(\D|$)/ })
  await reference.scrollIntoViewIfNeeded()
  const before = (await reference.boundingBox())!

  const clues = page.getByRole('heading', { name: '自動で見つけた手掛かり' })
  const overview = page.getByRole('region', { name: '件数の推移' })
  const alarms = page.getByText('選択期間のアラーム', { exact: true })
  await expect(clues).toBeAttached()
  await expect(overview.getByLabel('件数の推移グラフ')).toBeAttached()
  await expect(alarms).toBeAttached()

  await page.clock.fastForward('01:01')
  await expect(list.getByRole('button', { name: /新しく届いたイベント/ })).toBeAttached()
  expect(calls()).toBe(2)
  // 窓がずれて古い行が外れ、新しい行が足されても、読んでいる行は画面上で動かない（スクロールのアンカー）。
  await expect(list.getByRole('button', { name: /既存のイベント 1(\D|$)/ })).toHaveCount(0)
  const after = (await reference.boundingBox())!
  expect(Math.abs(after.y - before.y)).toBeLessThanOrEqual(2)
  await expect(header(page)).not.toContainText('（要確認）')
  await expect(page.getByRole('region', { name: '自動更新の知らせ' })).toHaveCount(0)
  // ほかの欄は消えない（読み込み中の表示にもならない）。
  await expect(clues).toBeAttached()
  await expect(overview.getByLabel('件数の推移グラフ')).toBeAttached()
  await expect(alarms).toBeAttached()
  await expect(page.getByText('再集計中…')).toHaveCount(0)
})

test('「更新」を押したあと何もしないでいると、焦点が「更新」に残っていても間隔で新しい出来事が一覧に加わる', async ({ page }) => {
  const { list, calls } = await openTimeline(page, 1366, 768, false, 2)
  const update = header(page).getByRole('button', { name: '更新', exact: true })
  await update.click()
  await expect.poll(calls).toBe(2)
  await expect(page.getByRole('status', { name: 'タイムラインの読み込み' })).toContainText('40 件')
  await expect(update).toBeFocused()

  await page.clock.fastForward('01:01')
  await expect(list.getByRole('button', { name: /新しく届いたイベント/ })).toBeAttached()
  expect(calls()).toBe(3)
  await expect(page.getByRole('region', { name: '自動更新の知らせ' })).toHaveCount(0)
  await expect(update).toBeFocused()
  await expect(header(page)).not.toContainText('（要確認）')
})

for (const { width, height, theme } of CASES) {
  test(`幅 ${width}px（${theme}）で行を開いているときは、一覧を書き換えずに新しい出来事の件数を知らせ、押すと読み直す`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme })
    const { list, calls } = await openTimeline(page, width, height)
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
    const row = list.getByRole('button', { name: /既存のイベント 20(\D|$)/ })
    await row.scrollIntoViewIfNeeded()
    await row.click()
    await expect(row).toHaveAttribute('aria-expanded', 'true')
    // 開いた行の中身（種別のガイドなど）が届いて位置が落ち着くまで待ってから測る。
    await expectScrollSettled(page)
    const before = (await row.boundingBox())!

    await page.clock.fastForward('01:01')
    const box = page.getByRole('region', { name: '自動更新の知らせ' })
    await expect(box).toContainText('新しい出来事が 1 件あります。')
    const notice = box.getByRole('button', { name: '今すぐ読み直す' })
    await expect(notice).toBeVisible()
    // 知らせとその余白（パネルの下に足す）を出しても、読んでいる行は画面上で動かない。scrollY そのものは、
    // 同じ 1 分で動くほかの欄のタイマー（現在のアラームなど）で上の高さが変わると、アンカーの補正で数 px 動く。
    expect(Math.abs((await row.boundingBox())!.y - before.y)).toBeLessThanOrEqual(1)
    expect(calls()).toBe(2)
    await expect(list.getByRole('button', { name: /新しく届いたイベント/ })).toHaveCount(0)
    await expect(row).toHaveAttribute('aria-expanded', 'true')
    // 知らせは画面の下に重ねて出し、読んでいる行を押し下げない。画面からはみ出さず、横スクロールも出さない。
    expect(Math.abs((await row.boundingBox())!.y - before.y)).toBeLessThanOrEqual(1)
    await expectInsideViewport(page, box, width)
    // 高さは小数の誤差（43.9999…）が出ることがあるので、44px ちょうどでは比べない（Issue #616）。
    expect((await notice.boundingBox())!.height).toBeGreaterThanOrEqual(43.9)
    expect(await contrast(box)).toBeGreaterThanOrEqual(4.5)
    expect(await contrast(notice)).toBeGreaterThanOrEqual(4.5)
    await expectEndNotCovered(page, box)

    await notice.click()
    await expect(list.getByRole('button', { name: /新しく届いたイベント/ })).toBeAttached()
    expect(calls()).toBe(3)
    await expect(notice).toHaveCount(0)
    await expect(header(page)).not.toContainText('（要確認）')
  })
}

for (const { width, height, theme } of CASES) {
  test(`幅 ${width}px（${theme}）で自動の読み直しに失敗しても、一覧を残して控えめに知らせる`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme })
    const { list, calls } = await openTimeline(page, width, height, true)
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
    await page.clock.fastForward('01:01')
    const failed = page.getByRole('region', { name: '自動更新の知らせ' })
    await expect(failed).toContainText('自動更新に失敗しました')
    expect(calls()).toBe(2)
    await expect(list.getByRole('button', { name: /既存のイベント 1(\D|$)/ })).toBeAttached()
    await expect(page.getByRole('alert')).toHaveCount(0)
    await expectInsideViewport(page, failed, width)
    expect(await contrast(failed)).toBeGreaterThanOrEqual(4.5)
    const retry = failed.getByRole('button', { name: '今すぐ読み直す' })
    expect(await contrast(retry)).toBeGreaterThanOrEqual(4.5)
    await expectEndNotCovered(page, failed)
  })
}
