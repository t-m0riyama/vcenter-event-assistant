import { expect, test } from './fixtures'

/**
 * 症状の案内のメトリクス・対応手順・0 件の案内（Issue #554 の PR2）。本物のサーバーを空の DB で動かすので、
 * 手掛かりは 0 件になり、手順は組み込みの障害パターンのものが返る。
 */
test('症状の案内から、手順を開き、0 件の案内で期間を広げ、確かめるメトリクスをグラフで開く', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto('/#/timeline?range=24h&symptom=host-down')
  const guide = page.getByRole('region', { name: '症状の案内' })
  await expect(guide).toContainText('症状「ホストが切断された、応答しない」から調査しています')

  // 対応手順は開いたときに取得し、表の順に並べる。実行はインシデントからと添える
  await guide.getByRole('button', { name: '対応手順（3 件）' }).click()
  const procedures = guide.getByRole('list', { name: '対応手順' })
  await expect(procedures.getByRole('heading')).toHaveText([
    'ホストの切断の繰り返し', 'ホストの切断後の再接続の失敗', 'HA によるフェイルオーバー',
  ])
  await expect(guide).toContainText('診断コマンドの実行は、インシデントの詳細から行います')

  // 空の DB では手掛かりが 0 件。「異常なし」と読める文は出さず、期間を広げる操作を出す
  const empty = guide.getByRole('region', { name: '手掛かりが見つからないとき' })
  // 読み込みが済むまで 0 件と扱わない。同時に流す E2E でサーバーが遅れることがあるので、待ちの上限を延ばす
  await expect(empty).toContainText('自動で見つけた手掛かりは 0 件でした', { timeout: 30_000 })
  await expect(guide).not.toContainText(/異常なし|問題ありません|正常/)
  await empty.getByRole('button', { name: '期間を広げる' }).click()
  // 直近 24 時間の次は固定の期間。症状は URL に残り、案内も残る
  await expect(page).not.toHaveURL(/range=24h/)
  await expect(page).toHaveURL(/symptom=host-down/)
  await expect(page).toHaveURL(/from=/)
  await expect(empty).toBeVisible({ timeout: 30_000 })

  // 確かめるメトリクスは、読み込んだ期間でグラフのタブを開き、その指標を選ぶ
  await guide.getByRole('button', { name: 'CPU 使用率をグラフで開く' }).click()
  await expect(page).toHaveURL(/#\/metrics/)
  await expect(page.getByRole('combobox', { name: 'メトリクスキー', exact: true })).toHaveValue('host.cpu.usage_pct')
})
