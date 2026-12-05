// shoot.mjs が明暗の両テーマで呼ぶ。幅だけを変えるときは同じ応答を使う。
export async function shots(page, { base, theme, save }) {
  const viewUrl = '**/api/incident-timeline/view'
  const header = page.getByRole('region', { name: '調査の見出し' })
  const loading = header.getByRole('status', { name: 'タイムラインの読み込み' })
  const notice = header.getByRole('status', { name: '条件変更の知らせ' })
  const results = page.locator('.timeline-results')
  const overview = page.getByRole('region', { name: '件数の推移' })
  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const target = page.getByRole('region', { name: '絞った対象の影響範囲と変更' })
  const widths = [
    { width: 1023, height: 900 },
    { width: 768, height: 1024 },
  ]
  const phone = { width: 390, height: 844 }
  const show = async (locator) => {
    await locator.evaluate((element) => {
      const bottom = document.querySelector('.timeline-investigation-header').getBoundingClientRect().bottom
      window.scrollBy(0, element.getBoundingClientRect().top - bottom - 12)
    })
  }
  const shoot = async (name, locator) => {
    if (locator) await show(locator)
    else await page.evaluate(() => window.scrollTo(0, 0))
    await page.mouse.move(0, 0)
    await save(name, page)
  }
  const headerShot = async (name) => {
    await page.evaluate(() => window.scrollTo(0, 0))
    const box = await header.boundingBox()
    console.log(`header-height ${theme}-${name}: ${box.height.toFixed(1)}px`)
    await shoot(name)
  }
  const loaded = async (action) => {
    const response = page.waitForResponse((res) => res.url().endsWith('/api/incident-timeline/view') && res.request().method() === 'POST')
    await action()
    const status = (await response).status()
    if (status !== 200) throw new Error(`${viewUrl}: HTTP ${status}`)
    await page.waitForFunction(() => document.querySelector('.timeline-results')?.getAttribute('aria-busy') === 'false')
    await loading.filter({ hasText: /件の出来事を表示しています/ }).waitFor()
  }
  const open = (key, params) => loaded(() => page.goto(`${base}/?timeline-narrow=${key}#/timeline?${params}`))
  const order = async (first, second) => {
    const secondElement = await second.elementHandle()
    try {
      if (!await first.evaluate((element, after) => Boolean(element.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING), secondElement)) {
        throw new Error('作業台の並びが想定と違います。')
      }
    } finally {
      await secondElement.dispose()
    }
  }

  await page.setViewportSize(phone)
  await open('direct', 'range=1h')
  await headerShot('header-no-notice-390')
  for (const size of widths) {
    await page.setViewportSize(size)
    await order(overview, items)
    await shoot(`direct-order-${size.width}`, results)
  }
  await page.setViewportSize(phone)
  const graph = overview.getByRole('application', { name: '件数の推移グラフ' })
  await loaded(async () => {
    await graph.press('Home')
    await graph.press('Shift+End')
    await graph.press('Enter')
  })
  await notice.filter({ hasText: '拡大した期間で読み直しました。' }).waitFor()
  await headerShot('header-with-notice-390')
  await header.getByRole('button', { name: '詳しく', exact: true }).click()
  await header.getByRole('region', { name: '表示結果の注記' }).waitFor()
  await shoot('header-notice-details-390')

  const vcenters = await page.evaluate(async () => (await fetch('/api/vcenters')).json())
  const vcenterId = vcenters.find(({ name }) => name === 'screenshot-e2e-vc').id
  await open('target', new URLSearchParams({ range: '1h', vcenter_id: vcenterId, entity: 'demo-vm-01', entity_moid: 'vm-9001' }))
  await target.and(page.locator('[data-entry-emphasis="true"]')).waitFor()
  for (const size of widths) {
    await page.setViewportSize(size)
    await order(target, overview)
    await shoot(`target-order-${size.width}`, target)
  }

  const anchor = new Date(Date.now() - 30 * 60_000).toISOString()
  await open('anchor', new URLSearchParams({ range: '1h', anchor }))
  const nearest = items.locator('[data-entry-emphasis="true"]').filter({ hasText: '起点に最も近い' })
  await nearest.waitFor()
  for (const size of widths) {
    await page.setViewportSize(size)
    await order(items, overview)
    await shoot(`anchor-order-${size.width}`, results)
    await shoot(`anchor-row-${size.width}`, nearest)
  }

  const snapshots = page.getByRole('region', { name: 'スナップショット', exact: true })
  await snapshots.getByRole('button', { name: 'スナップショット', exact: true }).click()
  await snapshots.getByRole('button', { name: 'デモ: ホスト切断を調べたときのタイムライン', exact: true }).click()
  await header.locator('[data-entry-emphasis="true"]').getByRole('note', { name: '保存結果を表示中' }).waitFor()
  await page.setViewportSize(phone)
  await shoot('saved-notice-390')
  for (const size of widths) {
    await page.setViewportSize(size)
    await order(items, overview)
    await shoot(`saved-order-${size.width}`, results)
  }
}
