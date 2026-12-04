// 場面 timeline-workbench: 左右の列、強調後の一覧、開いたアラームのカードを表示範囲で撮る。
export async function shots(page, { base, save }) {
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto(`${base}/#/timeline?range=1h`)
  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  await items.getByRole('list', { name: '出来事の一覧' }).waitFor()
  // 開閉状態を引き継ぐ欄があるので、撮影する状態を明示する。
  await page.locator('.timeline-panel details').evaluateAll((details) => {
    for (const panel of details) panel.open = false
  })
  await page.getByRole('group', { name: '調査箇所への移動' })
    .getByRole('button', { name: '出来事の一覧を見る' }).click()
  await save('workbench', page)

  const markers = page.getByRole('region', { name: '重要な出来事と構成変更' })
  const buttons = markers.getByRole('button', { name: /一覧でこの .*行を強調/ })
  await buttons.first().waitFor()
  const grouped = buttons.filter({ has: page.locator('.timeline-item-marker__dot').filter({ hasText: /\d/ }) })
  const marker = await grouped.count() ? grouped.first() : buttons.first()
  await marker.click()
  await items.locator('.timeline-row--highlighted button:focus').waitFor()
  await save('highlighted-row', page)

  const alarms = page.locator('details.timeline-alarm-history')
  await alarms.evaluate((details) => { details.open = true })
  await alarms.locator('.alarm-history-card').first().waitFor()
  await page.getByRole('button', { name: /^選択期間のアラームを見る/ }).click()
  await save('alarm-cards', page)
}
