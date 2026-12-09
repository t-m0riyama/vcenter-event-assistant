import type { Page } from '@playwright/test'

import { expect, test } from './fixtures'

/** 横断検索（Issue #552）。候補は `/api/search` を差し替えて決め、行き先の画面は本物のサーバーで開く。 */

const VC = '11111111-1111-4111-8111-111111111111'
const INCIDENT = '33333333-3333-4333-8333-333333333333'

const RESPONSE = {
  query: 'db',
  entities: {
    items: [
      { vcenter_id: VC, vcenter_name: 'vc-a', moid: 'vm-42', entity_type: 'VirtualMachine', name: 'db-01', removed_at: null },
      { vcenter_id: VC, vcenter_name: 'vc-a', moid: 'host-7', entity_type: 'HostSystem', name: 'db-host', removed_at: '2026-12-01T00:00:00Z' },
    ],
    total: 2,
  },
  event_types: { items: [{ event_type: 'DbTestEvent', description: 'テスト用の種別' }], total: 1 },
  incidents: { items: [{ id: INCIDENT, title: 'db の障害', status: 'open', updated_at: '2026-12-01T00:00:00Z' }], total: 1 },
}

async function mockSearch(page: Page): Promise<string[]> {
  const queries: string[] = []
  await page.route('**/api/search?*', (route) => {
    queries.push(new URL(route.request().url()).searchParams.get('q') ?? '')
    return route.fulfill({ json: RESPONSE })
  })
  return queries
}

/** フォーカスがあるのが、指定したタブのパネルの見出し（h2）か。 */
async function focusedPanelHeading(page: Page): Promise<string | null> {
  return page.evaluate(() => {
    const el = document.activeElement
    if (el === null || el.tagName !== 'H2') return null
    return el.closest('[data-main-tab-panel]')?.getAttribute('data-main-tab-panel') ?? null
  })
}

test('/ で欄へ移り、候補を ↓ と Enter で開くと、その対象のタイムラインへ移って見出しにフォーカスが移る', async ({ page }) => {
  const queries = await mockSearch(page)
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto('/#/summary')
  const input = page.getByRole('combobox', { name: '横断検索' })
  await expect(input).toBeVisible()
  await expect(page.getByRole('button', { name: '検索を開く' })).toBeHidden()

  await page.locator('body').press('/')
  await expect(input).toBeFocused()
  await expect(input).toHaveValue('')
  await page.keyboard.type('db')
  const listbox = page.getByRole('listbox', { name: '検索結果' })
  await expect(listbox.getByRole('option')).toHaveCount(4)
  expect(queries).toEqual(['db'])
  await expect(listbox.getByRole('group', { name: /^対象/ })).toBeVisible()
  await expect(listbox.getByRole('option').nth(1)).toContainText('削除済み')

  await page.keyboard.press('ArrowDown')
  await expect(listbox.getByRole('option').first()).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('link', { name: 'db-01 の詳細を開く' })).toHaveAttribute('href', `#/entity/${VC}/vm-42`)
  await page.keyboard.press('Enter')

  await expect(page).toHaveURL(/#\/timeline\?/)
  const params = new URL(page.url().replace('#/timeline', '/timeline')).searchParams
  expect(params.get('vcenter_id')).toBe(VC)
  expect(params.get('entity_moid')).toBe('vm-42')
  expect(params.get('entity')).toBe('db-01')
  expect(params.get('range')).toBe('24h')
  await expect(listbox).toBeHidden()
  await expect.poll(() => focusedPanelHeading(page)).toBe('timeline')

  // 履歴に積むので、ブラウザの戻るで元の画面へ帰れる
  await page.goBack()
  await expect(page).toHaveURL(/#\/summary$/)
})

test('Shift+Enter で対象の詳細、種別はイベント一覧（すべての vCenter・最小スコア 0）、インシデントは詳細を開く', async ({ page }) => {
  await mockSearch(page)
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto('/#/summary')
  const input = page.getByRole('combobox', { name: '横断検索' })
  await expect(input).toBeVisible()

  await page.keyboard.press('Control+k')
  await expect(input).toBeFocused()
  await page.keyboard.type('db')
  await expect(page.getByRole('listbox', { name: '検索結果' }).getByRole('option')).toHaveCount(4)
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Shift+Enter')
  await expect(page).toHaveURL(new RegExp(`#/entity/${VC}/vm-42$`))
  // 詳細画面は読み込みを終えると自分の見出しへフォーカスを移すので、それを待ってから次を探す
  await expect.poll(() => focusedPanelHeading(page)).toBe('entity')
  await expect(page.getByRole('heading', { name: /^対象の詳細/ })).toBeVisible()
  await page.waitForLoadState('networkidle')

  const eventsRequest = page.waitForRequest((req) => {
    const url = new URL(req.url())
    return url.pathname === '/api/events' && url.searchParams.get('event_type_contains') === 'DbTestEvent'
  })
  await page.keyboard.press('Control+k')
  await page.keyboard.type('db')
  await page.getByRole('listbox', { name: '検索結果' }).getByRole('option', { name: /DbTestEvent/ }).click()
  await expect(page).toHaveURL(/#\/events\?event_type=DbTestEvent&min_score=0$/)
  const request = new URL((await eventsRequest).url())
  expect(request.searchParams.get('min_score')).toBe('0')
  expect(request.searchParams.has('vcenter_id')).toBe(false)
  expect(request.searchParams.has('from')).toBe(false)
  await expect(page.getByLabel('種別（含む）')).toHaveValue('DbTestEvent')
  // イベントのタブには見出し（h2）が無いので、待たずにタブのボタンへフォーカスを移す
  await expect(page.getByRole('navigation', { name: 'メインタブ' }).getByRole('button', { name: 'イベント' })).toBeFocused({ timeout: 1000 })

  // 文字を入れる欄にいる間の / は奪わない（種別の欄は「絞り込み条件」を開くと見える）
  await page.getByText('絞り込み条件', { exact: true }).click()
  await expect(page.getByLabel('種別（含む）')).toBeVisible()
  await page.getByLabel('種別（含む）').focus()
  await page.keyboard.press('/')
  await expect(page.getByLabel('種別（含む）')).toHaveValue('DbTestEvent/')
  await expect(input).not.toBeFocused()

  // 同じ種別を選び直すと（URL が変わらなくても）、書き換えた絞り込みを種別だけに戻す
  await page.keyboard.press('Control+k')
  await page.keyboard.type('db')
  await page.getByRole('listbox', { name: '検索結果' }).getByRole('option', { name: /DbTestEvent/ }).click()
  await expect(page.getByLabel('種別（含む）')).toHaveValue('DbTestEvent')

  await page.keyboard.press('Control+k')
  await page.keyboard.type('db')
  await expect(page.getByRole('listbox', { name: '検索結果' }).getByRole('option')).toHaveCount(4)
  await page.keyboard.press('ArrowUp')
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(new RegExp(`#/incidents/${INCIDENT}$`))
})

test('本物の API で問い合わせ、一致が無ければそう知らせる', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto('/#/summary')
  const response = page.waitForResponse((res) => new URL(res.url()).pathname === '/api/search')
  await page.getByRole('combobox', { name: '横断検索' }).fill('e2e-no-such-name')
  expect((await response).status()).toBe(200)
  await expect(page.getByText('「e2e-no-such-name」に一致するものはありません')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByText('「e2e-no-such-name」に一致するものはありません')).toBeHidden()
})

test('狭い幅では虫眼鏡のボタンで欄をヘッダーの行に重ねて出し、ヘッダーの高さは変えない', async ({ page }) => {
  await mockSearch(page)
  await page.setViewportSize({ width: 768, height: 768 })
  await page.goto('/#/summary')
  const header = page.locator('header.header')
  const open = page.getByRole('button', { name: '検索を開く' })
  const input = page.getByRole('combobox', { name: '横断検索' })
  await expect(open).toBeVisible()
  // データ保持の行は設定を読んでから出るので、それを待って測る
  await expect(page.locator('.retention-hint')).toBeVisible()
  const before = await header.boundingBox()
  await expect(input).toBeHidden()
  const size = await open.boundingBox()
  expect(size!.width).toBeGreaterThanOrEqual(44)
  expect(size!.height).toBeGreaterThanOrEqual(44)

  await open.click()
  await expect(input).toBeVisible()
  await expect(input).toBeFocused()
  expect((await header.boundingBox())!.height).toBe(before!.height)
  // 欄はヘッダーの行に重ねる（画面全体を覆わない）
  const row = (await page.locator('.header__row').boundingBox())!
  const field = (await input.boundingBox())!
  expect(field.height).toBe(44)
  expect(field.y).toBeGreaterThanOrEqual(row.y)
  expect(field.y + field.height).toBeLessThanOrEqual(row.y + row.height + 0.5)
  expect(field.x).toBeGreaterThanOrEqual(row.x)
  expect(field.x + field.width).toBeLessThanOrEqual(row.x + row.width + 0.5)
  await page.keyboard.type('db')
  await expect(page.getByRole('listbox', { name: '検索結果' }).getByRole('option')).toHaveCount(4)
  const noHorizontalScroll = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)
  expect(noHorizontalScroll).toBe(true)
  await page.keyboard.press('Escape')
  await page.keyboard.press('Escape')
  await page.keyboard.press('Escape')
  await expect(input).toBeHidden()
  await expect(open).toBeFocused()

  // ショートカットでも重ねて出す
  await page.locator('body').press('/')
  await expect(input).toBeVisible()
  await expect(input).toBeFocused()
})
