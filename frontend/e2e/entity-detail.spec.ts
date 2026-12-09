import { expect, test, type Page } from './fixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

const VC = '11111111-1111-4111-8111-111111111111'
const TIMELINE_HASH = `#/timeline?range=6h&vcenter_id=${VC}&entity_moid=host-10`
const ENTITY_HASH = `#/entity/${VC}/host-10`

const summary = {
  target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01', removed_at: null },
  vcenter: { id: VC, name: 'vc-main' },
  status: 'ok',
  last_success_at: '2026-12-09T00:00:00Z',
  recorded_since: '2026-12-01T00:00:00Z',
  last_seen_name: null,
}

async function mockApis(page: Page) {
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: VIEW_RESPONSE_EXAMPLE }))
  await page.route('**/api/entities/summary?*', (route) => route.fulfill({ json: summary }))
}

/** フォーカスが body に落ちていない（隠れたパネルの中でもない）ことを確かめる。 */
async function expectFocusVisible(page: Page) {
  await expect.poll(() => page.evaluate(() => {
    const el = document.activeElement
    if (el === null || el === document.body) return 'body'
    return el.closest('[hidden]') === null ? 'visible' : 'hidden'
  })).toBe('visible')
}

const heading = (page: Page) => page.getByRole('heading', { level: 2, name: '対象の詳細: esx-01（ホスト）' })
const tabNav = (page: Page) => page.getByRole('navigation', { name: 'メインタブ' })

test('タイムラインから入り、ブラウザの戻る・タブ・画面の「戻る」で行き来できる', async ({ page }) => {
  await mockApis(page)
  await page.goto(`/${TIMELINE_HASH}`)
  const target = page.getByRole('region', { name: '絞った対象の影響範囲と変更' })
  const link = target.getByRole('link', { name: '対象の詳細を開く' })
  await expect(link).toHaveAttribute('href', `${ENTITY_HASH}?range=6h`)
  await link.click()

  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}\\?range=6h$`))
  await expect(heading(page)).toBeFocused()
  await expect(page.getByRole('combobox', { name: '期間' })).toHaveValue('6h')
  // タブの並びには出さず、どのタブにも選択の印が無い
  await expect(tabNav(page).getByRole('button', { name: '対象の詳細' })).toHaveCount(0)
  await expect(tabNav(page).locator('[aria-current="page"]')).toHaveCount(0)

  // ブラウザの戻るでタイムラインへ、進むで詳細画面へ
  await page.goBack()
  await expect(page).toHaveURL(/#\/timeline\?/)
  await expect(tabNav(page).getByRole('button', { name: 'タイムライン' })).toHaveAttribute('aria-current', 'page')
  await page.goForward()
  await expect(heading(page)).toBeVisible()

  // 期間を変えても URL を書き換えるだけで、タイムラインのパネルは URL を奪わない
  await page.getByRole('combobox', { name: '期間' }).selectOption('1h')
  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}\\?range=1h$`))
  // 「書き換えられないこと」を確かめるので、待つ合図が無い。タイムラインの effect が走りきるだけの時間を置く
  await page.waitForTimeout(300)
  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}\\?range=1h$`))
  await expect(page.getByRole('link', { name: 'タイムラインで見る' })).toHaveAttribute('href', /range=1h/)

  // 画面の「戻る」は、入る直前の画面（タイムライン）へ
  await page.getByRole('button', { name: '戻る' }).click()
  await expect(page).toHaveURL(/#\/timeline\?/)
  await expect(tabNav(page).getByRole('button', { name: 'タイムライン' })).toHaveAttribute('aria-current', 'page')
  // 押したボタンは隠れた詳細画面に残る。フォーカスは移った先へ移す（body に落とさない）
  await expectFocusVisible(page)

  // 詳細画面からタブを押すと履歴に積む。ブラウザの戻るで詳細画面に帰れる
  await page.goBack()
  await expect(heading(page)).toBeVisible()
  await tabNav(page).getByRole('button', { name: 'イベント' }).click()
  await expect(page).toHaveURL(/#\/events$/)
  await page.goBack()
  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}\\?range=1h$`))
  await expect(heading(page)).toBeVisible()
  // ブラウザの戻るで入り直したときは、その直前の画面（イベント）が「戻る」の行き先になる
  await page.getByRole('button', { name: '戻る' }).click()
  await expect(page).toHaveURL(/#\/events$/)
  await expect(tabNav(page).getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page')
  await expectFocusVisible(page)
})

test('タイムライン（条件つき）→ 詳細画面 →「タイムライン」のタブで、タイムラインの条件が URL ごと戻る', async ({ page }) => {
  await mockApis(page)
  await page.goto(`/${TIMELINE_HASH}`)
  await expect(page).toHaveURL(/#\/timeline\?/)
  const conditions = new URL(page.url()).hash
  expect(conditions).toContain('entity_moid=host-10')
  await page.getByRole('region', { name: '絞った対象の影響範囲と変更' }).getByRole('link', { name: '対象の詳細を開く' }).click()
  await expect(heading(page)).toBeVisible()

  await tabNav(page).getByRole('button', { name: 'タイムライン' }).click()
  await expect(tabNav(page).getByRole('button', { name: 'タイムライン' })).toHaveAttribute('aria-current', 'page')
  await expect.poll(() => new URL(page.url()).hash).toBe(conditions)
  await expect(page.getByRole('region', { name: '絞った対象の影響範囲と変更' })).toBeVisible()
})

test('インシデントの詳細 → 詳細画面 →「インシデント」のタブで、詳細が開いたまま URL も詳細に戻る', async ({ page }) => {
  await mockApis(page)
  const title = `E2E 対象の詳細 ${Date.now()}`
  const created = await page.request.post('/api/incidents', {
    data: { title },
    headers: { 'X-Requested-With': 'XMLHttpRequest' },
  })
  expect(created.status()).toBe(201)
  const { incident: { id } } = (await created.json()) as { incident: { id: string } }

  await page.goto(`/#/incidents/${id}`)
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
  // 入口のリンクと同じく、ハッシュの代入で詳細画面へ移る
  await page.evaluate((hash) => { window.location.hash = hash }, ENTITY_HASH)
  await expect(heading(page)).toBeVisible()

  await tabNav(page).getByRole('button', { name: 'インシデント' }).click()
  await expect(page).toHaveURL(new RegExp(`#/incidents/${id}$`))
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
})

test('URL を新しいタブで開くと同じ対象を開き、「戻る」は概要へ移る', async ({ page, context }) => {
  await mockApis(page)
  const opened = await context.newPage()
  await mockApis(opened)
  await opened.goto(`/${ENTITY_HASH}`)
  await expect(heading(opened)).toBeVisible()
  await expect(opened.getByRole('group', { name: '対象の情報' })).toContainText('vc-main')
  await opened.getByRole('button', { name: '戻る' }).click()
  await expect(opened).toHaveURL(/#\/summary$/)
  await expect(tabNav(opened).getByRole('button', { name: /^概要/ })).toHaveAttribute('aria-current', 'page')
  await opened.close()
})

test('読めない URL では問い合わせず、理由を出す', async ({ page }) => {
  let requested = 0
  await page.route('**/api/entities/summary?*', (route) => {
    requested += 1
    return route.fulfill({ json: summary })
  })
  await page.goto('/#/entity/not-a-uuid/host-10')
  await expect(page.getByText('この URL では対象を開けません。vCenter の ID が UUID の形ではありません。')).toBeVisible()
  await expect(page).toHaveURL(/#\/entity\/not-a-uuid\/host-10$/)
  expect(requested).toBe(0)
})
