// 場面 timeline-section-groups: 条件の下の 2 つの小見出しと、その下の折りたたみ欄を撮る。
export async function shots(page, { base, save }) {
  await page.goto(`${base}/#/timeline?range=1h`)
  await page.getByRole('list', { name: '出来事の一覧' }).waitFor()
  const now = page.getByRole('heading', { level: 2, name: 'いまの状態（期間に関係なし）' })
  await now.waitFor()
  // 固定の移動ボタンの下に、いまの状態の小見出しが来るように少し上を空けて移る
  await now.evaluate((element) => window.scrollTo(0, element.getBoundingClientRect().top + window.scrollY - 160))
  await page.waitForTimeout(500)
  await save('section-groups', page)
}
