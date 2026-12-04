// 場面 timeline-section-groups: 条件の下の小見出しと、その下の折りたたみ欄、最後の「調査の保存と共有」を撮る。
export async function shots(page, { base, save }) {
  await page.goto(`${base}/#/timeline?range=1h`)
  await page.getByRole('list', { name: '出来事の一覧' }).waitFor()
  const now = page.getByRole('heading', { level: 2, name: '今起きていること（期間に関係なし）' })
  await now.waitFor()
  // 調査の見出しの下に「今起きていること」を出す。
  await now.evaluate((element) => {
    const header = document.querySelector('.timeline-investigation-header')
    if (!header) throw new Error('調査の見出しが見つかりません。')
    const inset = Number.parseFloat(getComputedStyle(header).top) + header.getBoundingClientRect().height
    window.scrollBy(0, element.getBoundingClientRect().top - inset - 8)
  })
  await page.waitForTimeout(500)
  await save('section-groups', page)
  // 最後のまとまり「調査の保存と共有」へ移動ボタンで移る
  await page.getByRole('list', { name: '調査の手順' }).getByRole('button', { name: '4 記録して共有' }).click()
  await page.waitForTimeout(500)
  await save('records', page)
}
