// 場面 timeline-alarm-clues: 帯の区間を押して、自動で見つけた手掛かりの対象をそのアラームにする。
export async function shots(page, { base, save }) {
  await page.goto(`${base}/#/timeline?range=1h`)
  const lanes = page.getByRole('region', { name: 'アラームが発生していた期間' })
  await lanes.waitFor()
  const highlights = page.locator('details.timeline-highlights').first()
  await highlights.waitFor()
  // 期間全体の手掛かり（選択欄が本文の先頭に出る）
  await highlights.evaluate((element) => { element.open = true })
  await highlights.evaluate((element) => element.scrollIntoView({ block: 'start' }))
  await page.waitForTimeout(500)
  // 要素だけを撮ると固定の見出しが上に重なるので、見えている範囲を撮る（page を渡すと fullPage にならない）。
  // details の scroll-margin-top で、選択欄が固定の操作バーの下に収まる
  await save('clues-whole-period', page)
  // 帯の区間を押すと、そのアラームを対象にして手掛かりへ移る
  await lanes.getByRole('button').first().click()
  await highlights.getByRole('region', { name: 'アラームの手掛かり' }).waitFor()
  await page.waitForTimeout(800)
  await save('clues-alarm', page)
}
