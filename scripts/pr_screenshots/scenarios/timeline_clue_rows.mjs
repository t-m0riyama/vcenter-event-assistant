// 場面 timeline-clue-rows。構成変更カードから一覧へ移り、右から左へ戻る。
export async function shots(page, { base, save }) {
  await page.setViewportSize({ width: 1280, height: 720 })
  const clues = page.getByRole('region', { name: '自動で見つけた手掛かり' })
  const change = clues.getByRole('region', { name: '構成変更', exact: true })
    .getByRole('listitem').filter({ hasText: 'VM の構成変更' }).filter({ hasText: 'demo-vm-01' })
  const action = change.getByRole('button', { name: /^一覧の(該当行を強調|行へ移動)/ })
  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const band = items.locator('.timeline-items__highlight')
  const returnToClue = band.getByRole('button', { name: '手掛かりに戻る', exact: true })
  const rowLink = items.locator('.timeline-row--highlighted')
    .getByRole('button', { name: '手掛かり: 構成変更', exact: true }).first()

  const reset = async () => {
    await page.goto(`${base}/#/timeline?range=1h`)
    await page.reload()
    await clues.getByRole('tab', { name: /^検知と変更/ }).click()
    await action.waitFor()
  }

  await reset()
  // 一覧の行から戻るのと同じ操作でカードを列の上に表示する。
  await action.click()
  await rowLink.click()
  await save('clue-card-action', page)

  await reset()
  await action.click()
  await returnToClue.waitFor()
  await save('highlighted-rows', page)

  await reset()
  await action.click()
  await rowLink.hover()
  await save('row-clue-link', page)

  await reset()
  await action.click()
  await returnToClue.click()
  await save('returned-to-clue', page)
}
