import { expect, test, type Locator, type Page } from '@playwright/test'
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

  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const sort = items.getByRole('combobox', { name: '並び順' })
  const filters = items.getByRole('group', { name: '出来事の一覧の絞り込み' })
  await sort.evaluate((element) => window.scrollBy(0, element.getBoundingClientRect().top - 70))
  for (const name of [/^構成変更（/, /^重大・エラー・警告（/, /^すべて（/]) {
    await page.keyboard.press('Shift+Tab')
    const filter = filters.getByRole('button', { name })
    await expect(filter).toBeFocused()
    await expectBelow(filter, navigation)
  }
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

async function openWorkbench(page: Page, {
  rowCount = 50,
  markedRows = [],
  anchorMinute,
  withTarget = false,
  withClue = false,
}: {
  rowCount?: number
  markedRows?: number[]
  anchorMinute?: number
  withTarget?: boolean
  withClue?: boolean
}) {
  await page.setViewportSize({ width: 1280, height: 720 })
  const response = VIEW_RESPONSE_EXAMPLE
  const start = Date.parse(response.from_utc)
  const timestamp = (minute: number) => new Date(start + minute * 60_000).toISOString()
  const anchor = anchorMinute === undefined ? null : timestamp(anchorMinute)
  const rows = Array.from({ length: rowCount }, (_, index) => ({
    ...response.items[0],
    id: withClue ? `event:${index + 1}` : `event:workbench-${index}`,
    title: `作業台のイベント ${index + 1}`,
    // 連続する強調対象は同じバケットに入れ、「次の行」で移れるようにする。
    timestamp_utc: markedRows.length > 1 && index === markedRows[1] ? timestamp(markedRows[0] + 0.5) : timestamp(index),
    end_utc: null,
    detail: null,
    level: markedRows.includes(index) ? 'warning' : 'info',
    count: 1,
  }))
  const changes = withClue ? Array.from({ length: 6 }, (_, index) => ({
    kind: 'vm_reconfigure',
    label: `作業台の構成変更 ${index + 1}`,
    first_utc: timestamp(index === 5 ? 48 : index),
    last_utc: timestamp(index === 5 ? 49 : index),
    event_ids: index === 5 ? [49, 50] : [index + 1],
    event_count: index === 5 ? 2 : 1,
  })) : []
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({
    json: {
      ...response,
      anchor_utc: anchor,
      overview: rows.map((_row, index) => ({
        ...response.overview[0],
        bucket_start_utc: timestamp(index),
        event_total: 1,
        event_notable: markedRows.includes(index) ? 1 : 0,
        alert: 0,
      })),
      items: rows,
      total_items: rows.length,
      highlights: withClue ? { ...response.highlights, config_changes: changes, config_changes_total: changes.length } : response.highlights,
    },
  }))
  const params = new URLSearchParams({ from: response.from_utc, to: response.to_utc })
  if (anchor) params.set('anchor', anchor)
  if (withTarget) {
    params.set('vcenter_id', '11111111-1111-4111-8111-111111111111')
    params.set('entity_moid', 'host-1')
  }
  await page.goto(`/#/timeline?${params}`)

  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  await items.getByRole('combobox', { name: '並び順' }).selectOption('asc')
  return {
    items,
    navigation: page.getByRole('group', { name: '調査箇所への移動' }),
    markers: page.getByRole('region', { name: '重要な出来事と構成変更' }),
    band: items.locator('.timeline-items__highlight'),
    row: (index: number) => items.getByRole('button', { name: new RegExp(`作業台のイベント ${index + 1}$`) }),
  }
}

async function expectBelow(target: Locator, fixed: Locator, ratio = 1) {
  await expect(target).toBeInViewport({ ratio })
  await expect.poll(async () => {
    const [element, bar] = await Promise.all([target.boundingBox(), fixed.boundingBox()])
    return element && bar ? element.y - bar.y - bar.height : -Infinity
  }).toBeGreaterThanOrEqual(-1)
}

for (const { name, rowCount, markedRow } of [
  { name: '一覧の途中', rowCount: 50, markedRow: 25 },
  { name: '一覧の末尾近く', rowCount: 50, markedRow: 48 },
  { name: '5 行だけの一覧', rowCount: 5, markedRow: 4 },
]) {
  test(`2 列の作業台では強調した行と一覧の見出しが固定の帯に隠れない（${name}）`, async ({ page }) => {
    const { items, navigation, markers, band, row } = await openWorkbench(page, { rowCount, markedRows: [markedRow] })
    await markers.getByRole('button', { name: /一覧でこの 1 行を強調/ }).click()
    const highlighted = row(markedRow)
    await expect(highlighted).toBeFocused()
    await expectBelow(band, navigation)
    await expectBelow(highlighted, band)
    if (rowCount === 50) await expect.poll(() => items.evaluate((element) => element.scrollTop)).toBeGreaterThan(0)

    await navigation.getByRole('button', { name: '出来事の一覧を見る' }).click()
    const heading = items.getByRole('heading', { name: '出来事の一覧', exact: true })
    await expect(heading).toBeFocused()
    await expectBelow(items.locator('.timeline-items__head'), navigation)
  })
}

test('2 列の作業台で「次の行」で一覧の最終行へ移っても強調の操作が見える', async ({ page }) => {
  const { navigation, markers, band, row } = await openWorkbench(page, { markedRows: [48, 49] })
  await markers.getByRole('button', { name: /一覧でこの 2 行を強調/ }).click()
  await expect(row(48)).toBeFocused()
  await band.getByRole('button', { name: '次の行' }).click()
  await expect(row(49)).toBeFocused()
  await expectBelow(band, navigation)
  await expectBelow(row(49), band)
  for (const name of ['前の行', '次の行', '強調を解除']) {
    await expectBelow(band.getByRole('button', { name }), navigation)
  }
})

test('2 列の作業台で末尾近くの起点へ移っても一覧の列が固定バーに隠れない', async ({ page }) => {
  const { items, navigation, row } = await openWorkbench(page, { anchorMinute: 48 })
  const filters = items.getByRole('group', { name: '出来事の一覧の絞り込み' })
  await filters.getByRole('button', { name: '構成変更（0）' }).click()
  await expect(row(48)).toHaveCount(0)
  await navigation.getByRole('button', { name: '起点付近へ移動' }).click()
  await expect(filters.getByRole('button', { name: /^すべて（/ })).toHaveAttribute('aria-pressed', 'true')
  await expect(row(48)).toBeFocused()
  await expect(row(48)).toHaveAttribute('aria-expanded', 'true')
  await expectBelow(items, navigation, 0.9)
  await expectBelow(row(48), navigation)
})

test('2 列の作業台では左の列の下部への移動でも列の上端が固定バーに隠れない', async ({ page }) => {
  const { navigation } = await openWorkbench(page, { withTarget: true })
  const left = page.getByRole('region', { name: '手掛かりと影響' })
  const heading = left.getByRole('heading', { name: '絞った対象の影響範囲と変更' })
  await navigation.getByRole('button', { name: '影響範囲と変更を見る' }).click()
  await expect(heading).toBeFocused()
  await expectBelow(left, navigation, 0.9)
  await expectBelow(heading, navigation)
})

test('1280×720 の作業台では手掛かりと一覧を往復しても移動先が固定の帯に隠れない', async ({ page }) => {
  const { items, navigation, band, row } = await openWorkbench(page, { withClue: true })
  await expect(items.getByRole('combobox', { name: '並び順' })).toHaveValue('asc')
  const left = page.getByRole('region', { name: '手掛かりと影響' })
  const card = left.getByRole('listitem').filter({ hasText: '作業台の構成変更 6' })
  await card.getByRole('button', { name: /^一覧の該当行を強調（2 行）/ }).click()
  await expect(row(48)).toBeFocused()
  await expectBelow(band, navigation)
  await expectBelow(row(48), band)
  await expect.poll(() => items.evaluate((element) => element.scrollTop)).toBeGreaterThan(0)

  await band.getByRole('button', { name: '手掛かりに戻る', exact: true }).click()
  await expect(card).toBeFocused()
  await expectBelow(left, navigation, 0.9)
  await expectBelow(card, navigation)
  await expect.poll(() => card.evaluate((element) => {
    const column = element.closest('.timeline-workbench__left')!
    return element.getBoundingClientRect().top - column.getBoundingClientRect().top - column.clientTop
  })).toBeGreaterThanOrEqual(7)
  await expect.poll(() => left.evaluate((element) => element.scrollTop)).toBeGreaterThan(0)
})
