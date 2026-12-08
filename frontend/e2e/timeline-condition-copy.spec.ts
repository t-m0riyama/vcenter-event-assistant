import { expect, test, type Page, type Request } from './fixtures'
import { openMainTab } from './helpers'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/**
 * 「タイムラインの条件を使う」（Issue #549）。
 * 1. 押すと、タイムラインで読み込んだ期間・vCenter がそのタブに入り、1 回だけ読み込む。
 * 2. 押さなければ、各タブの条件は独立のまま。
 * 3. タイムラインは終わりを含まない。イベント・ログには 1ms 前を送り、グラフは 1ms 前の分（その分の 59 秒まで）にする。
 */
const VC = '11111111-1111-4111-8111-111111111111'
const FROM = '2026-03-22T00:00:00.000Z'
const TO = '2026-03-22T01:00:00.000Z'
const LABEL = 'タイムラインの条件を使う'
/** イベント・ログに送る終わり（タイムラインの終わりの 1ms 前）。 */
const TO_INCLUSIVE = '2026-03-22T00:59:59.999Z'

async function routeApis(page: Page) {
  await page.route('**/api/vcenters', (route) => route.fulfill({
    json: [{
      id: VC, name: 'e2e-copy-vc', host: 'vc.example.local', protocol: 'https', port: 443, username: 'operator',
      is_enabled: true, verify_ssl: true, created_at: '2026-12-08T00:00:00Z',
    }],
  }))
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: VIEW_RESPONSE_EXAMPLE }))
}

function captureRequests(page: Page, path: string) {
  const seen: URLSearchParams[] = []
  page.on('request', (request: Request) => {
    const url = new URL(request.url())
    if (url.pathname === path && request.method() === 'GET') seen.push(url.searchParams)
  })
  return seen
}

async function openLoadedTimeline(page: Page, entity = '') {
  await page.setViewportSize({ width: 1366, height: 768 })
  const params = new URLSearchParams({ from: FROM, to: TO, vcenter_id: VC })
  if (entity) params.set('entity', entity)
  await page.goto(`/#/timeline?${params}`)
  await expect(page.getByRole('button', { name: /VmPoweredOffEvent/ }).first()).toBeVisible()
}

async function pressWhenEnabled(page: Page) {
  const button = page.getByRole('button', { name: LABEL })
  await expect(button).toBeEnabled()
  await button.click()
}

/** 押した後に届いた要求を数える。少し待って、2 回目が来ないことも確かめる。 */
async function expectSingleLoad(seen: URLSearchParams[], before: number) {
  await expect.poll(() => seen.length).toBe(before + 1)
  await new Promise((r) => setTimeout(r, 500))
  expect(seen.length).toBe(before + 1)
  return seen[seen.length - 1]
}

test('押すと、イベント・ログ・グラフ・チャットにタイムラインの期間と vCenter が入り、1 回だけ読み込む', async ({ page }) => {
  await routeApis(page)
  const events = captureRequests(page, '/api/events')
  const logs = captureRequests(page, '/api/logs')
  const metrics = captureRequests(page, '/api/metrics')
  await openLoadedTimeline(page, 'esx-01')

  await openMainTab(page, 'イベント')
  await expect.poll(() => events.length).toBeGreaterThan(0)
  let before = events.length
  await pressWhenEnabled(page)
  const eventQuery = await expectSingleLoad(events, before)
  expect(eventQuery.get('vcenter_id')).toBe(VC)
  expect(eventQuery.get('from')).toBe(FROM)
  expect(eventQuery.get('to')).toBe(TO_INCLUSIVE)
  expect(eventQuery.get('entity_contains')).toBe('esx-01')
  await expect(page).toHaveURL(new RegExp(`#/events\\?.*vcenter_id=${VC}`))

  await openMainTab(page, 'ログ')
  await expect.poll(() => logs.length).toBeGreaterThan(0)
  before = logs.length
  await pressWhenEnabled(page)
  const logQuery = await expectSingleLoad(logs, before)
  expect(logQuery.get('vcenter_id')).toBe(VC)
  expect(logQuery.get('from')).toBe(FROM)
  expect(logQuery.get('to')).toBe(TO_INCLUSIVE)
  await expect(page.getByLabel('ログの操作').getByText('写した: 期間・vCenter ／ 写していない: 対象。')).toBeVisible()

  await openMainTab(page, 'グラフ')
  await expect.poll(() => metrics.length).toBeGreaterThan(0)
  before = metrics.length
  await pressWhenEnabled(page)
  const metricQuery = await expectSingleLoad(metrics, before)
  expect(metricQuery.get('vcenter_id')).toBe(VC)
  expect(metricQuery.get('from')).toBe(FROM)
  // グラフは分の単位。終わりは 1ms 前（00:59:59.999）の分の 59 秒まで（境目ちょうどの 01:00 は含めない）
  expect(metricQuery.get('to')).toBe('2026-03-22T00:59:59.000Z')

  await openMainTab(page, 'チャット')
  const chatPosts: string[] = []
  page.on('request', (request) => { if (request.method() === 'POST' && new URL(request.url()).pathname.startsWith('/api/chat')) chatPosts.push(request.url()) })
  await pressWhenEnabled(page)
  const chatBar = page.getByLabel('チャットの条件')
  await expect(chatBar.getByRole('combobox', { name: /vCenter/ })).toHaveValue(VC)
  await expect(page.locator('.chat-panel__range-row').getByText('写した: 期間・vCenter ／ 写していない: 対象。')).toBeVisible()
  expect(chatPosts).toHaveLength(0)
})

test('押さなければ、ほかのタブの条件はタイムラインに合わせて変わらない', async ({ page }) => {
  await routeApis(page)
  const events = captureRequests(page, '/api/events')
  await openLoadedTimeline(page)
  await openMainTab(page, 'イベント')
  await expect.poll(() => events.length).toBeGreaterThan(0)
  await expect(page.getByRole('button', { name: LABEL })).toBeEnabled()
  await new Promise((r) => setTimeout(r, 500))
  expect(events.every((query) => query.get('vcenter_id') === null)).toBe(true)
  expect(events.every((query) => query.get('from') !== FROM)).toBe(true)
  await expect(page).toHaveURL(/#\/events$/)
  await expect(page.getByRole('combobox', { name: /vCenter/ }).first()).toHaveValue('')
})

test('直近 N 時間（秒の端数がある期間）でも、タイムラインが読み込んだ端点を写す', async ({ page }) => {
  // 「今」を秒の端数がある時刻に固定する。タイムラインは今から直近 1 時間を読み込む
  await page.clock.setFixedTime(new Date('2026-03-22T01:00:30.250Z'))
  await routeApis(page)
  const timelineBodies: { from: string; to: string }[] = []
  page.on('request', (request: Request) => {
    if (new URL(request.url()).pathname === '/api/incident-timeline/view' && request.method() === 'POST') {
      timelineBodies.push(request.postDataJSON() as { from: string; to: string })
    }
  })
  const events = captureRequests(page, '/api/events')
  const metrics = captureRequests(page, '/api/metrics')
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto(`/#/timeline?${new URLSearchParams({ range: '1h', vcenter_id: VC })}`)
  await expect(page.getByRole('button', { name: /VmPoweredOffEvent/ }).first()).toBeVisible()
  const loaded = timelineBodies.at(-1)!
  expect(Date.parse(loaded.to)).toBe(Date.parse('2026-03-22T01:00:30.250Z'))
  expect(Date.parse(loaded.from)).toBe(Date.parse('2026-03-22T00:00:30.250Z'))

  await openMainTab(page, 'イベント')
  await expect.poll(() => events.length).toBeGreaterThan(0)
  let before = events.length
  await pressWhenEnabled(page)
  const eventQuery = await expectSingleLoad(events, before)
  expect(eventQuery.get('from')).toBe('2026-03-22T00:00:30.250Z')
  expect(eventQuery.get('to')).toBe('2026-03-22T01:00:30.249Z')

  await openMainTab(page, 'グラフ')
  await expect.poll(() => metrics.length).toBeGreaterThan(0)
  before = metrics.length
  await pressWhenEnabled(page)
  const metricQuery = await expectSingleLoad(metrics, before)
  // 始まりは分に切り捨て（最大 59 秒前から入る）、終わりは 1ms 前の分の 59 秒まで
  expect(metricQuery.get('from')).toBe('2026-03-22T00:00:00.000Z')
  expect(metricQuery.get('to')).toBe('2026-03-22T01:00:59.000Z')
})
