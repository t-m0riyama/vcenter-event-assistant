// 場面 timeline-highlight-lifetime。PR G1 の強調の寿命を、1280×720 と 390px 幅で撮る。
// - マーカーで強調 → 件数の推移を拡大 → 「絞り込み前の期間に戻す」で強調が戻る。
// - 種別を外して 1 行も当たらないときの帯（「条件を変えたため…」）。種別を戻すと強調も戻る。
// - 「出来事のマーカー」を省いたときの、帯の出どころ（「件数の推移のマーカー（…）」）。
// 読み込みは操作ごとの 1 回だけにし、幅を替えるときは読み直さない（重ねるとサーバーの「短時間に操作が多すぎます」に当たる）。
export async function shots(page, { base, save }) {
  const header = page.getByRole('region', { name: '調査の見出し' })
  const overview = page.getByRole('region', { name: '件数の推移' })
  const conditions = page.getByRole('region', { name: 'タイムラインの条件' })
  const markers = page.getByRole('region', { name: '重要な出来事と構成変更' })
  const banner = page.getByRole('status', { name: 'マーカーの強調' })
  const wide = () => page.setViewportSize({ width: 1280, height: 720 })
  const narrow = () => page.setViewportSize({ width: 390, height: 844 })
  const settle = async () => {
    await page.mouse.move(0, 0)
    await page.waitForTimeout(500)
  }
  /** 固定の見出しの裏に隠れないよう、要素を画面の中ほどに出す。 */
  const center = async (locator) => {
    await locator.evaluate((element) => element.scrollIntoView({ block: 'center' }))
    await settle()
  }
  let loads = 0
  /** 読み込みを始める操作をして、終わるまで待つ。 */
  const load = async (action) => {
    loads += 1
    try {
      const response = page.waitForResponse((r) => r.url().includes('/api/incident-timeline/view') && r.request().method() === 'POST')
      // 操作が失敗したときに、待っている応答の失敗を取りこぼさない。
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
  /** 帯の文言を待つ。待てなければ、そのときの画面と帯の文言を残して止める。 */
  const bannerShows = async (hasText) => {
    try {
      await banner.filter({ hasText }).waitFor({ timeout: 10_000 })
    } catch (error) {
      await save('debug-banner', page)
      throw new Error(`帯が ${hasText} にならない（今: ${await banner.textContent()}、${await header.getByRole('status', { name: 'タイムラインの読み込み' }).textContent()}）: ${error}`)
    }
  }
  /** 今の状態を 1280×720 と 390px で撮る（読み直さない）。 */
  const both = async (name, target) => {
    await wide()
    await center(target)
    await save(name, page)
    await narrow()
    await center(target)
    await save(`${name}-390`, page)
    await wide()
  }

  await wide()
  await load(() => page.goto(`${base}/?lifetime=1#/timeline?range=1h`))
  await markers.waitFor()
  // イベントのレーンで 2 行以上をまとめたマーカーを選ぶ。無ければイベントの最初のマーカー
  const buttons = markers.getByRole('button')
  const labels = await buttons.evaluateAll((elements) => elements.map((element) => element.getAttribute('aria-label') ?? ''))
  let index = labels.findIndex((label) => /^イベント .*この ([2-9]|\d{2,}) 行を強調/.test(label))
  if (index < 0) index = labels.findIndex((label) => label.startsWith('イベント '))
  if (index < 0) throw new Error(`イベントのマーカーが無い: ${labels.join(' / ')}`)
  const marker = buttons.nth(index)
  // 印の時間帯の始まり（説明の「始まり ～ 終わり」）。件数の推移で同じ時刻から始まる棒を選んで拡大する。
  const rangeStart = labels[index].match(/、(.+?) ～ /)?.[1]
  if (!rangeStart) throw new Error(`印の時間帯が読めない: ${labels[index]}`)

  // 1. マーカーで強調する。
  await marker.click()
  await bannerShows(/行を強調しています/)
  await both('marker-highlighted', banner)

  // 2. 件数の推移でその棒を拡大する。
  const chart = overview.getByRole('application', { name: /件数の推移グラフ/ })
  await load(async () => {
    await chart.focus()
    const announce = chart.locator('.timeline-overview__announce')
    for (let i = 0; ; i += 1) {
      await chart.press('ArrowRight')
      const text = (await announce.textContent()) ?? ''
      if (text.startsWith(rangeStart)) break
      if (i > 500) throw new Error(`${rangeStart} から始まる棒が無い（最後: ${text}）`)
    }
    await chart.press('Enter')
  })
  await bannerShows(/行を強調しています/)
  await both('zoomed', banner)

  // 3. 「絞り込み前の期間に戻す」で、拡大前の強調が戻る。
  await load(() => page.getByRole('button', { name: '絞り込み前の期間に戻す' }).click())
  await bannerShows(/行を強調しています/)
  await both('restored', banner)

  // 4. 種別からイベントを外すと、強調していた行が一覧から無くなり、帯で知らせる。
  const eventSource = conditions.getByRole('checkbox', { name: 'イベント', exact: true })
  // 条件の欄の変更は下書きになるので、「この条件で読み込む」で読み込む（G2）。
  const commit = () => conditions.getByRole('button', { name: 'この条件で読み込む' }).click()
  await load(async () => {
    await eventSource.uncheck()
    await commit()
  })
  await bannerShows('条件を変えたため、強調していた行は一覧にありません。')
  await both('missing-banner', banner)

  // 5. 「出来事のマーカー」を省くと、帯に出どころを書く（当たる行が無いとき）。
  const toggle = overview.getByRole('button', { name: '出来事のマーカー' })
  await toggle.click()
  await bannerShows(/^件数の推移のマーカー（/)
  await both('origin-hidden-missing', banner)

  // 6. 種別を戻すと強調も戻り、マーカーを省いたままなら出どころを書く。
  await load(async () => {
    await eventSource.check()
    await commit()
  })
  await bannerShows(/^件数の推移のマーカー（.*行を強調しています/)
  await both('origin-hidden', banner)
}
