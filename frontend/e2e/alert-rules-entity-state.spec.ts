import { expect, test } from './fixtures'
import { USING_EXISTING_SERVER } from './credentials'
import { expectNoErrorBanner } from './helpers'

/**
 * 設定のアラートで、状態と期限のルール（Issue #576 の C3。センサーは C4）を追加・編集し、読み直しても残ること。期限の条件を全部外すと、
 * 日数も設定から消える（残すとサーバーが 422 にする）。追加と編集は、キーボードだけで行う。
 */
test('センサーの条件のルールを追加し、重さを変え、条件から外す', async ({ page }) => {
  test.skip(USING_EXISTING_SERVER, '既起動のサーバー')
  const name = `e2e-sensor-${Date.now()}`
  const summary = page.getByLabel(new RegExp(`^${name}、`))
  const row = page.locator('li.settings-list__item', { has: summary })
  const form = page.locator('form.alert-rules-add-form')
  const level = '知らせるセンサーの重さ'
  const stored = async () => {
    const rules = await (await page.request.get('/api/alerts/rules')).json() as { id: number; name: string; config: unknown }[]
    return rules.find((rule) => rule.name === name)
  }

  try {
    await page.goto('/#/settings/alerts')
    await form.getByLabel('ルール名', { exact: true }).fill(name)
    await form.getByLabel('タイプ').selectOption('entity_state')
    await form.getByLabel('センサーの異常').press('Space')
    await form.getByLabel(level).selectOption('yellow')
    await form.getByLabel('届かないマウント').press('Space')
    await form.getByRole('button', { name: '追加' }).press('Enter')
    await expect(summary).toContainText('センサーの異常（黄も）、届かないマウント')
    expect((await stored())?.config).toEqual({ conditions: ['sensor', 'mount_inaccessible'], sensor_level: 'yellow' })

    await page.reload()
    await summary.press('Enter')
    await expect(row.getByLabel(`${name} の${level}`)).toHaveValue('yellow')
    await row.getByLabel(`${name} の${level}`).selectOption('red')
    await row.getByRole('button', { name: '保存' }).press('Enter')
    await expect(summary).not.toContainText('（黄も）')
    expect((await stored())?.config).toEqual({ conditions: ['sensor', 'mount_inaccessible'] })
    await row.getByLabel(`${name} の${level}`).selectOption('yellow')
    await row.getByLabel('センサーの異常').press('Space')
    await expect(row.getByLabel(`${name} の${level}`)).toHaveCount(0)
    await row.getByRole('button', { name: '保存' }).press('Enter')
    await expect(summary).not.toContainText('センサーの異常')
    expect((await stored())?.config).toEqual({ conditions: ['mount_inaccessible'] })
    await expectNoErrorBanner(page)
  } finally {
    const left = await stored()
    if (left) await page.request.delete(`/api/alerts/rules/${left.id}`, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
  }
})

test('状態と期限のルールを追加し、条件と日数を変えて保存する', async ({ page }) => {
  // 既起動のサーバー（運用中のデータ）にはルールを作らない
  test.skip(USING_EXISTING_SERVER, '既起動のサーバー')
  const name = `e2e-state-${Date.now()}`
  const summary = page.getByLabel(new RegExp(`^${name}、`))
  const row = page.locator('li.settings-list__item', { has: summary })
  const form = page.locator('form.alert-rules-add-form')
  const daysLabel = '期限の何日前から知らせるか（日）'
  const stored = async () => {
    const rules = await (await page.request.get('/api/alerts/rules')).json() as {
      name: string; config: Record<string, unknown>
    }[]
    return rules.find((rule) => rule.name === name)?.config
  }

  try {
    await page.goto('/#/settings/alerts')
    await form.getByLabel('ルール名', { exact: true }).fill(name)
    await form.getByLabel('タイプ').selectOption('entity_state')
    // 条件を選ばずに Enter で送ると、理由を出して最初の条件へ移る。
    await form.getByLabel('ルール名', { exact: true }).press('Enter')
    await expect(form.getByText('条件を 1 つ以上選んでください。')).toBeVisible()
    await expect(form.getByLabel('ホストの時刻のずれ')).toBeFocused()
    await page.keyboard.press('Space')
    await expect(form.getByText('条件を 1 つ以上選んでください。')).toHaveCount(0)
    await form.getByLabel('ライセンスの期限').press('Space')
    await page.keyboard.press('Tab')
    await expect(form.getByLabel(daysLabel)).toBeFocused()
    await page.keyboard.type('60')
    await page.keyboard.press('Enter')
    await expect(summary).toContainText('ホストの時刻のずれ、ライセンスの期限')
    await expect(summary).toContainText('期限の 60 日前から・')
    // 条件を戻すと日数の欄は消えるので、次のルールの名前へ移る。
    await expect(form.getByLabel(daysLabel)).toHaveCount(0)
    await expect(form.getByLabel('ルール名', { exact: true })).toBeFocused()
    expect(await stored()).toEqual({ conditions: ['time_skew', 'license'], expiry_days: 60 })

    await page.reload()
    await summary.press('Enter')
    const license = row.getByLabel('ライセンスの期限')
    await expect(license).toBeChecked()
    await expect(row.getByLabel(`${name} の${daysLabel}`)).toHaveValue('60')
    await license.press('Space')
    await expect(row.getByText(/^保存すると、外した条件で発火中のアラートを、/)).toBeVisible()
    await expect(row.getByLabel(`${name} の${daysLabel}`)).toHaveCount(0)
    await row.getByLabel('届かないマウント').press('Space')
    // サーバーが断ったら、理由を条件の欄に出して移る（保存の間は欄が無効なので、戻してから移る）。
    await page.route('**/api/alerts/rules/*', (route) => route.fulfill({
      status: 422, json: { detail: 'unknown entity_state conditions: mount_inaccessible' },
    }), { times: 1 })
    await row.getByRole('button', { name: '保存' }).press('Enter')
    await expect(row.getByText('サーバーが受け付けない条件があります（届かないマウント）。外してから保存してください。')).toBeVisible()
    await expect(row.getByLabel('届かないマウント')).toBeFocused()
    // 欄の理由も role="alert" なので、上の帯だけを確かめる。
    await expect(page.locator('.app-error-banner')).toHaveCount(0)
    await row.getByRole('button', { name: '保存' }).press('Enter')
    await expect(summary).toContainText('ホストの時刻のずれ、届かないマウント')
    expect(await stored()).toEqual({ conditions: ['time_skew', 'mount_inaccessible'] })

    await page.reload()
    await summary.click()
    await expect(row.getByLabel('届かないマウント')).toBeChecked()
    await expect(license).not.toBeChecked()
    await expectNoErrorBanner(page)
  } finally {
    // 後片付け（途中で落ちても、共有の DB に残さない）。
    const rules = await (await page.request.get('/api/alerts/rules')).json() as { id: number; name: string }[]
    for (const { id } of rules.filter((rule) => rule.name === name)) {
      const deleted = await page.request.delete(`/api/alerts/rules/${id}`, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      expect(deleted.status()).toBe(204)
    }
  }
})
