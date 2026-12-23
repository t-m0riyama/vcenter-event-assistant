import { expect, test } from './fixtures'
import { USING_EXISTING_SERVER } from './credentials'
import { expectNoErrorBanner } from './helpers'

/**
 * 設定のアラートで、メトリクスのルールに続いた時間の条件（Issue #576 の A2）を付けて保存し、読み直しても残ること。
 * 空に戻したときは、設定からキーを消す。
 */
test('メトリクスのルールの続いた時間を保存し、空に戻すとキーを消す', async ({ page }) => {
  // 既起動のサーバー（運用中のデータ）にはルールを作らない
  test.skip(USING_EXISTING_SERVER, '既起動のサーバー')
  const name = `e2e-duration-${Date.now()}`
  const summary = page.getByLabel(new RegExp(`^${name}、`))
  const row = page.locator('li.settings-list__item', { has: summary })
  const forField = page.getByLabel(`${name} の発火までの時間（分）`)
  const resolveField = page.getByLabel(`${name} の解消までの時間（分）`)
  const stored = async () => {
    const rules = await (await page.request.get('/api/alerts/rules')).json() as {
      name: string; config: Record<string, unknown>
    }[]
    return rules.find((rule) => rule.name === name)?.config
  }

  await page.goto('/#/settings/alerts')
  await page.getByLabel('ルール名', { exact: true }).fill(name)
  await page.getByRole('combobox', { name: 'タイプ', exact: true }).selectOption('metric_threshold')
  await page.getByLabel('しきい値', { exact: true }).fill('90')
  await page.getByLabel('発火までの時間（分）', { exact: true }).fill('10')
  await page.getByRole('button', { name: '追加' }).click()
  await expect(summary).toContainText('10 分続いたら発火')
  expect(await stored()).toEqual({ metric_key: 'host.cpu.usage_pct', threshold: 90, for_minutes: 10 })

  await summary.click()
  await resolveField.fill('5')
  await row.getByRole('button', { name: '保存' }).click()
  await expect(summary).toContainText('しきい値未満が 5 分続いたら解消')

  await page.reload()
  await summary.click()
  await expect(forField).toHaveValue('10')
  await expect(resolveField).toHaveValue('5')

  // 範囲の外の値は、送らずに欄で止める。
  await forField.fill('1441')
  await row.getByRole('button', { name: '保存' }).click()
  await expect(forField).toBeFocused()
  await expect(forField).toHaveAccessibleDescription(/^0〜1440 の整数（分）で入力してください。/)
  expect(await stored()).toMatchObject({ for_minutes: 10, resolve_minutes: 5 })

  await forField.fill('')
  await resolveField.fill('0')
  await row.getByRole('button', { name: '保存' }).click()
  await expect(summary).not.toContainText('続いたら')
  expect(await stored()).toEqual({ metric_key: 'host.cpu.usage_pct', threshold: 90 })
  await expectNoErrorBanner(page)

  // 後片付け（共有の DB に残さない）。
  await row.getByRole('button', { name: '削除' }).click()
  await page.getByRole('alertdialog', { name: 'アラートルールの削除' }).getByRole('button', { name: '削除する' }).click()
  await expect(summary).toHaveCount(0)
})
