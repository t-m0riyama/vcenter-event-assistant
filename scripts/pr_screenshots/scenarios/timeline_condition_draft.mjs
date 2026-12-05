// 場面 timeline-condition-draft。PR G2 の条件の下書きと要確認を、1280×720 と 390px 幅で撮る。
// - 下書きの知らせ（調査の跡なし・あり）。跡ありでは、拡大中に期間を下書きしたときの添え書きも出る。
// - 拡大・起点で読み直したときの知らせ（状態の行に 1 行で畳む、決定 B）。
// - 「この条件で読み込む」のあとの要確認の見出しと、「詳しく」を開いた形。
// - 要確認のあとに拡大したとき（新しく出た拡大の知らせを状態の行に出す、決定 A）。
// - URL の取り込みで下書きを捨てた知らせ（次の読み込みが終わると消えるので、読み込みを止めて撮る）。
// 読み込みは操作ごとの 1 回だけにし、幅を替えるときは読み直さない（重ねるとサーバーの「短時間に操作が多すぎます」に当たる）。
export async function shots(page, { base, save }) {
  const header = page.getByRole('region', { name: '調査の見出し' })
  const overview = page.getByRole('region', { name: '件数の推移' })
  const conditions = page.getByRole('region', { name: 'タイムラインの条件' })
  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const markers = page.getByRole('region', { name: '重要な出来事と構成変更' })
  const status = header.getByRole('status', { name: 'タイムラインの読み込み' })
  const draft = conditions.getByRole('group', { name: '読み込んでいない条件の変更' })
  const wide = () => page.setViewportSize({ width: 1280, height: 720 })
  const narrow = () => page.setViewportSize({ width: 390, height: 844 })
  const settle = async () => {
    await page.mouse.move(0, 0)
    await page.waitForTimeout(500)
  }
  /** 固定の見出しの裏に隠れないよう、要素を見出しのすぐ下に出す。見出しを撮るときはページの先頭へ戻す。 */
  const show = async (locator) => {
    if (locator === header) await page.evaluate(() => window.scrollTo(0, 0))
    else {
      await locator.evaluate((element) => {
        const bottom = document.querySelector('.timeline-investigation-header')?.getBoundingClientRect().bottom ?? 0
        window.scrollBy(0, element.getBoundingClientRect().top - bottom - 16)
      })
    }
    await settle()
  }
  const headerHeight = async (name) => {
    const box = await header.boundingBox()
    console.log(`header-height ${name}: ${box ? box.height.toFixed(1) : 'none'}px`)
  }
  let loads = 0
  /** 読み込みを始める操作をして、終わるまで待つ。 */
  const load = async (action) => {
    loads += 1
    try {
      const response = page.waitForResponse((r) => r.url().includes('/api/incident-timeline/view') && r.request().method() === 'POST')
      response.catch(() => {})
      await action()
      const { status } = await response.then((r) => ({ status: r.status() }))
      if (status !== 200) throw new Error(`view の応答 ${status}`)
      await page.waitForFunction(() => document.querySelector('.timeline-results')?.getAttribute('aria-busy') === 'false')
      await header.getByRole('status', { name: 'タイムラインの読み込み' }).filter({ hasText: /件の出来事を表示しています/ }).waitFor()
    } catch (error) {
      await save(`debug-load-${loads}`, page)
      throw new Error(`読み込み ${loads} が終わらない: ${error}`)
    }
    await settle()
  }
  /** 390px では条件の欄が畳まれるので開く（開いたままにしても 1280px では変わらない）。 */
  const openConditions = async () => {
    const toggle = conditions.getByRole('button', { name: '条件を表示', exact: true })
    if (await toggle.isVisible()) await toggle.click()
  }
  /** 今の状態を 1280×720 と 390px で撮る（読み直さない）。 */
  const both = async (name, target, { conditionsOpen = false } = {}) => {
    await wide()
    await show(target)
    if (target === header) await headerHeight(name)
    await save(name, page)
    await narrow()
    if (conditionsOpen) await openConditions()
    await show(target)
    if (target === header) await headerHeight(`${name}-390`)
    await save(`${name}-390`, page)
    await wide()
  }

  await wide()
  await load(() => page.goto(`${base}/?draft=1#/timeline?range=1h`))
  await items.getByRole('list', { name: '出来事の一覧', exact: true }).waitFor()
  // 比べるため、知らせの無いときの見出しの高さも出す（撮らない）。
  await headerHeight('initial')
  await narrow()
  await settle()
  await headerHeight('initial-390')
  await wide()

  // 1. 調査の跡が無いときの下書き（開いた直後にプリセットを替えた）。
  await conditions.getByRole('button', { name: '直近 6 時間' }).click()
  await draft.waitFor()
  await both('draft-no-trace', draft, { conditionsOpen: true })
  // 390px の畳んだ要約に出る「読み込んでいない変更があります」。
  await narrow()
  const toggle = conditions.getByRole('button', { name: '条件を閉じる', exact: true })
  if (await toggle.isVisible()) await toggle.click()
  await show(conditions)
  await save('draft-collapsed-390', page)
  await wide()
  await conditions.getByRole('button', { name: '変更を取り消す' }).click()

  // 2. 行の「ここを起点にする」の 1 行の知らせ（要確認は付けない）。
  const firstRow = items.getByRole('listitem').first()
  await firstRow.getByRole('button').first().click()
  await load(() => firstRow.getByRole('button', { name: 'ここを起点にする' }).click())
  await status.filter({ hasText: '起点を付けて読み直しました。' }).waitFor()
  await both('anchor-notice', header)

  // 3. 調査の跡（開いた行・マーカーの強調）があるときの下書き。撮ったら取り消す。
  const labels = await markers.getByRole('button').evaluateAll((elements) => elements.map((element) => element.getAttribute('aria-label') ?? ''))
  const markerIndex = labels.findIndex((label) => label.startsWith('イベント '))
  if (markerIndex < 0) throw new Error(`イベントのマーカーが無い: ${labels.join(' / ')}`)
  await markers.getByRole('button').nth(markerIndex).click()
  await items.locator('.timeline-row--highlighted').first().waitFor()
  await conditions.getByRole('button', { name: '直近 24 時間' }).click()
  await draft.filter({ hasText: '（要確認）' }).waitFor()
  await both('draft-with-trace', draft, { conditionsOpen: true })
  await draft.getByRole('button', { name: '変更を取り消す' }).click()

  // 4. 件数の推移で拡大したときの 1 行の知らせ（要確認は付けない）。
  const chart = overview.getByRole('application', { name: /件数の推移グラフ/ })
  await load(async () => {
    // 全体を選んで拡大する（固定の期間になるので読み直す。1 本の棒だけだと 0 件になることがある）。
    await chart.focus()
    await chart.press('Home')
    await chart.press('Shift+End')
    await chart.press('Enter')
  })
  await status.filter({ hasText: '拡大した期間で読み直しました。' }).waitFor()
  await both('zoom-notice', header)
  await conditions.getByRole('button', { name: '直近 24 時間' }).click()
  await draft.waitFor()

  // 5. 「この条件で読み込む」のあとの要確認の見出し。
  await load(() => draft.getByRole('button', { name: 'この条件で読み込む' }).click())
  await status.filter({ hasText: /の段は要確認です。/ }).waitFor()
  await both('stale-header', header)
  const details = header.getByRole('button', { name: '詳しく', exact: true })
  await details.click()
  await header.getByRole('region', { name: '表示結果の注記' }).getByText(/の段の結果は前と変わっています。/).waitFor()
  await both('stale-details', header)
  await details.click()

  // 5b. 要確認のあとに拡大すると、状態の行は新しく出た拡大の知らせになる（要確認の段は残る）。
  await load(async () => {
    // 全体を選んで拡大する（固定の期間になるので読み直す。1 本の棒だけだと 0 件になることがある）。
    await chart.focus()
    await chart.press('Home')
    await chart.press('Shift+End')
    await chart.press('Enter')
  })
  await status.filter({ hasText: '拡大した期間で読み直しました。' }).waitFor()
  await both('stale-then-zoom', header)

  // 6. 下書きのまま戻る・共有リンクなどで別の条件の URL を開くと、下書きを捨てて知らせる。
  await conditions.getByRole('button', { name: '直近 1 時間' }).click()
  await draft.waitFor()
  let release = () => {}
  const held = new Promise((resolve) => { release = resolve })
  await page.route('**/api/incident-timeline/view', async (route) => {
    await held
    await route.continue()
  }, { times: 1 })
  const discarded = conditions.getByRole('status').filter({ hasText: '読み込んでいなかった変更を捨てました' })
  const reloaded = load(async () => {
    await page.evaluate(() => { window.location.hash = '#/timeline?range=6h' })
    await discarded.waitFor()
    await both('draft-discarded', discarded.locator('..'), { conditionsOpen: true })
    release()
  })
  await reloaded
  // 読み込みが終わったら消える。
  await discarded.waitFor({ state: 'detached' })
}
