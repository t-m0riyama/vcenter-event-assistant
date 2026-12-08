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
  timestamp_utc: '2026-03-22T01:03:00Z',
  end_utc: null,
  count: 1,
  ref: { event_id: 9001, event_type: 'HostConnectionLostEvent' },
}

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
  const all = withNew ? [...items, NEW_ROW] : items
  return { ...response, items: all, total_items: all.length }
}

async function openTimeline(page: Page, width: number, height: number, fail = false) {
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
    return route.fulfill({ json: view(calls > 1) })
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

  await page.clock.fastForward('01:01')
  await expect(list.getByRole('button', { name: /新しく届いたイベント/ })).toBeAttached()
  expect(calls()).toBe(2)
  // 新しい行は新しい順の一覧の上に足されるが、読んでいる行は画面上で動かない（スクロールのアンカー）。
  const after = (await reference.boundingBox())!
  expect(Math.abs(after.y - before.y)).toBeLessThanOrEqual(2)
  await expect(header(page)).not.toContainText('（要確認）')
  await expect(page.getByRole('region', { name: '自動更新の知らせ' }).getByRole('button')).toHaveCount(0)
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
    const before = (await row.boundingBox())!

    await page.clock.fastForward('01:01')
    const notice = page.getByRole('region', { name: '自動更新の知らせ' }).getByRole('button', { name: /新しい出来事が 1 件あります/ })
    await expect(notice).toBeVisible()
    expect(calls()).toBe(2)
    await expect(list.getByRole('button', { name: /新しく届いたイベント/ })).toHaveCount(0)
    await expect(row).toHaveAttribute('aria-expanded', 'true')
    // 知らせは画面の下に重ねて出し、読んでいる行を押し下げない。画面からはみ出さず、横スクロールも出さない。
    expect(Math.abs((await row.boundingBox())!.y - before.y)).toBeLessThanOrEqual(1)
    const box = await expectInsideViewport(page, notice, width)
    expect(box.height).toBeGreaterThanOrEqual(44)
    expect(await contrast(notice)).toBeGreaterThanOrEqual(4.5)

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
    const failed = page.getByRole('region', { name: '自動更新の知らせ' }).locator('.timeline-auto-refresh__failed')
    await expect(failed).toContainText('自動更新に失敗しました')
    expect(calls()).toBe(2)
    await expect(list.getByRole('button', { name: /既存のイベント 1(\D|$)/ })).toBeAttached()
    await expect(page.getByRole('alert')).toHaveCount(0)
    await expectInsideViewport(page, failed, width)
    expect(await contrast(failed)).toBeGreaterThanOrEqual(4.5)
    const retry = failed.getByRole('button', { name: '今すぐ読み直す' })
    expect(await contrast(retry)).toBeGreaterThanOrEqual(4.5)
  })
}
