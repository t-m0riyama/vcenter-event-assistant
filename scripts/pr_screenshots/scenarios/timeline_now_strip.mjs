// 場面 timeline-now-strip: 調査条件の 2 段と「今起きていること」の帯。閉じた横並びと、片方を開いたときの全幅の表を撮る。
export async function shots(page, { base, save }) {
  for (const width of [1280, 900]) {
    await page.setViewportSize({ width, height: 720 })
    await page.goto(`${base}/#/timeline?range=1h`)
    await page.getByRole('list', { name: '出来事の一覧' }).waitFor()
    const now = page.getByRole('heading', { level: 2, name: '今起きていること（期間に関係なし）' })
    await now.waitFor()
    // 開閉の状態は読み込み直しても残るので、撮る前に直接決める
    const panels = page.locator('.timeline-now__panels > details')
    await panels.evaluateAll((items) => items.forEach((item) => { item.open = false }))
    await page.waitForTimeout(500)
    await save(`closed-${width}`, page)
    // 現在のアラームの欄だけを開く
    await panels.first().evaluate((item) => { item.open = true })
    await now.evaluate((element) => window.scrollTo(0, element.getBoundingClientRect().top + window.scrollY - 160))
    await page.waitForTimeout(500)
    await save(`open-${width}`, page)
  }
}
