// 場面 timeline-alarm-lanes: 件数の推移グラフと、その下の重要な出来事と構成変更とアラームの帯。
export async function shots(page, { base, save }) {
  await page.goto(`${base}/#/timeline?range=1h`)
  const overview = page.locator('section.timeline-overview').first()
  await overview.waitFor()
  await overview.getByRole('region', { name: 'アラームが発生していた期間' }).waitFor()
  await overview.evaluate((element) => element.scrollIntoView({ block: 'center' }))
  await page.waitForTimeout(800)
  await save('overview-lanes', overview)
  // 区間にフォーカスすると、帯の下に説明が出る（キーボードとタッチの利用者向け）
  const lanes = overview.getByRole('region', { name: 'アラームが発生していた期間' })
  await lanes.getByRole('button').nth(1).focus()
  await page.waitForTimeout(300)
  await save('lanes-focused', lanes)
  // 重要な出来事と構成変更のマーカーにフォーカスすると、マーカーの下に説明が出る
  const markers = overview.getByRole('region', { name: '重要な出来事と構成変更' })
  await markers.getByRole('button').first().focus()
  await page.waitForTimeout(300)
  await save('markers-focused', markers)
}
