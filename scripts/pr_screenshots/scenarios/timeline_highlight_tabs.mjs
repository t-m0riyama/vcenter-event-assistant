// 場面 timeline-highlight-tabs。手掛かりの両タブ、時刻順、期間全体に戻すボタンを撮る。
export async function shots(page, { base, save }) {
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto(`${base}/#/timeline?range=1h`)
  const highlights = page.getByRole('region', { name: '自動で見つけた手掛かり' })
  const heading = highlights.getByRole('heading', { level: 3, name: '自動で見つけた手掛かり' })
  const detection = highlights.getByRole('tab', { name: /^検知と変更/ })
  const comparison = highlights.getByRole('tab', { name: /^初出と平常比較/ })
  const picker = highlights.getByRole('combobox', { name: '手掛かりを探すアラーム' })
  const chronology = highlights.locator('.timeline-highlights__chronology')
  const showClueHeading = () => heading.evaluate((element) => {
    element.closest('.timeline-workbench__left').scrollTop = 0
    element.scrollIntoView({ block: 'start' })
  })

  await picker.locator('option').nth(1).waitFor({ state: 'attached' })
  await detection.click()
  await showClueHeading()
  await save('detection-and-changes', page)

  await comparison.click()
  await highlights.getByRole('tabpanel', { name: /^初出と平常比較/ }).waitFor()
  await showClueHeading()
  await save('first-seen-and-baseline', page)

  await detection.click()
  await chronology.locator('summary').click()
  await chronology.locator('ol > li').first().waitFor()
  await showClueHeading()
  await save('chronological-clues', page)

  await chronology.locator('summary').click()
  await picker.selectOption({ index: 1 })
  await highlights.getByRole('region', { name: 'アラームの手掛かり' }).waitFor()
  await highlights.getByRole('button', { name: '期間全体の手掛かりに戻す' }).waitFor()
  await showClueHeading()
  await save('selected-alarm', page)
}
