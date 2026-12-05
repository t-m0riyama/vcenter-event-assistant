// 明暗それぞれで管理者と viewer の表示を撮る。幅だけを変えるときは読み込まない。
export async function shots(page, { save }) {
  const wide = { width: 1280, height: 720 }
  const narrow = { width: 390, height: 844 }
  const hash = '#/timeline?range=1h&sources=event,alert'
  const results = page.getByRole('status', { name: 'タイムラインの読み込み' })
  const records = page.getByRole('region', { name: '調査の保存と共有' })
  const record = records.getByRole('region', { name: 'インシデントに記録' })
  const candidates = record.getByRole('list', { name: '裏付けとして追加する候補' })
  const evidence = record.getByRole('list', { name: 'この画面から追加した証跡' })
  const snapshots = records.getByRole('region', { name: 'スナップショット' })
  const snapshotToggle = snapshots.getByRole('button', { name: 'スナップショット', exact: true })
  const candidate = (kind) => candidates.getByRole('listitem').filter({ hasText: kind }).first()
  const reason = 'viewer の権限では使えません（operator 以上）'
  const loaded = () => results.filter({ hasText: /件の出来事を表示しています/ }).waitFor()
  const show = async (locator) => {
    await locator.evaluate((element) => {
      element.scrollIntoView({ block: 'nearest' })
      const bottom = document.querySelector('.timeline-investigation-header').getBoundingClientRect().bottom
      window.scrollBy(0, element.getBoundingClientRect().top - bottom - 12)
    })
    await page.mouse.move(0, 0)
    await page.waitForTimeout(250)
  }
  const capture = async (viewport, views) => {
    await page.setViewportSize(viewport)
    for (const [name, locator] of views) {
      await show(locator)
      await save(`${name}-${viewport.width}`, page)
    }
  }

  await page.setViewportSize(wide)
  await page.evaluate((route) => { window.location.hash = route }, hash)
  await loaded()
  const pattern = candidate(/障害パターン「/)
  const change = candidate(/構成変更「/)
  const signal = candidate(/最初の兆候「/)
  await change.waitFor()
  await signal.waitFor()
  const add = pattern.getByRole('button', { name: 'インシデントに追加' })
  await show(add)
  await add.click()
  const dialog = page.getByRole('dialog', { name: 'インシデントに追加' })
  const select = dialog.getByRole('combobox', { name: '未解決のインシデント' })
  await select.getByRole('option').nth(1).waitFor({ state: 'attached' })
  await select.selectOption({ index: 1 })
  await dialog.getByRole('button', { name: '追加', exact: true }).click()
  await dialog.getByRole('status').filter({ hasText: /追加しました|すでに/ }).waitFor()
  await dialog.getByRole('button', { name: '閉じる', exact: true }).click()
  await evidence.getByRole('link', { name: /^インシデントを開く（ID / }).waitFor()

  const sharing = records.getByRole('heading', { name: '調査資料を出力' })
  const chat = records.getByRole('button', { name: 'この範囲をチャットで分析' })
  const adminViews = [
    ['records', records.getByRole('heading', { name: '調査の保存と共有' })],
    ['candidates', candidates],
    ['linked', record.getByRole('heading', { name: 'この画面から追加した証跡' })],
    ['export', sharing], ['chat-and-snapshots', chat],
  ]
  await capture(wide, adminViews)
  await capture(narrow, adminViews)

  await page.setViewportSize(wide)
  await page.getByRole('button', { name: /アカウントメニュー/ }).click()
  await page.getByRole('menuitem', { name: 'ログアウト' }).click()
  await page.getByLabel('ユーザー名').fill('demo-viewer')
  await page.getByLabel('パスワード').fill('demo-viewer-password-01')
  await page.evaluate((route) => { window.location.hash = route }, hash)
  await page.getByRole('button', { name: 'ログイン' }).click()
  await loaded()
  await show(snapshotToggle)
  await snapshotToggle.click()
  await snapshots.getByText(reason, { exact: true }).first().waitFor()
  const saved = snapshots.getByRole('button', { name: 'デモ: ホスト切断を調べたときのタイムライン', exact: true })
  await saved.waitFor()

  const patternCard = page.getByRole('region', { name: '検知した障害パターン' })
  const cardReason = patternCard.getByText(reason, { exact: true }).first()
  const items = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const rowTitle = items.getByRole('button', { name: /HostConnectionLostEvent/ }).first()
  await show(rowTitle)
  await rowTitle.click()
  const rowReason = items.getByText(reason, { exact: true }).first()
  await rowReason.waitFor()
  const viewerViews = [
    ['viewer-candidates', record.getByText(reason, { exact: true })],
    ['viewer-chat', chat], ['viewer-snapshots', snapshots.getByRole('button', { name: 'スナップショットを保存' })],
    ['viewer-snapshot-link', saved], ['viewer-card', cardReason], ['viewer-row', rowReason],
  ]
  await capture(wide, viewerViews)
  await capture(narrow, viewerViews)

  await page.setViewportSize(wide)
  await show(saved)
  await saved.click()
  const reaggregate = page.getByRole('button', { name: '現在のデータで再集計' })
  await reaggregate.waitFor()
  await capture(wide, [['viewer-reaggregate', reaggregate]])
  await capture(narrow, [['viewer-reaggregate', reaggregate]])
}
