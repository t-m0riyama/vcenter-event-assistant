// 場面 timeline-entries。PR F2 の入口ごとの最初の表示を、1280×720 と 390px 幅で撮る。
// - 対象を絞る（vCenter と moid だけの URL）: 段 3 から始め、「影響範囲と変更を見る」を勧める。
// - 対象の候補（対象名だけの URL）: 条件の欄の下の候補と、影響範囲の欄の「候補から選ぶ」。
// - 出来事のマーカー（起点付きの URL）: マーカーを省いた低い形と、切り替えて出した形。
// - 保存結果（スナップショットの一覧から開く）: 段 1 から始め、「保存結果を確かめる」で詳細を開く。
// 読み込みは入口ごとに 1 回にし、幅を替えるときは読み直さない（重ねるとサーバーの「短時間に操作が多すぎます」に当たる）。
export async function shots(page, { base, save }) {
  const header = page.getByRole('region', { name: '調査の見出し' })
  const next = header.getByRole('group', { name: '次にすること' })
  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const overview = page.getByRole('region', { name: '件数の推移' })
  const conditions = page.getByRole('region', { name: 'タイムラインの条件' })
  const target = page.getByRole('region', { name: '絞った対象の影響範囲と変更' })
  const wide = () => page.setViewportSize({ width: 1280, height: 720 })
  const narrow = () => page.setViewportSize({ width: 390, height: 844 })
  const settle = async () => {
    await page.mouse.move(0, 0)
    await page.waitForTimeout(500)
  }
  const top = async () => {
    await page.evaluate(() => window.scrollTo(0, 0))
    await settle()
  }
  /** 固定の見出しの裏に隠れないよう、要素を画面の中ほどに出す。 */
  const center = async (locator) => {
    await locator.evaluate((element) => element.scrollIntoView({ block: 'center' }))
    await settle()
  }
  const loaded = async () => {
    try {
      await header.getByRole('status', { name: 'タイムラインの読み込み' }).filter({ hasText: /件の出来事を表示しています/ }).waitFor()
    } catch (error) {
      await save('debug', page)
      throw error
    }
  }
  const vcenters = await page.evaluate(async () => (await fetch('/api/vcenters')).json())
  // デモのシードを入れた vCenter（モックモードの既定の vCenter とは別）。
  const vcenterId = vcenters.find(({ name }) => name === 'screenshot-e2e-vc').id

  // 1. 対象を絞る: vCenter と moid だけの URL（起点なし）。
  await wide()
  await page.goto(`${base}/?entries=1#/timeline?range=1h&vcenter_id=${vcenterId}&entity=demo-vm-01&entity_moid=vm-9001`)
  await loaded()
  await next.getByRole('button', { name: '影響範囲と変更を見る', exact: true }).waitFor()
  await top()
  await save('target-initial', page)
  await center(target.getByRole('heading', { name: '絞った対象の影響範囲と変更' }))
  await save('target-section', page)
  await narrow()
  await top()
  await save('target-initial-390', page)

  // 2. 対象の候補: 対象名だけの URL（名前の部分一致で 1 つに決まらない）。
  await wide()
  await page.goto(`${base}/?entries=2#/timeline?range=1h&entity=demo`)
  await loaded()
  const candidates = conditions.getByRole('group', { name: '対象の候補' })
  await candidates.waitFor()
  await top()
  await save('candidates', page)
  await center(target.getByRole('heading', { name: '絞った対象の影響範囲と変更' }))
  await save('candidates-target', page)
  await narrow()
  await top()
  await next.getByRole('button', { name: '対象を選ぶ', exact: true }).click()
  await candidates.getByRole('button').first().and(page.locator(':focus')).waitFor()
  await settle()
  await save('candidates-390', page)

  // 3. 出来事のマーカー: 起点付きの URL は、マーカーを省いた低い形で始める。
  await wide()
  const anchor = new Date(Date.now() - 30 * 60_000).toISOString()
  await page.goto(`${base}/?entries=3#/timeline?range=1h&anchor=${encodeURIComponent(anchor)}`)
  await loaded()
  const toggle = overview.getByRole('button', { name: '出来事のマーカー' })
  await toggle.waitFor()
  await center(overview)
  await save('anchor-markers-hidden', page)
  await toggle.click()
  await page.getByRole('region', { name: '重要な出来事と構成変更' }).waitFor()
  await center(overview)
  await save('anchor-markers-shown', page)
  await narrow()
  await center(toggle)
  await save('anchor-markers-shown-390', page)
  await toggle.click()
  await center(toggle)
  await save('anchor-markers-hidden-390', page)

  // 4. 保存結果: スナップショットの一覧から開く（読み込みは増えない）。
  await wide()
  await top()
  await page.getByRole('button', { name: /スナップショット/ }).first().click()
  await page.getByRole('button', { name: /デモ: ホスト切断を調べたときのタイムライン/ }).first().click()
  await page.getByRole('note', { name: '保存結果を表示中' }).waitFor()
  await next.getByRole('button', { name: '保存結果を確かめる', exact: true }).waitFor()
  await top()
  await save('saved-initial', page)
  await next.getByRole('button', { name: '保存結果を確かめる', exact: true }).click()
  await page.getByRole('button', { name: '保存結果の詳細' }).and(page.locator('[aria-expanded="true"]')).waitFor()
  await settle()
  await save('saved-checked', page)
  await narrow()
  await top()
  await save('saved-checked-390', page)
}
