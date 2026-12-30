import { expect, test } from './fixtures'

/**
 * 症状の案内のメトリクス・対応手順・0 件の案内（Issue #554 の PR2）。本物のサーバーを空の DB で動かすので、
 * 手掛かりは 0 件になり、手順は組み込みの障害パターンのものが返る。
 */
test('症状の案内から、見るところと手順を開き、0 件の案内で収集の状態と広げ方を確かめ、確かめるメトリクスをグラフで開く', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto('/#/timeline?range=24h&symptom=host-down')
  const guide = page.getByRole('region', { name: '症状の案内' })
  await expect(guide).toContainText('症状「ホストが切断された、応答しない」から調査しています')

  // 見るところは開閉の中。項目を押すと、その手掛かりのタブを開いて見出しへ移る
  await guide.getByRole('button', { name: /^見るところ/ }).click()
  await guide.getByRole('list', { name: '見るところ' }).getByRole('button', { name: /^自動で見つけた手掛かりの「検知と変更」/ }).click()
  await expect(page.getByRole('heading', { name: '自動で見つけた手掛かり' })).toBeFocused()
  // タブは読み込みが済むと出る。混んでいるサーバーでは、画面の 5 秒後のやり直しと既定の 5 秒の待ちが競うので、上限を延ばす
  await expect(page.getByRole('tab', { name: /^検知と変更/ })).toHaveAttribute('aria-selected', 'true', { timeout: 30_000 })

  // 対応手順は開いたときに取得し、表の順に並べる。実行はインシデントからと添える
  await guide.getByRole('button', { name: '対応手順（4 件）' }).click()
  const procedures = guide.getByRole('list', { name: '対応手順' })
  await expect(procedures.getByRole('heading')).toHaveText([
    'ホストの切断の繰り返し', 'ホストの切断後の再接続の失敗', 'HA によるフェイルオーバー', 'NIC のリンクの不安定',
  ])
  await expect(guide).toContainText('診断コマンドの実行は、インシデントの詳細から行います')

  // 空の DB では手掛かりが 0 件。「異常なし」と読める文は出さない
  const empty = guide.getByRole('region', { name: '手掛かりが見つからないとき' })
  // 読み込みが済むまで 0 件と扱わない。同時に流す E2E でサーバーが遅れることがあるので、待ちの上限を延ばす
  await expect(empty).toContainText('自動で見つけた手掛かりは 0 件でした', { timeout: 30_000 })
  await expect(guide).not.toContainText(/異常なし|問題ありません|正常/)
  // vCenter を登録していないことは、収集の状態の注記に出す
  await expect(empty.getByRole('list', { name: '収集の状態' })).toContainText('vCenter が登録されていません。')
  // 一覧も空なので、案内には広げるボタンを出さず、一覧の「期間を広げる」を指す
  await expect(empty.getByRole('button', { name: /広げる/ })).toHaveCount(0)
  await expect(empty).toContainText('出来事の一覧の「期間を広げる」で、期間を広げられます。')

  // 確かめるメトリクスは、読み込んだ期間でグラフのタブを開き、その指標を選ぶ
  await guide.getByRole('button', { name: 'CPU 使用率をグラフで開く' }).click()
  await expect(page).toHaveURL(/#\/metrics/)
  await expect(page.getByRole('combobox', { name: 'メトリクスキー', exact: true })).toHaveValue('host.cpu.usage_pct')
})

test('手順を開いた後で、案内の「症状から調査を始める」で別の症状に替えると、手順を閉じて取り直し、新しい症状の手順だけを出す', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto('/#/timeline?range=24h&symptom=host-down')
  const guide = page.getByRole('region', { name: '症状の案内' })
  await guide.getByRole('button', { name: '対応手順（4 件）' }).click()
  const procedures = guide.getByRole('list', { name: '対応手順' })
  await expect(procedures.getByRole('heading')).toHaveText([
    'ホストの切断の繰り返し', 'ホストの切断後の再接続の失敗', 'HA によるフェイルオーバー', 'NIC のリンクの不安定',
  ])

  await guide.getByRole('button', { name: '症状から調査を始める' }).click()
  const dialog = page.getByRole('dialog', { name: '症状から調査を始める' })
  await dialog.getByRole('radio', { name: 'データストアにアクセスできない、容量が足りない' }).check()
  await dialog.getByRole('button', { name: 'タイムラインを開く' }).click()
  await expect(page).toHaveURL(/symptom=storage/)
  await expect(guide).toContainText('症状「データストアにアクセスできない、容量が足りない」から調査しています')

  // 前の症状の手順は閉じて捨て、件数は新しい症状のもの。開き直すと新しい症状の手順だけを出す
  const toggle = guide.getByRole('button', { name: '対応手順（3 件）' })
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(procedures).toBeHidden()
  await toggle.click()
  await expect(procedures.getByRole('heading')).toHaveText(['APD のタイムアウト', 'APD の繰り返し', 'デバイスの恒久的な喪失（PDL）'])
  await expect(guide).not.toContainText('HA によるフェイルオーバー')
})
