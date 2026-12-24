import { expect, test } from './fixtures'
import { USING_EXISTING_SERVER } from './credentials'
import { expectNoErrorBanner } from './helpers'

/**
 * 設定のアラートで、イベントスコアのルールのアラートの分け方（Issue #576 の B3）を保存し、読み直しても残ること。
 * 種別ごとに戻したときは、設定からキーを消す。
 */
test('イベントスコアのルールの分け方を保存し、種別ごとに戻すとキーを消す', async ({ page }) => {
  // 既起動のサーバー（運用中のデータ）にはルールを作らない
  test.skip(USING_EXISTING_SERVER, '既起動のサーバー')
  const name = `e2e-key-by-${Date.now()}`
  const summary = page.getByLabel(new RegExp(`^${name}、`))
  const row = page.locator('li.settings-list__item', { has: summary })
  const keyBy = page.getByLabel(`${name} のアラートの分け方`)
  const stored = async () => {
    const rules = await (await page.request.get('/api/alerts/rules')).json() as {
      name: string; config: Record<string, unknown>
    }[]
    return rules.find((rule) => rule.name === name)?.config
  }

  await page.goto('/#/settings/alerts')
  await page.getByLabel('ルール名', { exact: true }).fill(name)
  const newKeyBy = page.getByRole('combobox', { name: 'アラートの分け方', exact: true })
  await expect(newKeyBy).toHaveValue('event_type')
  await newKeyBy.selectOption('entity')
  await expect(newKeyBy).toHaveAccessibleDescription(/通知を出さずに自動で解消します。/)
  await page.getByRole('button', { name: '追加' }).click()
  await expect(summary).toContainText('・対象ごと')
  expect(await stored()).toEqual({ threshold: 60, cooldown_minutes: 10, key_by: 'entity' })

  await page.reload()
  await summary.click()
  await expect(keyBy).toHaveValue('entity')

  // キーボードで種別ごとに戻す。保存する前に、切り替えで起きることを出す。
  await keyBy.focus()
  await page.keyboard.press('ArrowUp')
  await expect(keyBy).toHaveValue('event_type')
  await expect(row.getByText('保存すると、発火中のアラートを通知を出さずに解消します。')).toBeVisible()
  await row.getByRole('button', { name: '保存' }).click()
  await expect(summary).not.toContainText('対象ごと')
  expect(await stored()).toEqual({ threshold: 60, cooldown_minutes: 10 })

  await page.reload()
  await summary.click()
  await expect(keyBy).toHaveValue('event_type')
  await expectNoErrorBanner(page)

  // 後片付け（共有の DB に残さない）。
  await row.getByRole('button', { name: '削除' }).click()
  await page.getByRole('alertdialog', { name: 'アラートルールの削除' }).getByRole('button', { name: '削除する' }).click()
  await expect(summary).toHaveCount(0)
})
