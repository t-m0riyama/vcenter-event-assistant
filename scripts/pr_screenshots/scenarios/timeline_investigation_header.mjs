// 場面 timeline-investigation-header。4 場面を 4 つの幅で撮る。
// 読み込みは 2 回（初期表示と注記の付いた応答）に抑え、幅だけを替える。
export async function shots(page, { base, save }) {
  const viewUrl = '**/api/incident-timeline/view'
  const header = page.getByRole('region', { name: '調査の見出し' })
  const steps = header.getByRole('list', { name: '調査の手順' })
  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const loadedItems = items.getByRole('list', { name: '出来事の一覧', exact: true })
    .or(items.getByText('この期間に出来事はありません。', { exact: true }))
  let scene = 0
  const reset = async () => {
    // ハッシュを移動してから再ロードすると、移動前の画面と再ロード後の画面が集計を重ねて送る。
    await page.goto(`${base}/?timeline-shot=${++scene}#/timeline?range=1h`)
    await loadedItems.waitFor()
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.mouse.move(0, 0)
  }
  const withNotices = async (route) => {
    const response = await route.fetch()
    if (!response.ok()) {
      await route.fulfill({ response })
      return
    }
    const view = await response.json()
    await route.fulfill({
      json: {
        ...view,
        truncated: true,
        total_items: Math.max(view.total_items + 1, 500),
        omitted_sources: [
          ...(view.omitted_sources ?? []).filter(({ source }) => source !== 'log'),
          { source: 'log', reason: 'row_limit' },
        ],
      },
    })
  }

  const sizes = [
    { width: 1280, height: 720 },
    { width: 1000, height: 800 },
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
  ]
  await reset()
  for (const { width, height } of sizes) {
    await page.setViewportSize({ width, height })
    const prefix = `${width}x${height}`
    await page.evaluate(() => window.scrollTo(0, 0))
    await save(`${prefix}-initial`, page)

    for (const { name, title, destination } of [
      { name: 'step-2', title: '2 手掛かりを見つける', destination: '件数の推移' },
      { name: 'step-3', title: '3 出来事で確かめる', destination: '出来事の一覧' },
    ]) {
      // 読み込み直さずに先頭へ戻す（読み込みを重ねるとサーバーの「短時間に操作が多すぎます」に当たる）
      await page.evaluate(() => window.scrollTo(0, 0))
      if (width <= 768) await header.locator('.timeline-investigation-header__menu > summary').click()
      await steps.getByRole('button', { name: new RegExp(`^${title}`) }).click()
      await page.getByRole('heading', { name: destination, exact: true }).and(page.locator(':focus')).waitFor()
      await page.mouse.move(0, 0)
      await save(`${prefix}-${name}`, page)
    }

  }

  await page.route(viewUrl, withNotices)
  try {
    await reset()
    await header.getByRole('button', { name: '詳しく', exact: true }).click()
    await header.getByRole('region', { name: '表示結果の注記' }).waitFor()
    for (const { width, height } of sizes) {
      await page.setViewportSize({ width, height })
      await page.evaluate(() => window.scrollTo(0, 0))
      await page.mouse.move(0, 0)
      await save(`${width}x${height}-notices-expanded`, page)
    }
  } finally {
    await page.unroute(viewUrl, withNotices)
  }
}
