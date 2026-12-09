import { expect, test, type Locator, type Page } from './fixtures'
import { incidentTimelineManualSnapshotDetailSchema, incidentTimelineManualSnapshotListResponseSchema } from '../src/api/schemas'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

const investigationHeader = (page: Page) => page.getByRole('region', { name: '調査の見出し' })
const investigationSteps = (page: Page) => investigationHeader(page).getByRole('list', { name: '調査の手順' })
/** 段の名前のボタン。名前の後ろに「（済み）」などの状態が付く。 */
const stepButton = (page: Page, name: string) => investigationSteps(page).getByRole('button', { name: new RegExp(`^${name}`) })
const nextAction = (page: Page) => investigationHeader(page).getByRole('group', { name: '次にすること' })
const stepMenu = (page: Page) => investigationHeader(page).locator('.timeline-investigation-header__menu')
const stepMenuToggle = (page: Page) => stepMenu(page).locator('summary')
const timelineViewUrl = '**/api/incident-timeline/view'
/** 内容の高さが変わったときのページの位置の扱い（applyAnchoring）。 */
const ANCHORINGS = ['ページの位置を保つ', '既定のアンカー'] as const

for (const { width, height } of [{ width: 390, height: 844 }, { width: 768, height: 1024 }]) {
  test(`幅 ${width}px で現在の段から手順を開き、調査条件と移動先をキーボードで使える`, async ({ page }) => {
    await page.setViewportSize({ width, height })
    const theme = width === 390 ? 'light' : 'dark'
    await page.emulateMedia({ colorScheme: theme })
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
    const destinations = stepMenuToggle(page)
    const menu = stepMenu(page)
    const nearest = page.getByRole('button', { name: /起点に最も近い.*CPU 高負荷/ })
    const nearestFrame = nearest.locator('xpath=..')
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
    await expect(nearestFrame).toHaveClass(/timeline-row--critical/)
    await expect(nearestFrame).toHaveClass(/timeline-row--nearest/)
    await expect(nearestFrame).toHaveAttribute('data-entry-emphasis', 'true')
    const { gap, outline, severity } = await nearestFrame.evaluate((row) => {
      const style = getComputedStyle(row)
      return {
        gap: -parseFloat(style.outlineOffset) - parseFloat(style.outlineWidth) - parseFloat(style.borderLeftWidth),
        outline: style.outlineColor,
        severity: style.borderLeftColor,
      }
    })
    expect(gap).toBeGreaterThan(0)
    expect(outline).not.toBe(severity)
    await expectNearestShadow(nearestFrame)
    // 起点付きで開くと段 3 から始める。4 段はメニューを開いたときだけ出る。
    await expect(destinations).toContainText('3 出来事で確かめる')
    await expect(steps).toBeHidden()
    await destinations.press('Enter')
    await expect(steps.getByRole('listitem')).toHaveCount(4)
    const currentStep = stepButton(page, '3 出来事で確かめる')
    await expect(currentStep).toHaveAttribute('aria-current', 'step')
    expect((await destinations.boundingBox())!.height).toBeGreaterThanOrEqual(43.9)
    expect((await currentStep.boundingBox())!.height).toBeGreaterThanOrEqual(40)
    await destinations.press('Escape')
    await expect(destinations).toBeFocused()
    await expect(page.locator('.timeline-overview__scroll')).toHaveJSProperty('scrollLeft', 0)
    await expect.poll(() => page.locator('.timeline-overview__scroll').evaluate((el) => el.scrollWidth - el.clientWidth))
      .toBeGreaterThan(0)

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

    await selectStepInPlace(page, '2 手掛かりを見つける', 'Space')
    await expect(destinations).toContainText('2 手掛かりを見つける')
    const overviewHeading = page.getByRole('heading', { name: '件数の推移', exact: true })
    await expect(overviewHeading).toBeFocused()
    await expectBelow(overviewHeading, header)

    await selectStepInPlace(page, '3 出来事で確かめる')
    await expect(destinations).toContainText('3 出来事で確かめる')
    const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
    const itemsHeading = items.getByRole('heading', { name: '出来事の一覧', exact: true })
    await expect(itemsHeading).toBeFocused()
    await expectBelow(itemsHeading, header)

    await expect(destinations).toBeInViewport({ ratio: 1 })
    const scrollBeforeStep = await pageScrollOffset(page)
    await selectStepInPlace(page, '3 出来事で確かめる', 'tap')
    await expect(menu).toHaveJSProperty('open', false)
    await expect(itemsHeading).toBeFocused()
    await expectPageToStayAt(page, scrollBeforeStep)

    await expect(steps.getByRole('button', { name: '起点付近へ移動' })).toBeHidden()
    await clickInPlace(page, destinations)
    const sameDestination = menu.getByRole('button', { name: '出来事の一覧を見る', exact: true })
    await expect(sameDestination).toBeInViewport({ ratio: 1 })
    expect((await sameDestination.boundingBox())!.height).toBe(40)
    const scrollBeforeTap = await pageScrollOffset(page)
    await clickInPlace(page, sameDestination)
    await expect(menu).toHaveJSProperty('open', false)
    await expect(itemsHeading).toBeFocused()
    await expectPageToStayAt(page, scrollBeforeTap)

    await clickInPlace(page, destinations)
    const jumpToAnchor = menu.getByRole('button', { name: '起点付近へ移動', exact: true })
    await jumpToAnchor.press('Enter')
    await expect(nearest).toBeFocused()
    await expect(nearest).toHaveAttribute('aria-expanded', 'true')
    await expectBelow(nearest, header)
    // すでに起点の行を表示しているので、もう一度選んでもページを送る必要はない。
    await waitForPageToSettle(page)
    const scrollBeforeAnchorTap = await pageScrollOffset(page)
    await clickInPlace(page, destinations)
    await expect(jumpToAnchor).toBeInViewport({ ratio: 1 })
    expect((await jumpToAnchor.boundingBox())!.height).toBe(40)
    await clickInPlace(page, jumpToAnchor)
    await expect(menu).toHaveJSProperty('open', false)
    await expect(nearest).toBeFocused()
    await expect(nearest).toHaveAttribute('aria-expanded', 'true')
    await expectPageToStayAt(page, scrollBeforeAnchorTap)
    await expect(nearestFrame).not.toHaveAttribute('data-entry-emphasis', 'true')
    await expectNearestShadow(nearestFrame)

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
    const scrollBeforeEscape = await pageScrollOffset(page)
    await page.keyboard.press('Escape')
    await expect(menu).toHaveJSProperty('open', false)
    await expect(destinations).toBeFocused()
    await expectPageToStayAt(page, scrollBeforeEscape)
    await clickInPlace(page, destinations)
    await save.focus()
    await page.keyboard.press('Tab')
    await expect(menu).toHaveJSProperty('open', false)
    await expect(nextAction(page).getByRole('button', { name: '保存と共有へ', exact: true })).toBeFocused()
    await clickInPlace(page, destinations)
    await expect(save).toBeVisible()
    await page.mouse.click(3, 180)
    await expect(menu).toHaveJSProperty('open', false)
    await clickInPlace(page, destinations)
    await save.press('Enter')
    const records = page.getByRole('heading', { name: '調査の保存と共有', exact: true })
    await expect(destinations).toContainText('4 記録して共有')
    await expect(records).toBeFocused()
    await expectBelow(records, header)
    await expect(menu).toHaveJSProperty('open', false)
  })
}

test('幅を一度にまたいでも、隠れる操作から現在の段の操作へフォーカスを移す', async ({ page }) => {
  await openWorkbench(page, { width: 390, height: 844 })
  const summary = stepMenuToggle(page)
  const currentStep = stepButton(page, '2 手掛かりを見つける')

  await summary.focus()
  await page.setViewportSize({ width: 1280, height: 720 })
  await expect(summary).toBeHidden()
  await expect(currentStep).toBeFocused()

  await page.setViewportSize({ width: 390, height: 844 })
  await expect(summary).toBeFocused()

  await page.setViewportSize({ width: 768, height: 844 })
  await summary.press('Enter')
  await stepMenu(page).getByRole('button', { name: '手掛かりを見る', exact: true }).focus()
  await page.setViewportSize({ width: 769, height: 844 })
  await expect(stepMenu(page)).toHaveJSProperty('open', false)
  await expect(currentStep).toBeFocused()

  await page.setViewportSize({ width: 768, height: 844 })
  await expect(summary).toBeFocused()
})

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
      const originalViewport = page.viewportSize()!
      await page.setViewportSize({ width: 390, height: 844 })
      for (const name of ['現在のデータで再集計', '保存結果の詳細']) {
        expect((await header.getByRole('button', { name, exact: true }).boundingBox())!.height).toBe(44)
      }
      await page.setViewportSize(originalViewport)
    }
    await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
    await expectBelow(items.getByRole('heading', { name: '出来事の一覧' }), header)
    // 段 3 の移動先は、固定されて縮めた見出しを開いたときに 1 行に収まる（Issue #546）。
    await expandHeader(page)
    const [anchor, list, impact] = await Promise.all(
      ['起点付近へ移動', '出来事の一覧を見る', '影響範囲と変更を見る'].map((name) =>
        investigationSteps(page).getByRole('button', { name, exact: true }).boundingBox()),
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
  await waitForPageToSettle(page)
  expect(await items.evaluate((element) => element.getBoundingClientRect().bottom - window.innerHeight)).toBeLessThanOrEqual(1)
})

for (const anchoring of ANCHORINGS) for (const change of ['注記を開く', 'エラーを表示する'] as const) for (const destination of ['確かめていた行', '一覧の見出し'] as const) {
  test(`段 3 で${change}と固定の見出しが伸びても一覧が隠れない（移動先: ${destination}、${anchoring}）`, async ({ page }) => {
    const { items, header, markers, band, row } = await openWorkbench(page, {
      markedRows: [25],
      withNotices: change === '注記を開く',
    })
    await applyAnchoring(page, anchoring)
    await markers.getByRole('button', { name: /一覧でこの 1 行を強調/ }).click()
    let heading: Locator
    if (destination === '確かめていた行') {
      // 段の名前で段 3 へ移ると、強調で移った行（確かめていた行）へ戻る。
      await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
      heading = row(25)
    } else {
      // 絞り込みで確かめていた行を隠し（帯は「隠しています」で残る）、段の名前で段 3 へ移ると一覧の見出しへ移る。
      await items.getByRole('group', { name: '出来事の一覧の絞り込み' }).getByRole('button', { name: '構成変更（0）' }).click()
      await expect(row(25)).toHaveCount(0)
      await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
      heading = items.getByRole('heading', { name: '出来事の一覧', exact: true })
    }
    await expect(heading).toBeFocused()
    await expectBelow(heading, header)
    await expectBelow(band, header)
    // 戻った行は、列の上端に固定した強調の帯の下に出す。
    if (destination === '確かめていた行') await expectBelow(heading, band)

    // 「詳しく」「更新」は、固定されて縮めた見出しを開いてから押す（Issue #546）。
    await expandHeader(page)
    await expectColumnAttached(items, header)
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
    // エラーでは一覧の行が無くなるので、一覧の見出しを確かめる。
    await expectBelow(change === 'エラーを表示する' ? items.getByRole('heading', { name: '出来事の一覧', exact: true }) : heading, header)
    if (change === 'エラーを表示する') {
      await clickInPlace(page, header.getByRole('button', { name: '再読み込み', exact: true }))
      await expect(header.getByRole('alert')).toHaveCount(0)
    }
    await expectBelow(band, header)
    // 戻しすぎ（アンカーの補正と戻しの二重など）も見分ける。
    await expectColumnAttached(items, header)
  })
}

for (const pageMove of [
  '見出しが縮んだのと同じ描画で位置の変わらない scroll',
  '見出しが縮んだあとで 1px の scroll',
  '見出しが縮んだあとで利用者が 100px 下へ送る',
] as const) {
  test(`段 3 のエラーから再読み込みする間に、${pageMove}が来ても列の戻しを利用者の移動と取り違えない`, async ({ page }) => {
    const { header, markers, band, row } = await openWorkbench(page, { markedRows: [25] })
    await keepPageOffsetOnResize(page)
    await markers.getByRole('button', { name: /一覧でこの 1 行を強調/ }).click()
    await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
    await expect(row(25)).toBeFocused()
    await expandHeader(page)
    await failNextTimelineLoad(page)
    await clickInPlace(page, header.getByRole('button', { name: '更新', exact: true }))
    await expect(header.getByRole('alert')).toBeVisible()

    // 再読み込みの応答を止めておき、エラーが消えて見出しが縮んだあと、結果が届く前にページの scroll を起こす。
    let release!: () => void
    const gate = new Promise<void>((resolve) => { release = resolve })
    let requested!: () => void
    const reloadRequested = new Promise<void>((resolve) => { requested = resolve })
    await page.route(timelineViewUrl, async (route) => {
      requested()
      await gate
      // openWorkbench の応答に渡す。
      await route.fallback()
    }, { times: 1 })
    await clickInPlace(page, header.getByRole('button', { name: '再読み込み', exact: true }))
    await reloadRequested
    await expect(header.getByRole('alert')).toHaveCount(0)
    const distance = pageMove.includes('100px') ? 100 : pageMove.includes('1px') ? 1 : 0
    const scrolled = await page.evaluate(async (amount) => {
      const nextFrames = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))
      const before = window.scrollY
      if (amount === 0) {
        // 見出しの ResizeObserver より先に scroll の通知が届く順番を作る。
        window.dispatchEvent(new Event('scroll'))
      } else {
        // 見出しの高さの変化（ResizeObserver）を扱い終えてから、ページを動かす。
        await nextFrames()
        window.scrollBy(0, amount)
      }
      await nextFrames()
      return window.scrollY - before
    }, distance)
    expect(scrolled).toBe(distance)
    const pageOffset = await pageScrollOffset(page)
    const loaded = page.waitForResponse(timelineViewUrl)
    release()
    await loaded
    await expect(row(25)).toHaveCount(1)

    if (distance === 100) {
      // 利用者がページを動かしたあとは、結果が替わっても列を戻さない（PR #477 の決まり）。
      await expectPageToStayAt(page, pageOffset)
    } else {
      // 見出しが縮んで列が離れた分は利用者の移動ではないので、結果が替わったら列を見出しの下へ戻す。
      await expectBelow(band, header)
    }
  })
}

for (const via of ['段の名前', '確かめていた行に戻る'] as const) {
  test(`1280×720 で段 3 の確かめていた行に戻ったとき、行が強調の帯・調査の見出しの裏に隠れない（${via}）`, async ({ page }) => {
    const { header, markers, band, row } = await openWorkbench(page, { markedRows: [30, 31] })
    await markers.getByRole('button', { name: /一覧でこの 2 行を強調/ }).click()
    await band.getByRole('button', { name: '次の行' }).click()
    await expect(row(31)).toBeFocused()
    await clickInPlace(page, stepButton(page, '2 手掛かりを見つける'))
    await expect(page.getByRole('heading', { name: '件数の推移', exact: true })).toBeFocused()
    // 一覧の列を先頭へ戻し、戻る操作でスクロールすることを確かめる。
    await page.getByRole('region', { name: '出来事の一覧', exact: true }).evaluate((element) => { element.scrollTop = 0 })
    if (via === '段の名前') {
      await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
    } else {
      await clickInPlace(page, nextAction(page).getByRole('button', { name: /^確かめていた行に戻る（/ }))
    }
    await expect(stepButton(page, '3 出来事で確かめる')).toHaveAttribute('aria-current', 'step')
    await expect(row(31)).toBeFocused()
    await expectBelow(band, header)
    await expectBelow(row(31), band)
    await expectBelow(row(31), header)
  })
}

for (const { width, height } of [{ width: 1280, height: 720 }, { width: 390, height: 844 }]) {
  test(`幅 ${width}px で画面の外の行へ強調や「次の行」で移った直後は「確かめていた行に戻る」を一瞬も出さない`, async ({ page }) => {
    const { header, markers, band, row } = await openWorkbench(page, { width, height, markedRows: [30, 45] })
    // 変化の通知の時点（その描画が画面に出る前）にボタンが残っていたら記録する。
    await header.evaluate((element) => {
      const shown: string[] = []
      Object.assign(window, { shownReturnButtons: shown })
      new MutationObserver(() => {
        const button = Array.from(element.querySelectorAll('button')).find((b) => b.textContent?.startsWith('確かめていた行に戻る'))
        if (button) shown.push(button.textContent!)
      }).observe(element, { childList: true, subtree: true })
    })
    const shown = () => page.evaluate(() => (window as unknown as { shownReturnButtons: string[] }).shownReturnButtons)
    await markers.getByRole('button', { name: /一覧でこの 2 行を強調/ }).click()
    await expect(row(30)).toBeFocused()
    await band.getByRole('button', { name: '次の行' }).click()
    await expect(row(45)).toBeFocused()
    await page.waitForTimeout(200)
    expect(await shown()).toEqual([])
    await expect(nextAction(page).getByRole('button', { name: /^確かめていた行に戻る/ })).toHaveCount(0)
  })
}

for (const { width, height } of [
  { width: 769, height: 1024 },
  { width: 800, height: 1024 },
  { width: 1000, height: 768 },
  { width: 1024, height: 768 },
  { width: 1280, height: 720 },
  { width: 390, height: 844 },
]) {
  test(`幅 ${width}px で次にすることにボタンが 3 つ並んでも、ボタンは全部見え、文を先に省略する`, async ({ page }) => {
    const { markers, row } = await openWorkbench(page, { width, height, markedRows: [25] })
    await markers.getByRole('button', { name: /一覧でこの 1 行を強調/ }).click()
    await expect(row(25)).toBeFocused()
    // 段 4 まで進んでから段 1 に戻ると「次の段へ進む」が出て、確かめていた行は画面の外になる。
    await selectStepInPlace(page, '4 記録して共有')
    await selectStepInPlace(page, '1 範囲を決める')
    // 固定されて縮めた見出しでも、3 つのボタン・開閉のボタン・今いる段が切れずに見え、見出しからはみ出さない（Issue #546）。
    await waitForPageToSettle(page)
    const header = investigationHeader(page)
    await expect(header).toHaveAttribute('data-condensed')
    const condensedButtons = nextAction(page).locator('.timeline-investigation-header__next-primary, .timeline-investigation-header__next-buttons > button')
    await expect(condensedButtons).toHaveCount(3)
    for (const button of await condensedButtons.all()) await expectFullyShown(button)
    await expectFullyShown(header.getByRole('button', { name: '調査の見出しの全体を表示' }))
    if (width <= 768) await expectFullyShown(stepMenuToggle(page))
    else await expectFullyShown(investigationSteps(page).locator('[aria-current="step"]'))
    expect(await header.evaluate((element) => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    const condensedHeight = (await header.boundingBox())!.height
    console.log(`condensed header height at ${width}px: ${Math.round(condensedHeight)}`)
    if (width > 768) expect(condensedHeight).toBeLessThanOrEqual(80)

    // 文とボタンの並びは、縮めた見出しを開いたときの形を確かめる。
    await expandHeader(page)
    console.log(`pinned header height at ${width}px: ${Math.round((await header.boundingBox())!.height)}`)
    const next = nextAction(page)
    const buttons = next.locator('.timeline-investigation-header__next-primary, .timeline-investigation-header__next-buttons > button')
    await expect(buttons).toHaveCount(3)
    await expect(next.getByRole('button', { name: /^次の段へ進む（2 手掛かりを見つける）$/ })).toBeVisible()
    await expect(next.getByRole('button', { name: /^確かめていた行に戻る（/ })).toBeVisible()
    const group = (await next.boundingBox())!
    for (const box of await Promise.all((await buttons.all()).map((button) => button.boundingBox()))) {
      expect(box!.x).toBeGreaterThanOrEqual(group.x)
      expect(box!.x + box!.width).toBeLessThanOrEqual(group.x + group.width + 0.5)
      expect(box!.y + box!.height).toBeLessThanOrEqual(group.y + group.height + 0.5)
    }
    // ボタンの中の文字もはみ出さない（横スクロールに頼らない）。
    for (const overflow of await buttons.evaluateAll((elements) => elements.map((e) => e.scrollWidth - e.clientWidth))) {
      expect(overflow).toBeLessThanOrEqual(1)
    }
    expect(await next.locator('.timeline-investigation-header__next-buttons').evaluate((e) => e.scrollWidth - e.clientWidth)).toBeLessThanOrEqual(1)
    const text = next.locator('.timeline-investigation-header__next-text')
    if (width <= 768) {
      const toggle = next.getByRole('button', { name: '次にすること', exact: true })
      await expect(text).toBeHidden()
      await expect(toggle).toHaveAccessibleDescription((await text.textContent())!)
      const [primaryBox, toggleBox] = await Promise.all([
        next.locator('.timeline-investigation-header__next-primary').boundingBox(), toggle.boundingBox(),
      ])
      expect(primaryBox!.height).toBeGreaterThanOrEqual(43.9)
      expect(toggleBox!.height).toBeGreaterThanOrEqual(43.9)
      expect(primaryBox!.y + primaryBox!.height).toBeLessThanOrEqual(toggleBox!.y)
      await clickInPlace(page, toggle)
      await expect(text).toBeVisible()
      await toggle.press('Escape')
      await expect(text).toBeHidden()
    } else {
      // 文は省略しても、読み始めが見える幅を残す。
      expect((await text.boundingBox())!.width).toBeGreaterThanOrEqual(100)
    }
  })
}

test('幅 390px では操作を勧めない案内を 1 行で省略し、次の段のボタンと重ねない', async ({ page }) => {
  const { header } = await openWorkbench(page, { width: 390, height: 844 })
  await selectStepInPlace(page, '4 記録して共有')
  await selectStepInPlace(page, '1 範囲を決める')
  await expandHeader(page)
  const next = nextAction(page)
  const originalHeight = (await next.boundingBox())!.height
  expect(originalHeight).toBeCloseTo(96, 0)
  let finishRequest!: () => void
  const pending = new Promise<void>((resolve) => { finishRequest = resolve })
  await page.route(timelineViewUrl, async (route) => {
    await pending
    await route.fulfill({ status: 500, json: { detail: '読み込み失敗' } })
  })
  await clickInPlace(page, header.getByRole('button', { name: '更新', exact: true }))
  const toggle = next.getByRole('button', { name: '次にすること', exact: true })
  await toggle.focus()
  finishRequest()
  await expect(header.getByRole('alert')).toBeVisible()
  await expect(header.getByRole('status', { name: 'タイムラインの読み込み' })).toBeFocused()

  const text = next.locator('.timeline-investigation-header__next-text')
  const forward = next.getByRole('button', { name: /^次の段へ進む/ })
  await expect(text).toBeVisible()
  await expect(text).toHaveCSS('white-space', 'nowrap')
  await expect(text).toHaveCSS('text-overflow', 'ellipsis')
  expect(await text.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true)
  await expect(toggle).toHaveCount(0)
  await expect(forward).toBeVisible()
  const [groupBox, textBox, forwardBox] = await Promise.all([next.boundingBox(), text.boundingBox(), forward.boundingBox()])
  expect(groupBox!.height).toBeCloseTo(originalHeight, 0)
  expect(textBox!.y + textBox!.height).toBeLessThanOrEqual(forwardBox!.y)
  expect(forwardBox!.y + forwardBox!.height).toBeLessThanOrEqual(groupBox!.y + groupBox!.height)
})

test('幅を変えずに読み直して「詳しく」が消えたらタイムラインの読み込みへフォーカスを移す', async ({ page }) => {
  const { header, view } = await openWorkbench(page, { width: 390, height: 844, withNotices: true })
  const details = header.getByRole('button', { name: '詳しく', exact: true })
  await expect(details).toBeVisible()
  let finishRequest!: () => void
  const pending = new Promise<void>((resolve) => { finishRequest = resolve })
  await page.route(timelineViewUrl, async (route) => {
    await pending
    await route.fulfill({ json: { ...view, truncated: false, total_items: view.items.length, omitted_sources: [] } })
  })
  const refresh = header.getByRole('button', { name: '更新', exact: true })
  try {
    await refresh.press('Enter')
    await expect(refresh).toHaveAttribute('aria-busy', 'true')
    await details.focus()
    await expect(details).toBeFocused()
  } finally {
    finishRequest()
  }
  await expect(details).toHaveCount(0)
  await expect(header.getByRole('status', { name: 'タイムラインの読み込み' })).toBeFocused()
})

for (const { width, height, maxHeight } of [
  { width: 1280, height: 720, maxHeight: 190 },
  { width: 390, height: 844, maxHeight: 280 },
]) {
  test(`幅 ${width}px では段や次にすることが替わっても調査の見出しの高さが変わらない`, async ({ page }) => {
    const { header, markers, band, row } = await openWorkbench(page, { width, height, markedRows: [25, 26] })
    // 全体の見出し（固定前・固定して開いたとき）と 1 行に縮めた見出しで、それぞれ高さが変わらない（Issue #546）。
    // 状態の並びも確かめ、別の状態どうしを比べて通ってしまわないようにする。
    const states: string[] = []
    const heightsByState = new Map<string, Set<number>>()
    const measure = async () => {
      await waitForPageToSettle(page)
      const state = await header.evaluate((element) => element.hasAttribute('data-condensed') ? 'condensed'
        : element.hasAttribute('data-stuck') ? 'pinned' : 'full')
      states.push(state)
      // 769px 以上では、固定して開いた見出しは固定前と同じ高さ（開閉のボタンは知らせの行の右端に収まる）。
      // 768px 以下は開閉のボタンが押しやすい 44px なので、知らせの行が伸びる（それでも上限に収める）。
      const kind = state === 'pinned' && width > 768 ? 'full' : state
      const heights = heightsByState.get(kind) ?? new Set<number>()
      heights.add(Math.round((await header.boundingBox())!.height))
      heightsByState.set(kind, heights)
    }
    await measure()
    await markers.getByRole('button', { name: /一覧でこの 2 行を強調/ }).click()
    await measure()
    // 段 3 が済み、段 4 に「（次はここ）」が付き、次にすることの文とボタンが替わる。
    await band.getByRole('button', { name: '次の行' }).click()
    await expect(row(26)).toBeFocused()
    await measure()
    for (const name of ['1 範囲を決める', '4 記録して共有', '2 手掛かりを見つける', '3 出来事で確かめる']) {
      await selectStepInPlace(page, name)
      if (width <= 768) await expect(stepMenuToggle(page)).toContainText(name)
      else await expect(stepButton(page, name)).toHaveAttribute('aria-current', 'step')
      await measure()
    }
    // 固定して開いた見出しも上限に収める（開閉のボタンで行を増やさない、利用者の決定 B）。
    await expandHeader(page)
    await measure()
    expect(states).toEqual(['full', ...Array<string>(6).fill('condensed'), 'pinned'])
    for (const heights of heightsByState.values()) {
      expect([...heights]).toHaveLength(1)
      expect([...heights][0]).toBeLessThanOrEqual(maxHeight)
    }
  })
}

for (const { width, height, maxHeight, anchorMinute } of [
  { width: 1280, height: 720, maxHeight: 195 },
  { width: 390, height: 844, maxHeight: 280 },
  { width: 390, height: 844, maxHeight: 280, anchorMinute: 0 },
]) {
  test(`幅 ${width}px では読み込みと条件変更の知らせを表示し、詳しくを開ける${anchorMinute === undefined ? '' : '（起点付き）'}`, async ({ page }) => {
    const { header } = await openWorkbench(page, { width, height, anchorMinute })
    if (anchorMinute !== undefined) {
      const actions = header.locator('.timeline-investigation-header__actions').getByRole('button')
      await expect(actions).toHaveCount(3)
      await expect(header.getByRole('button', { name: '起点を解除', exact: true })).toBeInViewport({ ratio: 1 })
      for (const button of await actions.all()) expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(43.9)
      expect((await header.boundingBox())!.height).toBeLessThanOrEqual(maxHeight)
    }
    const loading = header.getByRole('status', { name: 'タイムラインの読み込み' })
    const change = header.getByRole('status', { name: '条件変更の知らせ' })
    const graph = page.getByRole('application', { name: '件数の推移グラフ' })
    await graph.press('Home')
    await graph.press('Enter')
    await expect(loading).toContainText('件の出来事を表示しています')
    await expect(change).toContainText('拡大した期間で読み直しました。')
    expect((await header.boundingBox())!.height).toBeLessThanOrEqual(maxHeight)
    const details = header.getByRole('button', { name: '詳しく', exact: true })
    expect((await details.boundingBox())!.height).toBe(width <= 768 ? 40 : 24)
    await details.press('Enter')
    await expect(details).toHaveAttribute('aria-expanded', 'true')
    await expect(header.getByRole('region', { name: '表示結果の注記' })).toBeVisible()
  })
}

/** 段 3 で強調した 2 行のうち、一覧の見出しから「次の行」で列の中を送り、段の見出しを列の外へ出す。 */
async function moveToNextRowInColumn(page: Page, { items, header, markers, band, row }: Awaited<ReturnType<typeof openWorkbench>>) {
  await markers.getByRole('button', { name: /一覧でこの 2 行を強調/ }).click()
  await expandHeader(page)
  await clickInPlace(page, investigationSteps(page).getByRole('button', { name: '出来事の一覧を見る' }))
  await expect(stepButton(page, '3 出来事で確かめる')).toHaveAttribute('aria-current', 'step')
  await band.getByRole('button', { name: '次の行' }).click()
  await expect(row(26)).toBeFocused()
  // 段の見出しは列の上へ送られ、帯だけが列の上端に固定されている。
  await expect.poll(() => items.evaluate((element) => element.scrollTop)).toBeGreaterThan(0)
  await expect(items.getByRole('heading', { name: '出来事の一覧', exact: true })).not.toBeInViewport()
  await expectBelow(band, header)
}

for (const anchoring of ANCHORINGS) {
  test(`段 3 で「次の行」で列の中を送ってから「詳しく」を開いても強調の帯と行が隠れない（${anchoring}）`, async ({ page }) => {
    const workbench = await openWorkbench(page, { markedRows: [25, 26], withNotices: true })
    const { items, header, band, row } = workbench
    await applyAnchoring(page, anchoring)
    await moveToNextRowInColumn(page, workbench)
    const originalHeaderHeight = (await header.boundingBox())!.height

    const notes = header.locator('.timeline-notices')
    await clickInPlace(page, header.getByRole('button', { name: '詳しく' }))
    await expect(notes).toBeVisible()
    await expect.poll(async () => (await header.boundingBox())!.height).toBeGreaterThan(originalHeaderHeight)
    // データは替わらないが、伸びた見出しの裏に入った分だけページを戻す（列の中の位置は変えない）。
    await expectBelow(band, header)
    await expectBelow(row(26), band)
    await expectColumnAttached(items, header)
  })

  test(`段 3 で「次の行」で列の中を送ってから読み直しに失敗し、再読み込みしても強調の帯が隠れず、確かめていた行に戻れる（${anchoring}）`, async ({ page }) => {
    const workbench = await openWorkbench(page, { markedRows: [25, 26] })
    const { items, header, band, row } = workbench
    await applyAnchoring(page, anchoring)
    await moveToNextRowInColumn(page, workbench)

    await failNextTimelineLoad(page)
    await clickInPlace(page, header.getByRole('button', { name: '更新', exact: true }))
    await expect(header.getByRole('alert')).toBeVisible()
    // 結果が消えて列の上の欄が縮んでも、一覧の列が見出しの裏へ引き上げられない。
    await expectBelow(items, header, 0)
    // 失敗で列の中の位置は先頭に戻る（仕様、Issue #478）。
    await expect.poll(() => items.evaluate((element) => element.scrollTop)).toBe(0)
    await clickInPlace(page, header.getByRole('button', { name: '再読み込み', exact: true }))
    await expect(header.getByRole('alert')).toHaveCount(0)
    await expectBelow(band, header)
    await expectColumnAttached(items, header)

    // 確かめていた行へは「確かめていた行に戻る」で戻る。
    await clickInPlace(page, nextAction(page).getByRole('button', { name: /^確かめていた行に戻る（/ }))
    await expect(row(26)).toBeFocused()
    await expectBelow(band, header)
    await expectBelow(row(26), band)
  })
}

/** 縮めた見出しの中でも、切り取らずに画面に出ていて、押せることを確かめる（toBeVisible は 1px の切り取りも通す）。 */
async function expectFullyShown(target: Locator) {
  await expect(target).toBeInViewport({ ratio: 1 })
  const box = (await target.boundingBox())!
  expect(box.height).toBeGreaterThanOrEqual(24)
  expect(await target.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    return element.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2))
  })).toBe(true)
}

for (const anchoring of ANCHORINGS) {
  test(`1366×768 でページを送ると調査の見出しを 80px 以下に縮め、今いる段と次にすることのボタンが見える（${anchoring}）`, async ({ page }) => {
    const { header } = await openWorkbench(page, { width: 1366, height: 768 })
    await applyAnchoring(page, anchoring)
    await waitForPageToSettle(page)
    const fullHeight = (await header.boundingBox())!.height
    await expect(header).not.toHaveAttribute('data-condensed')
    // 縮める印の付け外しを数える（固定の境目を少しずつ越えても、ばたつかない）。
    await header.evaluate((element) => {
      const changes: boolean[] = []
      Object.assign(window, { condensedChanges: changes })
      new MutationObserver(() => changes.push(element.hasAttribute('data-condensed')))
        .observe(element, { attributes: true, attributeFilter: ['data-condensed'] })
    })
    await page.mouse.move(683, 600)
    for (let i = 0; i < 30; i++) {
      await page.mouse.wheel(0, 20)
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(resolve)))
    }
    await page.mouse.wheel(0, 600)
    await waitForPageToSettle(page)

    await expect(header).toHaveAttribute('data-condensed')
    expect(await page.evaluate(() => (window as unknown as { condensedChanges: boolean[] }).condensedChanges)).toEqual([true])
    // 10 描画のあいだ高さが変わらない。
    const heights = await header.evaluate((element) => new Promise<number[]>((resolve) => {
      const sampled: number[] = []
      const sample = () => {
        sampled.push(Math.round(element.getBoundingClientRect().height))
        if (sampled.length < 10) requestAnimationFrame(sample)
        else resolve(sampled)
      }
      requestAnimationFrame(sample)
    }))
    expect(new Set(heights).size).toBe(1)
    expect(heights[0]).toBeLessThanOrEqual(80)
    expect(heights[0]).toBeLessThan(fullHeight)
    expect((await header.boundingBox())!.y).toBeGreaterThanOrEqual(0)

    await expectFullyShown(investigationSteps(page).locator('[aria-current="step"]'))
    const nextButtons = nextAction(page).locator('.timeline-investigation-header__next-primary, .timeline-investigation-header__next-buttons > button')
    expect(await nextButtons.count()).toBeGreaterThan(0)
    for (const button of await nextButtons.all()) await expectFullyShown(button)
    const toggle = header.getByRole('button', { name: '調査の見出しの全体を表示' })
    await expectFullyShown(toggle)
    await expect(toggle).toHaveAttribute('aria-expanded', 'false')

    // 上へ少しずつ戻しても、ページの上端に戻るまでは縮めたまま（上へ戻る向きの境目でもばたつかない）。
    await scrollToTopSlowly(page)
    await expect(header).not.toHaveAttribute('data-condensed')
    await expect(toggle).toHaveCount(0)
    expect(await page.evaluate(() => (window as unknown as { condensedChanges: boolean[] }).condensedChanges)).toEqual([true, false])
    expect((await header.boundingBox())!.height).toBeCloseTo(fullHeight, 0)
  })

  test(`1366×768 で開いたまま上端に戻ると開いた状態を解除し、次に固定されたときは縮める（${anchoring}）`, async ({ page }) => {
    const { header } = await openWorkbench(page, { width: 1366, height: 768 })
    await applyAnchoring(page, anchoring)
    await page.mouse.move(683, 600)
    await page.mouse.wheel(0, 1200)
    await waitForPageToSettle(page)
    await expect(header).toHaveAttribute('data-condensed')
    const toggle = header.getByRole('button', { name: '調査の見出しの全体を表示' })
    await clickInPlace(page, toggle)
    await expect(toggle).toHaveAttribute('aria-expanded', 'true')
    // 開いたままスクロールを続けても閉じない。
    await page.mouse.wheel(0, 200)
    await waitForPageToSettle(page)
    await expect(header).not.toHaveAttribute('data-condensed')
    await scrollToTopSlowly(page)
    await expect(header).not.toHaveAttribute('data-condensed')
    await expect(toggle).toHaveCount(0)
    await page.mouse.wheel(0, 1200)
    await waitForPageToSettle(page)
    await expect(header).toHaveAttribute('data-condensed')
    await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  })

  test(`縮めた見出しの段の番号から段へ移っても、列は見出しのすぐ下に接し、行は帯と見出しに隠れない（${anchoring}）`, async ({ page }) => {
    const { items, header, markers, band, row } = await openWorkbench(page, { markedRows: [25] })
    await applyAnchoring(page, anchoring)
    await markers.getByRole('button', { name: /一覧でこの 1 行を強調/ }).click()
    await expect(row(25)).toBeFocused()
    await waitForPageToSettle(page)
    await expect(header).toHaveAttribute('data-condensed')
    // 縮めた形で見えている段の番号（Issue #478・PR #496 の列の位置合わせ）。
    await clickInPlace(page, stepButton(page, '2 手掛かりを見つける'))
    const clues = page.getByRole('heading', { name: '件数の推移', exact: true })
    await expect(clues).toBeFocused()
    await expectBelow(clues, header)
    await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
    await expect(row(25)).toBeFocused()
    await expectBelow(band, header)
    await expectBelow(row(25), band)
    await expectColumnAttached(items, header)
  })
}

test('縮めた見出しでは、Tab・Shift+Tab で隠した部分へ入ると開き、見出しの外へ出ると縮め直す', async ({ page }) => {
  const { header, row } = await openWorkbench(page, { width: 1366, height: 768 })
  const condense = async () => {
    await page.mouse.move(683, 600)
    await page.mouse.wheel(0, 1200)
    await waitForPageToSettle(page)
    await expect(header).toHaveAttribute('data-condensed')
  }
  const focusInPlace = (locator: Locator) => locator.evaluate((element: HTMLElement) => element.focus({ preventScroll: true }))
  await condense()
  const toggle = header.getByRole('button', { name: '調査の見出しの全体を表示' })
  // 縮めても見えている開閉のボタンへ移っただけでは開かない。
  await focusInPlace(toggle)
  await waitForPageToSettle(page)
  await expect(header).toHaveAttribute('data-condensed')
  // Shift+Tab で前の「調査の状態の知らせ」（縮めて隠した部分）へ入ると開き、移った先が見える。
  // （Chromium は固定した見出しの中の操作へ焦点が移るとページを送ることがある。縮めずに開いたままの見出しでも起きるので、ここでは確かめない。）
  await page.keyboard.press('Shift+Tab')
  const notices = header.getByRole('region', { name: '調査の状態の知らせ' })
  await expect(notices).toBeFocused()
  await expect(header).not.toHaveAttribute('data-condensed')
  await expect(notices).toBeInViewport({ ratio: 1 })
  // Tab で開閉のボタンへ戻る間は開いたまま。
  await page.keyboard.press('Tab')
  await expect(toggle).toBeFocused()
  await waitForPageToSettle(page)
  await expect(header).not.toHaveAttribute('data-condensed')
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  // 見出しの外（一覧の行）へ焦点が移ると開いた扱いを解き、次に固定されたときは縮める。
  const inHeader = () => header.evaluate((element) => element.contains(document.activeElement))
  await focusInPlace(row(25))
  expect(await inHeader()).toBe(false)
  await condense()
  // 縮めた形で見えている今いる段のボタンから Tab で進む。見えている操作の間は縮めたまま、隠した部分に入ったら開く。
  await focusInPlace(investigationSteps(page).locator('[aria-current="step"]'))
  await waitForPageToSettle(page)
  await expect(header).toHaveAttribute('data-condensed')
  const inHiddenPart = () => header.evaluate((element) => {
    const focused = document.activeElement
    if (!focused || !element.contains(focused)) return false
    if (focused.closest('.timeline-investigation-header__actions, .timeline-investigation-header__destinations, .timeline-investigation-header__notices, .timeline-investigation-header__next-toggle')) return true
    for (let node: Element | null = focused; node && node !== element; node = node.parentElement) {
      if (getComputedStyle(node).clipPath === 'inset(50%)') return true
    }
    return false
  })
  let entered = false
  for (let i = 0; i < 30 && await inHeader(); i++) {
    await page.keyboard.press('Tab')
    if (await inHiddenPart()) { entered = true; break }
    await expect(header).toHaveAttribute('data-condensed')
  }
  expect(entered).toBe(true)
  await expect(header).not.toHaveAttribute('data-condensed')
  await expectFullyShown(page.locator(':focus'))
})

test('縮めた見出しでエラーから再読み込みしても、成功するまで縮む・開くを繰り返さず、焦点の戻しで開いたままにする', async ({ page }) => {
  const { items, header, markers, band, row } = await openWorkbench(page, { markedRows: [25] })
  await markers.getByRole('button', { name: /一覧でこの 1 行を強調/ }).click()
  await waitForPageToSettle(page)
  await expect(header).toHaveAttribute('data-condensed')
  // 縮めた形で見えている段の番号で段 3 へ移り、確かめていた行へ戻る（列の位置合わせは段の移動先が列の中にあるときに働く）。
  await clickInPlace(page, stepButton(page, '3 出来事で確かめる'))
  await expect(row(25)).toBeFocused()
  await waitForPageToSettle(page)
  await expect(header).toHaveAttribute('data-condensed')
  // 「全体を表示」を使わず、縮めて隠した「更新」をキーボードで押す（焦点が入ると開く）。
  await failNextTimelineLoad(page)
  await header.getByRole('button', { name: '更新', exact: true }).press('Enter')
  await expect(header.getByRole('alert')).toBeVisible()
  await expect(header).not.toHaveAttribute('data-condensed')
  // エラーの間も開閉のボタンは知らせの行の右端に収まり、行を増やさない（利用者の決定 B）。
  await waitForPageToSettle(page)
  const notices = (await header.getByRole('region', { name: '調査の状態の知らせ' }).boundingBox())!
  const toggleBox = (await header.getByRole('button', { name: '調査の見出しの全体を表示' }).boundingBox())!
  expect(toggleBox.y).toBeGreaterThanOrEqual(notices.y - 1)
  expect(toggleBox.y + toggleBox.height).toBeLessThanOrEqual(notices.y + notices.height + 1)
  expect(toggleBox.x).toBeGreaterThanOrEqual(notices.x + notices.width - 1)
  await header.evaluate((element) => {
    const changes: boolean[] = []
    Object.assign(window, { reloadCondensedChanges: changes })
    new MutationObserver(() => changes.push(element.hasAttribute('data-condensed')))
      .observe(element, { attributes: true, attributeFilter: ['data-condensed'] })
  })
  await clickInPlace(page, header.getByRole('button', { name: '再読み込み', exact: true }))
  await expect(header.getByRole('alert')).toHaveCount(0)
  // 消えた「再読み込み」の焦点は読み込みの知らせ（縮めると隠す部分）へ戻り、見出しは開いたまま。
  await expect(header.getByRole('status', { name: 'タイムラインの読み込み' })).toBeFocused()
  await waitForPageToSettle(page)
  await expect(header).not.toHaveAttribute('data-condensed')
  expect(await page.evaluate(() => (window as unknown as { reloadCondensedChanges: boolean[] }).reloadCondensedChanges)).toEqual([])
  await expectBelow(band, header)
  await expectColumnAttached(items, header)
})

/** ホイールで少しずつページの上端まで戻す（1 回ごとに描画を待つ）。 */
async function scrollToTopSlowly(page: Page) {
  for (let i = 0; i < 200 && await page.evaluate(() => window.scrollY) > 0; i++) {
    await page.mouse.wheel(0, -20)
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(resolve)))
  }
  await waitForPageToSettle(page)
}

/**
 * 内容の高さが変わったときのブラウザのふるまいを選ぶ。
 * 「既定のアンカー」は Chromium の既定（overflow-anchor: auto）のまま。アンカーの補正と列の戻しが二重にならないかを確かめる。
 */
async function applyAnchoring(page: Page, anchoring: typeof ANCHORINGS[number]) {
  if (anchoring === 'ページの位置を保つ') await keepPageOffsetOnResize(page)
}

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
  // locator.click() と同じく、2 描画続けて位置が変わらなくなってから押す。
  let box = await target.boundingBox()
  await expect.poll(async () => {
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    const now = await target.boundingBox()
    const stable = JSON.stringify(now) === JSON.stringify(box)
    box = now
    return stable
  }).toBe(true)
  expect(box).not.toBeNull()
  // 見た目だけ隠した操作（縮めた見出しの中の 1px の箱）は toBeVisible を通るので、箱の大きさと押す点の要素も確かめる。
  expect(box!.width).toBeGreaterThanOrEqual(8)
  expect(box!.height).toBeGreaterThanOrEqual(8)
  const x = box!.x + box!.width / 2
  const y = box!.y + box!.height / 2
  expect(await target.evaluate((element, point) => element.contains(document.elementFromPoint(point.x, point.y)), { x, y })).toBe(true)
  await page.mouse.click(x, y)
}

/**
 * 固定されて 1 行に縮めた調査の見出しを、利用者と同じく「全体を表示」で開く（Issue #546）。
 * 縮めるのは移動の 1〜2 描画あとなので、落ち着くのを待ってから確かめる。縮めていなければ何もしない。
 */
async function expandHeader(page: Page) {
  await waitForPageToSettle(page)
  const toggle = investigationHeader(page).getByRole('button', { name: '調査の見出しの全体を表示' })
  if (await toggle.count() === 0 || await toggle.getAttribute('aria-expanded') !== 'false') return
  await clickInPlace(page, toggle)
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await waitForPageToSettle(page)
}

async function selectStepInPlace(page: Page, name: string, via: 'Enter' | 'Space' | 'tap' = 'Enter') {
  const target = stepButton(page, name)
  if ((page.viewportSize()?.width ?? Infinity) <= 768) {
    if (via === 'tap') {
      await clickInPlace(page, stepMenuToggle(page))
      await expect(target).toBeInViewport({ ratio: 1 })
      await clickInPlace(page, target)
    } else {
      await stepMenuToggle(page).press('Enter')
      await target.press(via)
    }
  } else {
    await clickInPlace(page, target)
  }
}

const pageScrollOffset = (page: Page) => page.evaluate(() => ({ x: window.scrollX, y: window.scrollY }))

async function waitForPageToSettle(page: Page) {
  // フォーカスとレイアウトを反映したあと、遅れて走る位置合わせも含めて確認する。
  await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
  await page.waitForTimeout(300)
}

async function expectPageToStayAt(page: Page, before: Awaited<ReturnType<typeof pageScrollOffset>>) {
  await waitForPageToSettle(page)
  const after = await pageScrollOffset(page)
  expect(Math.abs(after.x - before.x)).toBeLessThanOrEqual(1)
  expect(Math.abs(after.y - before.y)).toBeLessThanOrEqual(1)
}

async function expectNearestShadow(row: Locator) {
  const { boxShadow, primary } = await row.evaluate((element) => {
    const reference = document.createElement('span')
    reference.style.position = 'absolute'
    reference.style.color = 'var(--color-primary)'
    element.append(reference)
    const primary = getComputedStyle(reference).color
    reference.remove()
    return { boxShadow: getComputedStyle(element).boxShadow, primary }
  })
  expect(boxShadow).toBe(`${primary} 0px 0px 0px 2px`)
}

/**
 * 対象を含む作業台の列が、固定の見出しのすぐ下に接していることを確かめる。
 * 範囲は timelineScroll.ts の ATTACHED_COLUMN_GAP と同じ（−2〜4px）。戻しすぎも見分ける。
 */
async function expectColumnAttached(target: Locator, header: Locator) {
  await waitForPageToSettle(target.page())
  const [columnTop, bar] = await Promise.all([
    // 列が無ければ（1 列の配置など）NaN になり、下の確かめで落ちる。
    target.evaluate((element) => element.closest('.timeline-workbench__column')?.getBoundingClientRect().top ?? Number.NaN),
    header.boundingBox(),
  ])
  expect(bar).not.toBeNull()
  const gap = columnTop - bar!.y - bar!.height
  expect(gap).toBeGreaterThanOrEqual(-2)
  expect(gap).toBeLessThanOrEqual(4)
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

    await expandHeader(page)
    await clickInPlace(page, investigationSteps(page).getByRole('button', { name: '出来事の一覧を見る' }))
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
  await expandHeader(page)
  await clickInPlace(page, investigationSteps(page).getByRole('button', { name: '起点付近へ移動' }))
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
  await clickInPlace(page, investigationSteps(page).getByRole('button', { name: '影響範囲と変更を見る' }))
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
