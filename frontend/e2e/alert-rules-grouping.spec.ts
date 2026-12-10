import { expect, test } from './fixtures'
import { USING_EXISTING_SERVER } from './credentials'
import { expectNoErrorBanner } from './helpers'

/**
 * 設定のアラートで、障害パターンのルールの通知のまとめ方（Issue #573）を保存し、読み直しても残ること。
 * ホストごとに戻したときは、設定から grouping のキーを消す（エクスポートに "host" を残さない）。
 */
test('障害パターンのルールのまとめ方を保存し、ホストごとに戻すとキーを消す', async ({ page }) => {
  // 既起動のサーバー（運用中のデータ）にはルールを作らない
  test.skip(USING_EXISTING_SERVER, '既起動のサーバー')
  const name = `e2e-grouping-${Date.now()}`
  const summary = page.getByLabel(new RegExp(`^${name}、`))
  const stored = async () => {
    const rules = await (await page.request.get('/api/alerts/rules')).json() as {
      name: string; config: Record<string, unknown>
    }[]
    return rules.find((rule) => rule.name === name)?.config
  }

  await page.goto('/#/settings/alerts')
  await page.getByLabel('ルール名', { exact: true }).fill(name)
  await page.getByRole('combobox', { name: 'タイプ', exact: true }).selectOption('event_pattern')
  await expect(page.getByRole('combobox', { name: '通知のまとめ方', exact: true })).toHaveValue('host')
  await page.getByRole('button', { name: '追加' }).click()
  await expect(summary).toBeVisible()
  expect(await stored()).not.toHaveProperty('grouping')

  await summary.click()
  // 説明は畳んであるが、選択の説明としては読み上げる。
  await expect(page.getByLabel(`${name} の通知のまとめ方`)).toHaveAccessibleDescription(/^まとめると、同じデバイス ID/)
  await page.getByLabel(`${name} の通知のまとめ方`).selectOption('shared')
  await page.getByRole('button', { name: '保存' }).click()
  await expect(summary).toContainText('まとめて通知')
  expect(await stored()).toMatchObject({ grouping: 'shared' })

  await page.reload()
  await expect(summary).toContainText('まとめて通知')
  await summary.click()
  const grouping = page.getByLabel(`${name} の通知のまとめ方`)
  await expect(grouping).toHaveValue('shared')
  await grouping.selectOption('host')
  await page.getByRole('button', { name: '保存' }).click()
  await expect(summary).not.toContainText('まとめて通知')
  expect(await stored()).not.toHaveProperty('grouping')
  await expectNoErrorBanner(page)

  // 後片付け（共有の DB に残さない）。
  await page.reload()
  await summary.click()
  await page.getByRole('button', { name: '削除' }).click()
  await page.getByRole('alertdialog', { name: 'アラートルールの削除' }).getByRole('button', { name: '削除する' }).click()
  await expect(summary).toHaveCount(0)
})
