import { expect, test } from './fixtures'
import { USING_EXISTING_SERVER } from './credentials'
import { expectNoErrorBanner } from './helpers'

/**
 * 設定のアラートで、ルールの通知先（Issue #576 の E4）を選んで保存し、一覧と読み直しに出ること。
 * 送り先の一覧だけを差し替える（サーバーの設定には無い）。サーバーは設定に無い名前も保存するので、保存は本物の API を通す。
 */
test('通知先を選んで保存すると一覧に出て、触らない保存では変わらない', async ({ page }) => {
  // 既起動のサーバー（運用中のデータ）にはルールを作らない
  test.skip(USING_EXISTING_SERVER, '既起動のサーバー')
  await page.route('**/api/alerts/webhooks', (route) => route.fulfill({
    json: [{ name: 'ops', format: 'json' }, { name: 'chat', format: 'teams' }],
  }))
  const name = `e2e-targets-${Date.now()}`
  const summary = page.getByLabel(new RegExp(`^${name}、`))
  const row = page.locator('li.settings-list__item', { has: summary })
  const field = page.getByRole('group', { name: `${name} の通知先` })
  const stored = async () => {
    const rules = await (await page.request.get('/api/alerts/rules')).json() as {
      name: string; notify_targets: string[] | null
    }[]
    return rules.find((rule) => rule.name === name)?.notify_targets
  }

  await page.goto('/#/settings/alerts')
  await page.getByLabel('ルール名', { exact: true }).fill(name)
  await expect(page.getByRole('group', { name: '通知先', exact: true }).getByRole('checkbox', { name: 'メール' })).toBeChecked()
  await page.getByRole('button', { name: '追加' }).click()
  await expect(summary).toContainText('通知先: メール')
  expect(await stored()).toBeNull()

  // 触らずにほかの欄だけを保存しても、未設定のまま
  await summary.click()
  await page.getByLabel(`${name} のしきい値`).fill('70')
  await row.getByRole('button', { name: '保存' }).click()
  await expect(summary).toContainText('スコア 70 以上')
  expect(await stored()).toBeNull()

  // キーボードだけで選び、保存する
  const mail = field.getByRole('checkbox', { name: 'メール' })
  const ops = field.getByRole('checkbox', { name: 'Webhook ops（JSON 形式）' })
  await mail.focus()
  await page.keyboard.press('Space')
  await expect(field.getByText(/^通知先がありません。/)).toBeVisible()
  await page.keyboard.press('Tab')
  await expect(ops).toBeFocused()
  await page.keyboard.press('Space')
  await expect(field.getByText(/^メールが通知先に無いため、このルールの発火のメールは届きません。/)).toBeVisible()
  await row.getByRole('button', { name: '保存' }).focus()
  await page.keyboard.press('Enter')
  await expect(summary).toContainText('通知先: Webhook ops')
  expect(await stored()).toEqual(['webhook:ops'])

  await page.reload()
  await expect(summary).toContainText('通知先: Webhook ops')
  await summary.click()
  await expect(ops).toBeChecked()
  await expect(mail).not.toBeChecked()
  await expectNoErrorBanner(page)

  // 後片付け（共有の DB に残さない）。
  await row.getByRole('button', { name: '削除' }).click()
  await page.getByRole('alertdialog', { name: 'アラートルールの削除' }).getByRole('button', { name: '削除する' }).click()
  await expect(summary).toHaveCount(0)
})
