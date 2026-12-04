// 場面 timeline-item-filters。全行、重大・エラー・警告、0 行からの解除、未取得の種別を撮る。
export async function shots(page, { base, save }) {
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto(`${base}/#/timeline?range=1h`)
  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const filters = items.getByRole('group', { name: '出来事の一覧の絞り込み' })
  const all = filters.getByRole('button', { name: /^すべて（/ })
  const notable = filters.getByRole('button', { name: /^重大・エラー・警告（/ })
  const showItems = () => page.getByRole('list', { name: '調査の手順' })
    .getByRole('button', { name: '3 出来事で確かめる', exact: true }).click()

  await all.click()
  await items.getByRole('list', { name: '出来事の一覧' }).waitFor()
  await showItems()
  await save('all', page)

  await all.click()
  await notable.click()
  await items.getByRole('listitem').first().waitFor()
  await showItems()
  await save('notable', page)

  // シードの構成変更は demo-vm-01 と demo-esxi-01。demo-vm-02 には通常の操作がある。
  await page.goto(`${base}/#/timeline?range=1h&entity=demo-vm-02`)
  const config = filters.getByRole('button', { name: '構成変更（0）', exact: true })
  await config.waitFor()
  await filters.getByRole('button', { name: /^すべて（[1-9]\d*）$/ }).waitFor()
  await all.click()
  await config.click()
  await items.getByRole('button', { name: '絞り込みを解除（すべて）', exact: true }).waitFor()
  await showItems()
  await save('config-empty', page)

  await page.goto(`${base}/#/timeline?range=1h&sources=event,alert,metric`)
  await items.getByText('（ログは不明）', { exact: true }).waitFor()
  await all.click()
  await showItems()
  await save('unknown-logs', page)
}
