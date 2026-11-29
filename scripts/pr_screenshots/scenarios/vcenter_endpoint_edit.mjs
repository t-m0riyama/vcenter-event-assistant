// 場面 vcenter-endpoint-edit: 設定 > vCenter の編集行（プロトコル1行目、ホスト・ポート2行目）と保存／キャンセル。
export async function shots(page, { base, save }) {
  await page.goto(`${base}/#/settings/vcenters`)
  await page.getByRole('heading', { name: '登録' }).waitFor()
  await page.getByRole('button', { name: '編集' }).first().waitFor()
  await page.getByRole('button', { name: '編集' }).first().click()
  await page.locator('.vcenter-endpoint-edit').waitFor()
  await page.getByRole('button', { name: '保存' }).waitFor()
  await page.waitForTimeout(500)

  const table = page.locator('table:has(th:has-text("ホスト"))').first()
  await save('vcenters-edit', table)
  await save('endpoint-edit', page.locator('.vcenter-endpoint-edit').first())
}
