import { mkdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test, type Page } from './fixtures'
import { isAuthEnabled } from './credentials'
import { openMainTab as selectMainTab } from './helpers'
import { THEME_STORAGE_KEY } from '../src/theme/themeStorage'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
/** リポジトリにコミットするドキュメント PNG 用（`frontend/e2e` → 2 階層上がルート） */
const repoDocsImagesDir = path.join(__dirname, '../../docs/images')
/** `WRITE_DOC_SCREENSHOTS_TO_REPO=1` のときだけここへ保存。それ以外は gitignore された検証用出力のみ。 */
const screenshotOutputDir =
  process.env.WRITE_DOC_SCREENSHOTS_TO_REPO === '1'
    ? repoDocsImagesDir
    : path.join(__dirname, '../test-results/doc-screenshots')

/** ドキュメント用 PNG の共通ピクセル寸法（`fullPage: false` のビューポートと一致） */
const DOC_SCREENSHOT_WIDTH = 1280
const DOC_SCREENSHOT_HEIGHT = 720

/**
 * タブ下線の scaleX アニメ（App.css で 0.2s）と :focus-visible リングを撮らないよう落ち着かせる。
 */
async function settleTabChrome(page: Page): Promise<void> {
  await page.evaluate(() => {
    const a = document.activeElement
    if (a instanceof HTMLElement) a.blur()
  })
  await page.getByRole('heading', { name: 'vCenter Event Assistant' }).hover({
    position: { x: 2, y: 2 },
  })
  // CSS transition 完了を待つ（reduced-motion 時も短い固定待ちで害はない）
  await page.waitForTimeout(250)
}

async function openMainTab(page: Page, name: string): Promise<void> {
  await selectMainTab(page, name)
  await expect(page.locator('nav.tabs [aria-current="page"]')).toContainText(name)
  await settleTabChrome(page)
}

async function openSettingsSubTab(page: Page, name: string): Promise<void> {
  const tab = page
    .locator('nav.settings-subtabs')
    .getByRole('button', { name, exact: true })
  await tab.click()
  await expect(tab).toHaveClass(/active/)
  await settleTabChrome(page)
}

/**
 * ドキュメント用に主要タブの画面を PNG 保存する。
 * リポジトリの `docs/images` へ書き込むのは **`WRITE_DOC_SCREENSHOTS_TO_REPO=1` のときだけ**
 *（`capture_ui_screenshots.py` / `npm run screenshots*` が付与）。未設定時は `frontend/test-results/` のみ。
 * 再取得手順はリポジトリルートの `docs/development/development.md` を参照。
 *
 * 既定の取得先は既起動の API（例: localhost:8000）。`playwright.config` の webServer は
 * `--spawn-server` 付きで `capture_ui_screenshots.py` を実行したときのみ使う。
 * `npm run e2e` では `testIgnore` により本ファイルは実行されない（`E2E_RUN_SCREENSHOTS_SPEC=1` で解除）。
 */

/** ログイン画面は未ログイン状態で撮る（chromium プロジェクトの storageState を使わない）。 */
test.describe('ログイン画面', () => {
  test.use({ storageState: { cookies: [], origins: [] } })

  test('ログイン画面を docs/images に保存', async ({ page, request }) => {
    test.skip(!(await isAuthEnabled(request)), 'VEA_AUTH_ENABLED=false のサーバー')
    mkdirSync(screenshotOutputDir, { recursive: true })
    await page.setViewportSize({
      width: DOC_SCREENSHOT_WIDTH,
      height: DOC_SCREENSHOT_HEIGHT,
    })
    await page.goto('/')
    await expect(page.getByRole('form', { name: 'ログイン' })).toBeVisible()
    await expect(page.getByLabel('ユーザー名')).toBeVisible()
    await expect(page.getByLabel('パスワード')).toBeVisible()
    // 資格情報は画像に残さない（空の入力欄のまま）
    await page.screenshot({
      path: path.join(screenshotOutputDir, 'login.png'),
      fullPage: false,
    })
  })
})

test('主要画面のスクリーンショットを docs/images に保存', async ({ page }) => {
  mkdirSync(screenshotOutputDir, { recursive: true })

  await page.goto('/')
  await page.setViewportSize({
    width: DOC_SCREENSHOT_WIDTH,
    height: DOC_SCREENSHOT_HEIGHT,
  })
  await expect(
    page.getByRole('heading', { name: 'vCenter Event Assistant' }),
  ).toBeVisible()

  await openMainTab(page, '概要')
  await expect(page.getByText('登録 vCenter', { exact: true })).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'summary.png'),
    fullPage: false,
  })

  await openMainTab(page, 'イベント')
  const eventsPanel = page.locator('.panel:visible')
  await expect(eventsPanel.getByText(/全 \d+ 件/).first()).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'events.png'),
    fullPage: false,
  })

  // 概要タブなど hidden なパネル内の同名要素を拾わないよう、表示中の要素に限定する
  const guideDetails = page
    .locator('td.event-type-guide-cell details.event-type-guide-details:visible')
    .first()
  await guideDetails.locator('summary').click()
  await expect(guideDetails.getByText('一般的な意味', { exact: true })).toBeVisible()
  // ホバー／フォーカスで表示されるツールチップ用ポップオーバーは撮らない（details 展開のみ）
  await settleTabChrome(page)
  await expect(page.locator('.event-type-guide-popover').first()).toBeHidden()
  await guideDetails.scrollIntoViewIfNeeded()
  await settleTabChrome(page)
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'events-event-type-guide-expanded.png'),
    fullPage: false,
  })

  await openMainTab(page, 'ログ')
  await expect(page.getByLabel('ログの操作')).toBeVisible()
  // シードのログ（タイムライン用）が入るので、一覧か空の表示のどちらかが出るまで待つ
  await expect(
    page.locator('.logs-panel__table-scroll table:visible').or(page.getByText('条件に一致するログはありません')),
  ).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'logs.png'),
    fullPage: false,
  })

  await openMainTab(page, 'グラフ')
  // ログタブなど hidden パネル内の同名ラベルを拾わない
  const metricsPanel = page.locator('.panel:visible')
  await expect(metricsPanel.getByLabel('メトリクスキー')).toBeVisible()
  // 対象の欄の「vCenter を選ぶと選べます」にも当たらないよう、名前で選ぶ
  await expect(metricsPanel.getByRole('combobox', { name: 'vCenter' })).toBeVisible()
  // シード済みメトリクスで折れ線が描画されるまで待つ（空グラフのキャプチャを避ける）
  // Recharts は系列ごとに `.recharts-line` を複数描画するため strict 回避で先頭のみ検証する
  // 単一系列はエリア（.recharts-area）で描画されるため両方を待つ
  await expect(page.locator('.recharts-line, .recharts-area').first()).toBeVisible({
    timeout: 20_000,
  })
  await settleTabChrome(page)
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'metrics.png'),
    fullPage: false,
  })
  // 平常の帯: vCenter を 1 つ選び、ホストの CPU を 1 系列だけ表示する（シードに過去の週の集計がある）
  await metricsPanel.getByRole('combobox', { name: 'vCenter' }).selectOption({ label: 'screenshot-e2e-vc' })
  await metricsPanel.getByLabel('メトリクスキー').selectOption('host.cpu.usage_pct')
  await expect(metricsPanel.getByText('平常の帯は、系列を 1 つだけ表示すると出ます', { exact: false })).toBeVisible({
    timeout: 20_000,
  })
  await metricsPanel.locator('.recharts-legend-item', { hasText: 'demo-esxi-02' }).click()
  await expect(metricsPanel.getByText('灰色の帯は直近', { exact: false })).toBeVisible({ timeout: 20_000 })
  await expect(metricsPanel.locator('.recharts-area').first()).toBeVisible()
  // グラフの見出しから帯の説明までが入る位置にする
  await metricsPanel.locator('.metrics-chart__title').evaluate((el) => {
    window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY - 16)
  })
  await page.waitForTimeout(250)
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'metrics-baseline.png'),
    fullPage: false,
  })

  await openMainTab(page, 'ダイジェスト')
  const digestsPanel = page.locator('.panel:visible')
  await expect(digestsPanel.getByRole('button', { name: '再読み込み', exact: true })).toBeVisible()
  await expect(digestsPanel.locator('.digests-count-hint')).toHaveText(/全 \d+ 件/)
  await digestsPanel
    .getByRole('navigation', { name: 'ダイジェスト一覧' })
    .getByRole('button')
    .first()
    .click()
  await expect(digestsPanel.getByRole('heading', { name: '日次ダイジェスト（デモ）' })).toBeVisible()
  await settleTabChrome(page)
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'digests.png'),
    fullPage: false,
  })

  await openMainTab(page, '通知履歴')
  const alertsHistoryPanel = page.locator('.panel:visible')
  await expect(alertsHistoryPanel.getByRole('button', { name: '再読み込み', exact: true })).toBeVisible()
  await expect(alertsHistoryPanel.getByText('デモ: イベントスコア')).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'alerts-history.png'),
    fullPage: false,
  })

  await openMainTab(page, '設定')
  await openSettingsSubTab(page, '一般')
  await expect(page.getByLabel('外観')).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'settings-general.png'),
    fullPage: false,
  })

  await openSettingsSubTab(page, 'vCenter')
  await expect(page.getByRole('heading', { name: '登録' })).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'settings-vcenters.png'),
    fullPage: false,
  })

  await openSettingsSubTab(page, 'スコアルール')
  await expect(
    page.getByText('ルールベースのスコアへ加算する値をサーバーに保存します', {
      exact: false,
    }),
  ).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'settings-score-rules.png'),
    fullPage: false,
  })

  await openSettingsSubTab(page, 'イベント種別ガイド')
  await expect(
    page.getByText(
      'イベント種別（event_type。収集したイベントの種別文字列と完全に一致するもの）ごとに',
      { exact: false },
    ),
  ).toBeVisible()
  await page.locator('.event-type-guides-list').scrollIntoViewIfNeeded()
  await settleTabChrome(page)
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'settings-event-type-guides-list.png'),
    fullPage: false,
  })

  await openSettingsSubTab(page, 'アラート')
  await expect(
    page.getByText('判定の対象となるのは、有効にしたルールのみです', { exact: false }),
  ).toBeVisible()
  // 隠れた概要の「対処が必要なもの」（Issue #542）に発火中のアラートのルール名が出るので、表示中のものに絞る
  await expect(page.getByText('デモ: イベントスコア').filter({ visible: true }).first()).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'settings-alerts.png'),
    fullPage: false,
  })

  await openSettingsSubTab(page, 'プラグイン')
  await expect(page.getByText(/レジストリ世代/)).toBeVisible()
  await expect(page.getByText('組み込み').first()).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'settings-plugins.png'),
    fullPage: false,
  })

  await openSettingsSubTab(page, 'チャット')
  await expect(page.getByRole('heading', { name: 'エクスポート・インポート' })).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'settings-chat.png'),
    fullPage: false,
  })

  // チャット画面（ダミー履歴を sessionStorage に注入。キーは chatPanelStorage と同一）
  const me = await (await page.request.get('/api/auth/me')).json()
  if (me.auth_enabled && !me.principal_id) throw new Error('チャットのセッション ID がありません')
  const chatOwner = me.auth_enabled ? `session:${me.principal_id}` : 'auth-disabled'
  await page.evaluate((owner) => {
    const key = 'vea.chat_panel.v2'
    const dummyData = {
      owner,
      messages: [
        {
          role: 'user',
          content: '最近のイベントの傾向を教えてください。',
          created_at: new Date(Date.now() - 3600000).toISOString(),
        },
        {
          role: 'assistant',
          content:
            '過去24時間で、`vim.event.ScreenshotDemoEvent` が 10 件発生しています。主な原因はシステムのメンテナンスによる一時的な負荷上昇です。詳細は「イベント」タブでフィルタリングして確認することをお勧めします。',
          created_at: new Date(Date.now() - 3590000).toISOString(),
          latency_ms: 1200,
          token_per_sec: 45.5,
        },
      ],
      rangeParts: {
        fromDate: '2026-04-12',
        fromTime: '07:00',
        toDate: '2026-04-13',
        toTime: '07:00',
      },
      rollingDurationMs: null,
      vcenterId: '',
      includePeriodMetricsCpu: true,
      includePeriodMetricsMemory: false,
      includePeriodMetricsDiskIo: false,
      includePeriodMetricsNetworkIo: false,
      draft: '',
    }
    sessionStorage.setItem(key, JSON.stringify(dummyData))
  }, chatOwner)
  await openMainTab(page, 'チャット')
  await expect(page.getByText('最近のイベントの傾向を教えてください。')).toBeVisible()
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'chat.png'),
    fullPage: false,
  })

  await openMainTab(page, 'タイムライン')
  const header = page.getByRole('region', { name: '調査の見出し' })
  const steps = header.getByRole('list', { name: '調査の手順' })
  const loading = header.getByRole('status', { name: 'タイムラインの読み込み' })
  await expect(loading).toContainText('件の出来事を表示しています')
  await expect(page.getByRole('region', { name: 'タイムラインの条件' })).toBeVisible()
  const timelineItems = page.getByRole('region', { name: '出来事の一覧', exact: true })
  const itemFilters = timelineItems.getByRole('group', { name: '出来事の一覧の絞り込み' })
  await expect(itemFilters.getByRole('button', { name: /^すべて（/ })).toHaveAttribute('aria-pressed', 'true')
  // 自動で読み込む。一覧か空の状態が出るまで待ってから撮る
  await expect(
    timelineItems.getByRole('list', { name: '出来事の一覧' }).or(timelineItems.getByText('この期間に出来事はありません。')),
  ).toBeVisible()
  // 件数の推移グラフ（棒・エラーログの破線）とメトリクス超過の帯の描画が終わってから撮る
  const overview = page.getByRole('region', { name: '件数の推移' })
  await expect(overview.locator('.recharts-bar-rectangle').first()).toBeAttached()
  await expect(overview.locator('.recharts-line-curve').first()).toBeAttached()
  await expect(overview.locator('.timeline-overview__band')).toBeVisible()
  const alarms = page.locator('details.timeline-current-alarms')
  const runningTasks = page.locator('details.timeline-running-tasks')
  const alarmHistory = page.locator('details.timeline-alarm-history')
  const highlights = page.getByRole('region', { name: '自動で見つけた手掛かり' })
  await expect(alarms).not.toHaveAttribute('open', '')
  await expect(highlights.getByRole('region', { name: '期間全体の手掛かり' })).toBeVisible()
  await expect(runningTasks).not.toHaveAttribute('open', '')
  await expect(alarmHistory).not.toHaveAttribute('open', '')
  // 初期画面は調査の見出し、調査条件、今起きていることの帯と、選んだ期間の先頭（件数の推移）を撮る。
  await page.evaluate(() => window.scrollTo(0, 0))
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0)
  await expect(header).toBeInViewport()
  // 直接開くと段 2 から始める。
  await expect(steps.getByRole('button', { name: /^2 手掛かりを見つける/ })).toHaveAttribute('aria-current', 'step')
  await expect(page.getByRole('region', { name: 'タイムラインの条件' })).toBeInViewport()
  await expect(page.getByRole('heading', { level: 2, name: '今起きていること（期間に関係なし）' })).toBeInViewport()
  await expect(alarms.locator('summary')).toBeInViewport()
  await expect(runningTasks.locator('summary')).toBeInViewport()
  await expect(page.getByRole('heading', { level: 2, name: '選んだ期間の出来事' })).toBeInViewport()
  await expect(overview.getByRole('heading', { name: '件数の推移' })).toBeInViewport({ ratio: 1 })
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'timeline-initial.png'),
    fullPage: false,
  })
  // 選択期間のアラームを開いた状態（種データの区間は 4 件。取得は動かないので、開いた区間は「状態不明」になる）
  // 1280px の 2 列の作業台では、左の列でカード形になる
  await alarmHistory.locator('summary').click()
  await expect(alarmHistory.getByRole('list').getByRole('listitem')).toHaveCount(4)
  await alarmHistory.scrollIntoViewIfNeeded()
  await page.mouse.move(0, 0)
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'timeline-alarm-history.png'),
    fullPage: false,
  })
  await alarmHistory.locator('summary').click()
  await expect(alarmHistory).not.toHaveAttribute('open', '')
  // 自動で見つけた手掛かりの平常との比較のカード（平常から外れた指標）を撮る
  await highlights.getByRole('tab', { name: /^初出と平常比較/ }).click()
  const unusualMetrics = highlights.getByRole('region', { name: '平常から外れた指標' })
  await expect(unusualMetrics.getByText('host.cpu.usage_pct').first()).toBeVisible()
  // 列を調査の見出しの下に置き、列の上端から少し空けてカードの見出しを出す
  const unusualMetricsHeading = unusualMetrics.getByRole('heading', { name: '平常から外れた指標' })
  await unusualMetricsHeading.evaluate((heading) => {
    const column = heading.closest<HTMLElement>('.timeline-workbench__column')
    if (!column) throw new Error('手掛かりの列が見つかりません。')
    column.scrollIntoView({ block: 'start' })
    column.scrollTop += heading.getBoundingClientRect().top - column.getBoundingClientRect().top - 12
  })
  await expect.poll(() => unusualMetricsHeading.evaluate((heading) => {
    const column = heading.closest('.timeline-workbench__column')?.getBoundingClientRect()
    const header = heading.closest('.timeline-panel')?.querySelector('.timeline-investigation-header')?.getBoundingClientRect()
    const bounds = heading.getBoundingClientRect()
    return !!column && !!header && bounds.top >= Math.max(column.top + 8, header.bottom)
      && bounds.bottom <= Math.min(column.bottom, window.innerHeight)
  })).toBe(true)
  await page.mouse.move(0, 0)
  await page.waitForTimeout(250)
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'timeline-baseline.png'),
    fullPage: false,
  })
  await highlights.getByRole('tab', { name: /^検知と変更/ }).click()
  const list = timelineItems.getByRole('list', { name: '出来事の一覧' })
  await expect(list).toBeVisible()
  expect(await overview.evaluate(
    (el, listEl) => listEl !== null && Boolean(el.compareDocumentPosition(listEl) & Node.DOCUMENT_POSITION_FOLLOWING),
    await list.elementHandle(),
  )).toBe(true)
  // 段 2 で件数の推移を調査の見出しの下に表示し、グラフと出来事の一覧の先頭を撮る
  const next = header.getByRole('group', { name: '次にすること' })
  const findCounts = steps.getByRole('button', { name: '件数の推移を見る', exact: true })
  await findCounts.click()
  await expect(overview.getByRole('heading', { name: '件数の推移' })).toBeInViewport({ ratio: 1 })
  await expect(next).toBeInViewport()
  await page.mouse.move(0, 0)
  // 見出しへのホバー（settleTabChrome）は先頭へ戻してしまうので使わない
  await page.waitForTimeout(250)
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'timeline.png'),
    fullPage: false,
  })

  const vcenters = await (await page.request.get('/api/vcenters')).json() as Array<{ id: string; name: string }>
  const screenshotVcenter = vcenters.find(({ name }) => name === 'screenshot-e2e-vc')
  if (!screenshotVcenter) throw new Error('写真用の vCenter がありません。')
  const hostQuery = new URLSearchParams({ vcenter_id: screenshotVcenter.id, entity_moid: 'host-9002' })
  await page.evaluate((key) => localStorage.setItem(key, 'system'), THEME_STORAGE_KEY)
  // 検索部分も変えて一度だけ読み込み、対象付きの入口を作る。
  await page.goto(`/?screenshot=timeline-top-vms#/timeline?${hostQuery}`)
  await expect(loading).toContainText('件の出来事を表示しています')
  const target = page.getByRole('region', { name: '絞った対象の影響範囲と変更' })
  await expect(target).toHaveAttribute('data-entry-emphasis', 'true')
  await steps.getByRole('listitem').nth(2).getByRole('button', { name: '影響範囲と変更を見る', exact: true }).click()
  const topVms = page.getByRole('region', { name: '負荷の高い VM' })
  await expect(topVms.getByRole('button', { name: /demo-vm-04.*CPU Ready/ })).toBeVisible()
  // 負荷の高い VM は作業台の左の列の中にあるので、列の中もスクロールさせる
  await topVms.evaluate((el) => el.scrollIntoView({ block: 'start' }))
  await page.mouse.move(0, 0)
  await expect(topVms.getByRole('heading', { name: '負荷の高い VM' })).toBeInViewport()
  for (const colorScheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme })
    await expect(page.locator('html')).toHaveAttribute('data-theme', colorScheme)
    const filename = colorScheme === 'light' ? 'timeline-top-vms.png' : 'timeline-top-vms-dark.png'
    await page.screenshot({
      path: path.join(screenshotOutputDir, filename),
      fullPage: false,
      animations: 'disabled',
    })
  }

  // 対象の詳細（Issue #553）。イベント一覧の対象名から入る（シードの demo-esxi-01 にアラーム・イベント・インシデント・状態がある）。
  // 詳細画面は隠れても残り、アラームの区画がタイムラインと同じ部品なので、タイムラインの手順より後に撮る
  await page.emulateMedia({ colorScheme: 'light' })
  await page.goto('/#/events')
  const entityLink = page.locator('.panel:visible').getByRole('link', { name: 'demo-esxi-01 の詳細を開く' }).first()
  await entityLink.click()
  await expect(page.getByRole('heading', { level: 2, name: '対象の詳細: demo-esxi-01（ホスト）' })).toBeVisible()
  // 見出しの件数は区画の結果から作るので、件数が出たら区画も読み終えている
  await expect(page.getByText('紐付くインシデント', { exact: true }).locator('xpath=..')).toContainText(/\d+ 件/)
  await page.evaluate(() => window.scrollTo(0, 0))
  await settleTabChrome(page)
  await page.screenshot({
    path: path.join(screenshotOutputDir, 'entity-detail.png'),
    fullPage: false,
  })
})
