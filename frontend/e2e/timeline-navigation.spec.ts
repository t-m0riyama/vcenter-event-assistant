import { expect, test, type Locator, type Page } from '@playwright/test'
import { incidentTimelineManualSnapshotDetailSchema, incidentTimelineManualSnapshotListResponseSchema } from '../src/api/schemas'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

const investigationHeader = (page: Page) => page.getByRole('region', { name: '調査の見出し' })
const investigationSteps = (page: Page) => investigationHeader(page).getByRole('list', { name: '調査の手順' })
const stepButton = (page: Page, name: string) => investigationSteps(page).getByRole('button', { name, exact: true })
const timelineViewUrl = '**/api/incident-timeline/view'

for (const { width, height } of [{ width: 390, height: 844 }, { width: 768, height: 1024 }]) {
  test(`幅 ${width}px で手順を 2 列に並べ、調査条件と移動先をキーボードで使える`, async ({ page }) => {
    await page.setViewportSize({ width, height })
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

    const header = investigationHeader(page)
    const steps = investigationSteps(page)
    const first = stepButton(page, '1 範囲を決める')
    const second = stepButton(page, '2 手掛かりを見つける')
    const third = stepButton(page, '3 出来事で確かめる')
    const fourth = stepButton(page, '4 記録して共有')
    await expect(first).toHaveAttribute('aria-current', 'step')
    await expect(steps.getByRole('listitem')).toHaveCount(4)
    const [a, b, c, d] = await Promise.all([first, second, third, fourth].map((step) => step.boundingBox()))
    expect(a && b && c && d && a.y === b.y && c.y === d.y && a.x === c.x && b.x === d.x && c.y > a.y).toBe(true)

    const conditions = page.getByRole('region', { name: 'タイムラインの条件' })
    const conditionToggle = conditions.getByRole('button', { name: '条件を表示', exact: true })
    await expect(conditionToggle).toHaveAttribute('aria-expanded', 'false')
    await expect(conditions.getByRole('combobox', { name: 'vCenter' })).toBeHidden()
    await header.getByRole('button', { name: '調査条件を変える' }).press('Enter')
    const conditionsHeading = conditions.getByRole('heading', { name: '調査条件' })
    await expect(conditionsHeading).toBeFocused()
    await expectBelow(conditionsHeading, header)
    await expect(conditions.getByRole('combobox', { name: 'vCenter' })).toBeVisible()
    await conditions.getByRole('button', { name: '条件を閉じる', exact: true }).click()

    await second.press('Space')
    await expect(second).toHaveAttribute('aria-current', 'step')
    const overviewHeading = page.getByRole('heading', { name: '件数の推移', exact: true })
    await expect(overviewHeading).toBeFocused()
    await expectBelow(overviewHeading, header)

    await third.press('Enter')
    await expect(third).toHaveAttribute('aria-current', 'step')
    const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
    const itemsHeading = items.getByRole('heading', { name: '出来事の一覧', exact: true })
    await expect(itemsHeading).toBeFocused()
    await expectBelow(itemsHeading, header)

    const destinations = header.getByText('移動先', { exact: true })
    const menu = header.locator('details')
    await expect(destinations).toBeInViewport({ ratio: 1 })
    await expect(header.getByRole('button', { name: '起点付近へ移動' })).toBeHidden()
    await clickInPlace(page, destinations)
    await clickInPlace(page, menu.getByRole('button', { name: '起点付近へ移動' }))
    const nearest = page.getByRole('button', { name: /起点に最も近い.*CPU 高負荷/ })
    await expect(nearest).toBeFocused()
    await expect(nearest).toHaveAttribute('aria-expanded', 'true')

    const sort = items.getByRole('combobox', { name: '並び順' })
    const filters = items.getByRole('group', { name: '出来事の一覧の絞り込み' })
    await sort.evaluate((element) => {
      const headerBottom = document.querySelector('.timeline-investigation-header')!.getBoundingClientRect().bottom
      window.scrollBy(0, element.getBoundingClientRect().top - headerBottom + 40)
    })
    for (const name of [/^構成変更（/, /^重大・エラー・警告（/, /^すべて（/]) {
      await page.keyboard.press('Shift+Tab')
      const filter = filters.getByRole('button', { name })
      await expect(filter).toBeFocused()
      await expectBelow(filter, header)
    }
    await page.keyboard.press('Shift+Tab')
    await expect(sort).toBeFocused()
    await expectBelow(sort, header)

    await page.evaluate(() => window.scrollTo(0, 1200))
    await expect(destinations).toBeInViewport({ ratio: 1 })
    const save = menu.getByRole('button', { name: '保存と共有へ' })
    await clickInPlace(page, destinations)
    await save.focus()
    const scrollBeforeEscape = await page.evaluate(() => window.scrollY)
    await page.keyboard.press('Escape')
    await expect(menu).toHaveJSProperty('open', false)
    await expect(destinations).toBeFocused()
    expect(await page.evaluate(() => window.scrollY)).toBe(scrollBeforeEscape)
    await clickInPlace(page, destinations)
    await expect(save).toBeVisible()
    await page.mouse.click(3, 180)
    await expect(menu).toHaveJSProperty('open', false)
    await clickInPlace(page, destinations)
    await clickInPlace(page, save)
    const records = page.getByRole('heading', { name: '調査の保存と共有', exact: true })
    await expect(fourth).toHaveAttribute('aria-current', 'step')
    await expect(records).toBeFocused()
    await expectBelow(records, header)
    await expect(menu).toHaveJSProperty('open', false)
  })
}

test('幅 1050px で段の移動ボタンを並べ、見出しが高くなっても移動先を下に表示する', async ({ page }) => {
  await openWorkbench(page, { width: 1050 })
  const header = investigationHeader(page)
  const steps = investigationSteps(page).getByRole('listitem')
  await expect(header.getByText('移動先', { exact: true })).toBeHidden()
  await expect(steps.nth(1).getByRole('button', { name: '手掛かりを見る' })).toBeVisible()
  const originalHeaderHeight = await header.evaluate((element) => element.getBoundingClientRect().height)
  await page.addStyleTag({ content: '.timeline-investigation-header .btn { font-size: 24px; line-height: 1.3; }' })
  await expect.poll(() => header.evaluate((element) => element.getBoundingClientRect().height)).toBeGreaterThan(originalHeaderHeight)
  await clickInPlace(page, steps.nth(2).getByRole('button', { name: '出来事の一覧を見る' }))
  await expect(stepButton(page, '3 出来事で確かめる')).toHaveAttribute('aria-current', 'step')
  const itemsHeading = page.getByRole('heading', { name: '出来事の一覧', exact: true })
  await expect(itemsHeading).toBeFocused()
  await expectBelow(itemsHeading, header)
})

async function openWorkbench(page: Page, {
  width = 1280,
  height = 720,
  rowCount = 50,
  markedRows = [],
  anchorMinute,
  withTarget = false,
  withClue = false,
  withNotices = false,
}: {
  width?: number
  height?: number
  rowCount?: number
  markedRows?: number[]
  anchorMinute?: number
  withTarget?: boolean
  withClue?: boolean
  withNotices?: boolean
}) {
  await page.setViewportSize({ width, height })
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
  const view = {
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
    truncated: withNotices,
    total_items: withNotices ? 1500 : rows.length,
    omitted_sources: withNotices ? [{ source: 'log', reason: 'limit' }] : [],
    highlights: withClue ? { ...response.highlights, config_changes: changes, config_changes_total: changes.length } : response.highlights,
  }
  await page.route(timelineViewUrl, (route) => route.fulfill({ json: view }))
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
    view,
    items,
    header: investigationHeader(page),
    markers: page.getByRole('region', { name: '重要な出来事と構成変更' }),
    band: items.locator('.timeline-items__highlight'),
    row: (index: number) => items.getByRole('button', { name: new RegExp(`作業台のイベント ${index + 1}$`) }),
  }
}

async function expectWorkbenchHeight(page: Page, column: Locator, header: Locator, minimum: number) {
  await expect.poll(async () => {
    const [bounds, headerBounds, tabsBounds] = await Promise.all([
      column.boundingBox(), header.boundingBox(), page.locator('.tabs').boundingBox(),
    ])
    if (!bounds || !headerBounds || !tabsBounds) return Infinity
    const availableHeight = page.viewportSize()!.height - headerBounds.height - tabsBounds.height
    return Math.abs(bounds.height - Math.max(availableHeight, minimum))
  }).toBeLessThanOrEqual(2)
}

test('1000px 幅では 4 段を横に並べ、段ごとの移動ボタンを移動先に出す', async ({ page }) => {
  const { header } = await openWorkbench(page, { width: 1000, height: 800, anchorMinute: 25 })
  const first = stepButton(page, '1 範囲を決める')
  const fourth = stepButton(page, '4 記録して共有')
  const [a, d] = await Promise.all([first.boundingBox(), fourth.boundingBox()])
  expect(a && d && a.y === d.y && a.x < d.x).toBe(true)
  await expect(investigationSteps(page).getByRole('button', { name: '起点付近へ移動' })).toBeHidden()
  await clickInPlace(page, header.getByText('移動先', { exact: true }))
  const menuStep = header.getByRole('region', { name: '3 出来事で確かめる' })
  await expect(menuStep.getByRole('button', { name: '起点付近へ移動' })).toBeVisible()
})

for (const saved of [false, true]) {
  test(`1280×720 の起点付き作業台では段 3 の移動先が 1 行に収まり、列高を確保する（保存結果: ${saved}）`, async ({ page }) => {
    const { view, items, header } = await openWorkbench(page, { anchorMinute: 25 })
    if (saved) {
      const range = { from: view.from_utc, to: view.to_utc }
      const snapshot = {
        snapshot_id: '00000000-0000-4000-8000-0000000000aa',
        ...range,
        timestamp_utc: view.to_utc,
        operator_note: '作業台の保存結果',
        build_request_payload: range,
        view_request: { ...range, anchor: view.anchor_utc },
        has_result: true,
      }
      const listing = incidentTimelineManualSnapshotListResponseSchema.parse({
        items: [snapshot], total: 1, limit: 20, offset: 0,
      })
      const detail = { ...snapshot, result: view }
      // 詳細のスキーマは読めない結果を null にするため、保存結果の表示まで使える形か確かめる。
      expect(incidentTimelineManualSnapshotDetailSchema.parse(detail).result).toMatchObject({ anchor_utc: view.anchor_utc })
      const listUrl = '**/api/incident-timeline/snapshots/manual?limit=20&offset=0'
      await page.route(listUrl, (route) => route.fulfill({
        json: listing,
      }))
      await page.route(`**/api/incident-timeline/snapshots/manual/${snapshot.snapshot_id}`, (route) => route.fulfill({
        json: detail,
      }))
      await clickInPlace(page, stepButton(page, '4 記録して共有'))
      const snapshots = page.getByRole('region', { name: 'スナップショット', exact: true })
      const [response] = await Promise.all([
        page.waitForResponse(listUrl),
        snapshots.getByRole('button', { name: 'スナップショット', exact: true }).click(),
      ])
      expect(response.ok()).toBe(true)
      await snapshots.getByRole('button', { name: snapshot.operator_note, exact: true }).click()
      await expect(header.getByRole('note', { name: '保存結果を表示中' })).toBeFocused()
      await expect(header.getByRole('button', { name: '保存結果の詳細' })).toHaveAttribute('aria-expanded', 'false')
    }
    await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
    await expectBelow(items.getByRole('heading', { name: '出来事の一覧' }), header)
    const [anchor, list, impact] = await Promise.all(
      ['起点付近へ移動', '出来事の一覧を見る', '影響範囲と変更を見る'].map((name) =>
        header.getByRole('button', { name, exact: true }).boundingBox()),
    )
    expect(anchor && list && impact && anchor.y === list.y && anchor.y === impact.y).toBe(true)
    expect((await items.boundingBox())!.height).toBeGreaterThan(400)
    await expectWorkbenchHeight(page, items, header, 360)
  })
}

test('短い画面でも 360px の列を見出しに隠さずに表示し、ページを下へ送って列の下端を見られる', async ({ page }) => {
  const { items, header } = await openWorkbench(page, { height: 440 })
  await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
  await expectBelow(items.getByRole('heading', { name: '出来事の一覧' }), header)
  expect((await items.boundingBox())!.height).toBeCloseTo(360, 0)
  await expectWorkbenchHeight(page, items, header, 360)
  await items.evaluate((element) => window.scrollBy(0, element.getBoundingClientRect().bottom - window.innerHeight))
  await expect.poll(() => items.evaluate((element) => element.getBoundingClientRect().bottom - window.innerHeight))
    .toBeLessThanOrEqual(1)
})

for (const change of ['注記を開く', 'エラーを表示する'] as const) {
  test(`段 3 で${change}と固定の見出しが伸びても一覧が隠れない`, async ({ page }) => {
    const { items, header, markers, band } = await openWorkbench(page, {
      markedRows: [25],
      withNotices: change === '注記を開く',
    })
    await keepPageOffsetOnResize(page)
    await markers.getByRole('button', { name: /一覧でこの 1 行を強調/ }).click()
    await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
    const heading = items.getByRole('heading', { name: '出来事の一覧', exact: true })
    await expectBelow(heading, header)
    await expectBelow(band, header)
    const originalHeaderHeight = (await header.boundingBox())!.height

    if (change === '注記を開く') {
      const notes = header.locator('.timeline-notices')
      await expect(notes).toHaveCount(1)
      await expect(notes).not.toBeVisible()
      await clickInPlace(page, header.getByRole('button', { name: '詳しく' }))
      await expect(notes).toBeVisible()
    } else {
      await failNextTimelineLoad(page)
      await clickInPlace(page, header.getByRole('button', { name: '更新', exact: true }))
      await expect(header.getByRole('alert')).toBeVisible()
    }
    await expect.poll(async () => (await header.boundingBox())!.height).toBeGreaterThan(originalHeaderHeight)
    await expectBelow(heading, header)
    if (change === 'エラーを表示する') {
      await clickInPlace(page, header.getByRole('button', { name: '再読み込み', exact: true }))
      await expect(header.getByRole('alert')).toHaveCount(0)
    }
    await expectBelow(band, header)
  })
}

test('段 3 で「次の行」で列の中を送ってから読み直しに失敗し、再読み込みしても強調の帯が隠れない', async ({ page }) => {
  const { items, header, markers, band, row } = await openWorkbench(page, { markedRows: [25, 26] })
  await keepPageOffsetOnResize(page)
  await markers.getByRole('button', { name: /一覧でこの 2 行を強調/ }).click()
  await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
  await band.getByRole('button', { name: '次の行' }).click()
  await expect(row(26)).toBeFocused()
  // 段の見出しは列の上へ送られ、帯だけが列の上端に固定されている。
  await expect.poll(() => items.evaluate((element) => element.scrollTop)).toBeGreaterThan(0)
  await expect(items.getByRole('heading', { name: '出来事の一覧', exact: true })).not.toBeInViewport()
  await expectBelow(band, header)

  await failNextTimelineLoad(page)
  await clickInPlace(page, header.getByRole('button', { name: '更新', exact: true }))
  await expect(header.getByRole('alert')).toBeVisible()
  // 結果が消えて列の上の欄が縮んでも、一覧の列が見出しの裏へ引き上げられない。
  await expectBelow(items, header, 0)
  await clickInPlace(page, header.getByRole('button', { name: '再読み込み', exact: true }))
  await expect(header.getByRole('alert')).toHaveCount(0)
  await expectBelow(band, header)
})

/** 内容の高さが変わっても元のページ位置を保つブラウザの挙動を再現する。 */
async function keepPageOffsetOnResize(page: Page) {
  await page.addStyleTag({ content: `
    html { overflow-anchor: none; }
    .timeline-investigation-header { margin-bottom: calc(500px - var(--timeline-header-height)); }
  ` })
}

async function failNextTimelineLoad(page: Page) {
  await page.route(timelineViewUrl, (route) => route.fulfill({
    status: 500,
    json: { detail: 'タイムラインを読み込めませんでした。再読み込みするか時間をおいて開いてください。'.repeat(12) },
  }), { times: 1 })
}

/**
 * 固定の見出しの中のボタンを、利用者のマウス操作と同じくその場で押す。
 * locator.click() は押す前にボタンを画面に入れようとして、ページを数百 px 動かすことがある。
 */
async function clickInPlace(page: Page, target: Locator) {
  await expect(target).toBeVisible()
  const box = await target.boundingBox()
  expect(box).not.toBeNull()
  await page.mouse.click(box!.x + box!.width / 2, box!.y + box!.height / 2)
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
  test(`2 列の作業台では強調した行と一覧の見出しが調査の見出しに隠れない（${name}）`, async ({ page }) => {
    const { items, header, markers, band, row } = await openWorkbench(page, { rowCount, markedRows: [markedRow] })
    await markers.getByRole('button', { name: /一覧でこの 1 行を強調/ }).click()
    const highlighted = row(markedRow)
    await expect(highlighted).toBeFocused()
    await expectBelow(band, header)
    await expectBelow(highlighted, band)
    if (rowCount === 50) await expect.poll(() => items.evaluate((element) => element.scrollTop)).toBeGreaterThan(0)

    await clickInPlace(page, header.getByRole('button', { name: '出来事の一覧を見る' }))
    const heading = items.getByRole('heading', { name: '出来事の一覧', exact: true })
    await expect(heading).toBeFocused()
    await expectBelow(items.locator('.timeline-items__head'), header)
  })
}

test('2 列の作業台で「次の行」で一覧の最終行へ移っても強調の操作が見える', async ({ page }) => {
  const { header, markers, band, row } = await openWorkbench(page, { markedRows: [48, 49] })
  await markers.getByRole('button', { name: /一覧でこの 2 行を強調/ }).click()
  await expect(row(48)).toBeFocused()
  await band.getByRole('button', { name: '次の行' }).click()
  await expect(row(49)).toBeFocused()
  await expectBelow(band, header)
  await expectBelow(row(49), band)
  for (const name of ['前の行', '次の行', '強調を解除']) {
    await expectBelow(band.getByRole('button', { name }), header)
  }
})

test('2 列の作業台で末尾近くの起点へ移っても一覧の列が調査の見出しに隠れない', async ({ page }) => {
  const { items, header, row } = await openWorkbench(page, { anchorMinute: 48 })
  const filters = items.getByRole('group', { name: '出来事の一覧の絞り込み' })
  await filters.getByRole('button', { name: '構成変更（0）' }).click()
  await expect(row(48)).toHaveCount(0)
  await clickInPlace(page, header.getByRole('button', { name: '起点付近へ移動' }))
  await expect(filters.getByRole('button', { name: /^すべて（/ })).toHaveAttribute('aria-pressed', 'true')
  await expect(row(48)).toBeFocused()
  await expect(row(48)).toHaveAttribute('aria-expanded', 'true')
  await expectBelow(items, header, 0.9)
  await expectBelow(row(48), header)
})

test('2 列の作業台では左の列の下部への移動でも列の上端が調査の見出しに隠れない', async ({ page }) => {
  const { header } = await openWorkbench(page, { withTarget: true })
  const left = page.getByRole('region', { name: '手掛かりと影響' })
  const heading = left.getByRole('heading', { name: '絞った対象の影響範囲と変更' })
  await clickInPlace(page, header.getByRole('button', { name: '影響範囲と変更を見る' }))
  await expect(heading).toBeFocused()
  await expectBelow(left, header, 0.9)
  await expectBelow(heading, header)
})

test('1280×720 の作業台では手掛かりと一覧を往復しても移動先が調査の見出しに隠れない', async ({ page }) => {
  const { items, header, band, row } = await openWorkbench(page, { withClue: true })
  await expect(items.getByRole('combobox', { name: '並び順' })).toHaveValue('asc')
  const left = page.getByRole('region', { name: '手掛かりと影響' })
  const card = left.getByRole('listitem').filter({ hasText: '作業台の構成変更 6' })
  await card.getByRole('button', { name: /^一覧の該当行を強調（2 行）/ }).click()
  await expect(row(48)).toBeFocused()
  await expectBelow(band, header)
  await expectBelow(row(48), band)
  await expect.poll(() => items.evaluate((element) => element.scrollTop)).toBeGreaterThan(0)
  expect((await items.boundingBox())!.height).toBeGreaterThan(400)
  await expectWorkbenchHeight(page, items, header, 360)

  await band.getByRole('button', { name: '手掛かりに戻る', exact: true }).click()
  await expect(card).toBeFocused()
  await expectBelow(left, header, 0.9)
  await expectBelow(card, header)
  await expect.poll(() => card.evaluate((element) => {
    const column = element.closest('.timeline-workbench__left')!
    return element.getBoundingClientRect().top - column.getBoundingClientRect().top - column.clientTop
  })).toBeGreaterThanOrEqual(7)
  await expect.poll(() => left.evaluate((element) => element.scrollTop)).toBeGreaterThan(0)
})
