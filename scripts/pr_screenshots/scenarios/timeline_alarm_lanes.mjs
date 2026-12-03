// 場面 timeline-alarm-lanes: 件数の俯瞰グラフと、その下の項目の印とアラームの帯。
export async function shots(page, { base, save }) {
  await page.goto(`${base}/#/timeline?range=1h`)
  const overview = page.locator('section.timeline-overview').first()
  await overview.waitFor()
  await overview.getByRole('region', { name: '期間中のアラームの帯' }).waitFor()
  await overview.evaluate((element) => element.scrollIntoView({ block: 'center' }))
  await page.waitForTimeout(800)
  await save('overview-lanes', overview)
  // 区間にフォーカスすると、帯の下に説明が出る（キーボードとタッチの利用者向け）
  const lanes = overview.getByRole('region', { name: '期間中のアラームの帯' })
  await lanes.getByRole('button').nth(1).focus()
  await page.waitForTimeout(300)
  await save('lanes-focused', lanes)
  // 項目の印にフォーカスすると、印の下に説明が出る
  const markers = overview.getByRole('region', { name: '時系列リストの項目の印' })
  await markers.getByRole('button').first().focus()
  await page.waitForTimeout(300)
  await save('markers-focused', markers)
}
