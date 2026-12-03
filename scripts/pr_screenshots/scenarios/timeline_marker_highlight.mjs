// 場面 timeline-marker-highlight: 件数付きのマーカーに触れて説明を出し、押して出来事の一覧の行を強調する。
export async function shots(page, { base, save }) {
  await page.goto(`${base}/#/timeline?range=1h`)
  const markers = page.getByRole('region', { name: '重要な出来事と構成変更' })
  await markers.waitFor()
  await markers.evaluate((element) => element.scrollIntoView({ block: 'center' }))
  // 2 行以上をまとめたマーカーを選ぶ。無ければ最初のマーカー
  const buttons = markers.getByRole('button')
  const labels = await buttons.evaluateAll((elements) => elements.map((element) => element.getAttribute('aria-label') ?? ''))
  const index = Math.max(0, labels.findIndex((label) => /この ([2-9]|\d{2,}) 行を強調/.test(label)))
  const marker = buttons.nth(index)
  await marker.hover()
  await page.waitForTimeout(400)
  // 説明の欄はマーカーの行の下にアラームの帯へ重ねて出す（領域の外）ので、見えている範囲を撮る
  await save('marker-tooltip', page)
  // 押すと、該当の行が強調され、最初の行へ移る
  await marker.click()
  await page.waitForTimeout(800)
  await save('list-highlighted', page)
}
