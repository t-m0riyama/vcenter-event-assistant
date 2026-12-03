import { expect, test } from '@playwright/test'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

test('狭幅でも起点への移動と折りたたんだ調査条件を使え、長い一覧の途中から保存と共有へ移動できる', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const anchor = '2026-03-22T00:20:00.000Z'
  const rows = Array.from({ length: 498 }, (_, index) => ({
    ...VIEW_RESPONSE_EXAMPLE.items[0],
    id: `event:more-${index}`,
    title: `追加イベント ${index + 1}`,
  }))
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({
    json: {
      ...VIEW_RESPONSE_EXAMPLE,
      anchor_utc: anchor,
      items: [VIEW_RESPONSE_EXAMPLE.items[0], ...rows, VIEW_RESPONSE_EXAMPLE.items[1]],
      total_items: 501,
      truncated: true,
    },
  }))
  await page.goto(`/#/timeline?from=${VIEW_RESPONSE_EXAMPLE.from_utc}&to=${VIEW_RESPONSE_EXAMPLE.to_utc}&anchor=${anchor}`)

  const navigation = page.getByRole('group', { name: '調査箇所への移動' })
  const jump = navigation.getByRole('button', { name: '起点付近へ移動' })
  const conditions = page.getByRole('region', { name: 'タイムラインの条件' })
  const conditionToggle = conditions.getByRole('button', { name: '調査条件' })
  await expect(jump).toBeInViewport({ ratio: 1 })
  await expect(conditionToggle).toHaveAttribute('aria-expanded', 'false')
  await expect(conditions.getByRole('combobox', { name: 'vCenter' })).toBeHidden()
  await conditionToggle.click()
  await expect(conditions.getByRole('combobox', { name: 'vCenter' })).toBeVisible()
  await conditionToggle.click()

  await jump.click()
  const nearest = page.getByRole('button', { name: /起点に最も近い.*CPU 高負荷/ })
  await expect(nearest).toBeFocused()
  await expect(nearest).toHaveAttribute('aria-expanded', 'true')

  const sort = page.getByRole('combobox', { name: '並び順' })
  await sort.evaluate((element) => window.scrollBy(0, element.getBoundingClientRect().top - 70))
  await page.keyboard.press('Shift+Tab')
  await expect(sort).toBeFocused()
  await expect.poll(async () => {
    const control = await sort.boundingBox()
    const bar = await navigation.boundingBox()
    return control && bar ? control.y - bar.y - bar.height : -1
  }).toBeGreaterThanOrEqual(0)

  await page.evaluate(() => window.scrollTo(0, 1200))
  await expect(jump).toBeInViewport({ ratio: 1 })
  const destinations = navigation.getByText('移動先', { exact: true })
  await destinations.click()
  await navigation.getByRole('button', { name: '保存と共有へ' }).focus()
  const scrollBeforeEscape = await page.evaluate(() => window.scrollY)
  await page.keyboard.press('Escape')
  await expect(navigation.locator('details')).toHaveJSProperty('open', false)
  await expect(destinations).toBeFocused()
  expect(await page.evaluate(() => window.scrollY)).toBe(scrollBeforeEscape)
  await destinations.click()
  await expect(navigation.getByRole('button', { name: '保存と共有へ' })).toBeVisible()
  await page.mouse.click(3, 180)
  await expect(navigation.locator('details')).toHaveJSProperty('open', false)
  await destinations.click()
  await navigation.getByRole('button', { name: '保存と共有へ' }).click()
  const records = page.getByRole('heading', { name: '調査の保存と共有', exact: true })
  await expect(records).toBeFocused()
  await expect(records).toBeInViewport({ ratio: 1 })
  await expect(navigation.locator('details')).toHaveJSProperty('open', false)

  await page.setViewportSize({ width: 1050, height: 844 })
  const originalBarHeight = await navigation.evaluate((element) => element.getBoundingClientRect().height)
  await page.addStyleTag({ content: '.timeline-jump-controls .btn { font-size: 32px; line-height: 1.3; }' })
  await expect.poll(() => navigation.evaluate((element) => element.getBoundingClientRect().height)).toBeGreaterThan(originalBarHeight)
  await navigation.getByRole('button', { name: '出来事の一覧を見る' }).click()
  const itemsHeading = page.getByRole('heading', { name: '出来事の一覧', exact: true })
  await expect(itemsHeading).toBeFocused()
  await expect.poll(async () => {
    const heading = await itemsHeading.boundingBox()
    const bar = await navigation.boundingBox()
    return heading && bar ? heading.y - bar.y - bar.height : -1
  }).toBeGreaterThanOrEqual(0)
})
