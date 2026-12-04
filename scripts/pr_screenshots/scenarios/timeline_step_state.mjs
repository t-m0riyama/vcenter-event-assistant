// 場面 timeline-step-state。段の状態（「（済み）」など）と「次にすること」を 1280×720 で撮り、最後に 390px 幅でも撮る。
// 撮るたびに調査の見出しの高さを出力する（段が替わっても変わらないことを確かめる）。
// 読み込みは 2 回（直接開く・起点付き）に抑える（重ねるとサーバーの「短時間に操作が多すぎます」に当たる）。
export async function shots(page, { base, save }) {
  await page.setViewportSize({ width: 1280, height: 720 })
  const header = page.getByRole('region', { name: '調査の見出し' })
  const steps = header.getByRole('list', { name: '調査の手順' })
  const next = header.getByRole('group', { name: '次にすること' })
  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const markers = page.getByRole('region', { name: '重要な出来事と構成変更' })
  const stepButton = (name) => steps.getByRole('button', { name: new RegExp(`^${name}`) })
  const settle = async () => {
    await page.mouse.move(0, 0)
    await page.waitForTimeout(500)
  }
  const shot = async (name) => {
    const box = await header.boundingBox()
    console.log(`header-height ${name}: ${box ? box.height.toFixed(1) : 'none'}px`)
    await save(name, page)
  }

  // 1. 直接開いた初期表示: 段 2 から始め、「件数の推移を見る」を勧める。
  await page.goto(`${base}/?step-state=1#/timeline?range=1h`)
  await items.getByRole('list', { name: '出来事の一覧', exact: true }).waitFor()
  await next.getByRole('button').first().waitFor()
  await page.evaluate(() => window.scrollTo(0, 0))
  await settle()
  await shot('direct-initial')

  // 2. 段 2 の操作（件数の推移を見る・マーカーで強調）のあと: 段 2 が「（済み）」。
  await steps.getByRole('button', { name: '件数の推移を見る', exact: true }).click()
  await markers.getByRole('button').first().click()
  await items.locator('.timeline-row--highlighted').first().waitFor()
  await stepButton('2 手掛かりを見つける').click()
  await page.getByRole('heading', { name: '件数の推移', exact: true }).and(page.locator(':focus')).waitFor()
  await settle()
  await shot('step2-done')

  // 3. 段 3 で確かめていた行に戻った直後（行は一覧の中央、強調の帯と見出しの下）。
  await items.evaluate((element) => { element.scrollTop = 0 })
  await stepButton('3 出来事で確かめる').click()
  await items.locator('.timeline-row--highlighted button:focus').first().waitFor()
  await settle()
  await shot('step3-returned-row')

  // 4. 起点付きで開いた初期表示: 段 3 から始め、「起点付近へ移動」を勧める。
  const anchor = new Date(Date.now() - 30 * 60_000).toISOString()
  await page.goto(`${base}/?step-state=2#/timeline?range=1h&anchor=${encodeURIComponent(anchor)}`)
  await items.getByRole('list', { name: '出来事の一覧', exact: true }).waitFor()
  await next.getByRole('button', { name: '起点付近へ移動', exact: true }).waitFor()
  await page.evaluate(() => window.scrollTo(0, 0))
  await settle()
  await shot('anchor-initial')

  // 5. 390px 幅（4 段は 2 列、次にすることは文とボタンの 2 行）。読み込みは増やさない。
  await page.setViewportSize({ width: 390, height: 844 })
  await page.evaluate(() => window.scrollTo(0, 0))
  await settle()
  await shot('anchor-initial-390')
}
