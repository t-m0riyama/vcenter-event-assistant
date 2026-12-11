import { expect, test } from './fixtures'
import { USING_EXISTING_SERVER } from './credentials'
import { expectNoErrorBanner } from './helpers'

/**
 * 設定のアラートで、発火の時点の材料を保存する（Issue #577）を入れて追加し、一覧の印・読み直し・外す保存までを通す。
 * 説明の数は、サーバーの `/api/config` の `alert_evidence` から入る。
 */
test('ルールの材料の保存を入れて追加し、外すと false で保存する', async ({ page }) => {
  // 既起動のサーバー（運用中のデータ）にはルールを作らない
  test.skip(USING_EXISTING_SERVER, '既起動のサーバー')
  const name = `e2e-evidence-${Date.now()}`
  const summary = page.getByLabel(new RegExp(`^${name}、`))
  const stored = async () => {
    const rules = await (await page.request.get('/api/alerts/rules')).json() as {
      name: string; config: Record<string, unknown>
    }[]
    return rules.find((rule) => rule.name === name)?.config
  }
  const evidence = (await (await page.request.get('/api/config')).json()).alert_evidence as {
    before_hours: number; after_minutes: number
  }

  await page.goto('/#/settings/alerts')
  await page.getByLabel('ルール名', { exact: true }).fill(name)
  const check = page.getByRole('checkbox', { name: '発火の時点の材料を保存する', exact: true })
  await expect(check).not.toBeChecked()
  // 調査資料の出力に入ることは、畳んだ説明を開かなくても見える。
  await expect(page.getByText('LLM には渡しませんが、調査資料の出力には入ります。')).toBeVisible()
  // 説明は畳んであるが、チェックの説明としては読み上げる（数はサーバーの設定から）。
  await expect(check).toHaveAccessibleDescription(new RegExp(
    `^LLM には渡しませんが、調査資料の出力には入ります。 イベントスコアのルールでは、発火の ${evidence.before_hours} 時間前から ${evidence.after_minutes} 分後までのタイムラインだけを保存します`,
  ))
  await check.check()
  await page.getByRole('button', { name: '追加' }).click()
  await expect(summary).toContainText('材料を保存')
  expect(await stored()).toMatchObject({ capture_evidence: true })

  await page.reload()
  await expect(summary).toContainText('材料を保存')
  await summary.click()
  // しきい値だけを変えて保存すると、capture_evidence を送らず（監査に残さない）、入ったまま残る。
  await page.getByLabel(`${name} のしきい値`).fill('70')
  const patch = page.waitForRequest((request) => request.method() === 'PATCH' && request.url().includes('/api/alerts/rules/'))
  await page.getByRole('button', { name: '保存' }).click()
  expect(Object.keys((await patch).postDataJSON().config)).not.toContain('capture_evidence')
  await expect.poll(stored).toMatchObject({ threshold: 70, capture_evidence: true })
  await page.reload()
  await expect(summary).toContainText('材料を保存')
  await summary.click()
  const editCheck = page.getByRole('checkbox', { name: `${name} の発火の時点の材料を保存する` })
  await expect(editCheck).toBeChecked()
  await editCheck.uncheck()
  await page.getByRole('button', { name: '保存' }).click()
  await expect(summary).not.toContainText('材料を保存')
  expect(await stored()).toMatchObject({ capture_evidence: false })
  await expectNoErrorBanner(page)

  // 後片付け（共有の DB に残さない）。
  await page.reload()
  await summary.click()
  await page.getByRole('button', { name: '削除' }).click()
  await page.getByRole('alertdialog', { name: 'アラートルールの削除' }).getByRole('button', { name: '削除する' }).click()
  await expect(summary).toHaveCount(0)
})
