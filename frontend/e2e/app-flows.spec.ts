import { expect, test } from './fixtures'
import { missingOrDuplicatedCatalogKeys } from '../src/test/metricCatalogOptions'
import { expectNoErrorBanner, openMainTab } from './helpers'

test.describe('設定の全サブタブ', () => {
  test('一般・vCenter・スコアルールで代表 UI が表示されエラーが出ない', async ({ page }) => {
    await page.goto('/')
    await openMainTab(page, '設定')

    await page.getByRole('button', { name: '一般' }).click()
    await expect(
      page.getByText(
        'ライト、ダーク、または OS の表示設定に合わせた外観を選択します。設定はこのブラウザに保存されます。',
      ),
    ).toBeVisible()
    await expect(page.getByLabel('外観')).toBeVisible()
    await expect(
      page.getByText('日時の表示に使用するタイムゾーンです。設定はこのブラウザに保存されます。'),
    ).toBeVisible()
    await expectNoErrorBanner(page)

    await page.getByRole('button', { name: 'vCenter' }).click()
    await expect(page.getByRole('heading', { name: '登録' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '一覧' })).toBeVisible()
    await expect(page.getByRole('button', { name: '追加' })).toBeVisible()
    await expectNoErrorBanner(page)

    await page.getByRole('button', { name: 'スコアルール' }).click()
    await expect(
      page.getByText(
        'イベント種別（event_type）ごとに、ルールベースのスコアへ加算する値をサーバーに保存します。',
      ),
    ).toBeVisible()
    await expect(page.getByRole('heading', { name: 'エクスポート・インポート' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'ファイルにエクスポート' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'ファイルからインポート' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '追加' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '一覧' })).toBeVisible()
    await expectNoErrorBanner(page)

    await page.getByRole('button', { name: 'プラグイン' }).click()
    await expect(
      page.getByText('コレクタプラグインの構成と実行状態を確認します。'),
    ).toBeVisible()
    await expect(page.getByRole('heading', { name: '一覧' })).toBeVisible()
    await expect(page.getByRole('button', { name: '一覧を再読み込み', exact: true })).toBeVisible()
    await expectNoErrorBanner(page)
  })
})

test.describe('概要（空データ）', () => {
  test('統計と要注意イベントが空表示になる', async ({ page }) => {
    await page.goto('/')
    await page.getByRole('button', { name: '概要' }).click()

    await expect(page.getByText('登録 vCenter', { exact: true })).toBeVisible()
    await expect(page.getByText('24h イベント', { exact: true })).toBeVisible()
    await expect(page.getByText('24h 要注意（スコア≥40）', { exact: true })).toBeVisible()

    // `details` 直下の折りたたみ見出しのみ（テーブル内のガイド用 summary と区別）
    const notableSummary = page.locator('.summary-panel__notable-details > summary')
    await expect(notableSummary).toContainText('要注意イベント（上位）')
    await expect(notableSummary).toContainText('該当なし')
    await expectNoErrorBanner(page)
  })

  test('先頭の「対処が必要なもの」に 4 つの区画の件数が出る（Issue #542）', async ({ page }) => {
    await page.goto('/')
    await page.getByRole('button', { name: '概要' }).click()

    const attention = page.getByRole('region', { name: '対処が必要なもの' })
    await expect(attention).toBeVisible()
    for (const name of ['発火中のアラート', '重大アラーム', '障害パターン（直近 24 時間）', '未解決のインシデント']) {
      await expect(attention.getByRole('region', { name }).getByTestId('attention-count')).toBeVisible()
    }
    await expect(attention.getByText('対応中・様子見のインシデントはありません')).toBeVisible()
    await expect(attention.getByRole('alert')).toHaveCount(0)
    await expectNoErrorBanner(page)
  })
})

test.describe('イベント（空）', () => {
  test('件数 0 と CSV 無効', async ({ page }) => {
    await page.goto('/')
    await page.getByRole('button', { name: 'イベント' }).click()

    await expect(page.getByText('全 0 件')).toBeVisible()
    await expect(page.getByRole('button', { name: 'CSV をダウンロード' })).toBeDisabled()
    await expectNoErrorBanner(page)
  })
})

test.describe('グラフ（メトリクス未収集）', () => {
  test('既知メトリクスキーを表示し再取得できる', async ({ page }) => {
    await page.goto('/')
    await page.getByRole('button', { name: 'グラフ' }).click()

    // 隠れたほかのパネル（vCenter が 0 台のときの概要の案内など）に当たらないよう、表示中のパネルに絞る
    await expect(page.locator('.panel:visible').getByRole('combobox', { name: 'vCenter' })).toBeVisible()
    const metricSelect = page.getByLabel('メトリクスキー')
    await expect(metricSelect).toBeVisible()
    await expect(page.getByRole('button', { name: '再読み込み', exact: true })).toBeVisible()

    const catalogResponse = await page.request.get('/api/metrics/catalog')
    await expect(catalogResponse).toBeOK()
    const { metrics }: { metrics: { key: string }[] } = await catalogResponse.json()
    const catalogKeys = metrics.map(metric => metric.key)
    await expect.poll(() => metricSelect.locator('option').evaluateAll(
      missingOrDuplicatedCatalogKeys, catalogKeys,
    )).toEqual([])
    await expect(metricSelect.locator('option[value="host.cpu.usage_pct"]')).toHaveCount(1)
    await expect(metricSelect.locator('option[value="datastore.space.used_bytes"]')).toHaveCount(1)
    await expect(metricSelect.locator('option[value="vm.cpu.ready_pct"]')).toHaveCount(1)
    await expect(metricSelect).toHaveValue('datastore.space.used_bytes', { timeout: 10_000 })
    const refetch = page.getByRole('button', { name: '再読み込み', exact: true })
    await expect(refetch).toBeEnabled()
    await refetch.click()
    await expectNoErrorBanner(page)
  })
})

test.describe('タイムゾーン操作', () => {
  test('別のタイムゾーンに切り替えてもエラーが出ない', async ({ page }) => {
    await page.goto('/')
    await openMainTab(page, '設定')
    await page.getByRole('button', { name: '一般' }).click()

    const select = page.getByLabel('表示タイムゾーン')
    const options = await select.locator('option').allTextContents()
    expect(options.length).toBeGreaterThan(1)
    await select.selectOption({ index: 1 })

    await expectNoErrorBanner(page)
  })
})
