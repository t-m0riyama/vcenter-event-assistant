// 場面 timeline-section-groups: 条件の下の小見出しと、その下の折りたたみ欄、最後の「調査の保存と共有」を撮る。
export async function shots(page, { base, save }) {
  await page.goto(`${base}/#/timeline?range=1h`)
  await page.getByRole('list', { name: '出来事の一覧' }).waitFor()
  const now = page.getByRole('heading', { level: 2, name: '今起きていること（期間に関係なし）' })
  await now.waitFor()
  // 固定の移動ボタンの下に、「今起きていること」の小見出しが来るように少し上を空けて移る
  await now.evaluate((element) => window.scrollTo(0, element.getBoundingClientRect().top + window.scrollY - 160))
  await page.waitForTimeout(500)
  await save('section-groups', page)
  // 最後のまとまり「調査の保存と共有」へ移動ボタンで移る
  await page.getByRole('group', { name: '調査箇所への移動' }).getByRole('button', { name: '保存と共有へ' }).click()
  await page.waitForTimeout(500)
  await save('records', page)
}
