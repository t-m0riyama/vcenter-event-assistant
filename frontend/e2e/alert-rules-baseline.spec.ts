import { expect, test } from './fixtures'
import { USING_EXISTING_SERVER } from './credentials'
import { expectNoErrorBanner } from './helpers'

/**
 * 設定のアラートで、平常との比較のルール（Issue #576 の D2）を追加・編集し、読み直しても残ること。
 * 追加・除く種別の入力・保存は、キーボードだけで行う。
 */
test('平常との比較のルールを追加し、除く種別を変え、空に戻す', async ({ page }) => {
  // 既起動のサーバー（運用中のデータ）にはルールを作らない
  test.skip(USING_EXISTING_SERVER, '既起動のサーバー')
  const name = `e2e-baseline-${Date.now()}`
  const label = '除く種別（1 行に 1 つ）'
  const summary = page.getByLabel(new RegExp(`^${name}、`))
  const row = page.locator('li.settings-list__item', { has: summary })
  const form = page.locator('form.alert-rules-add-form')
  const excluded = row.getByLabel(`${name} の${label}`)
  const stored = async () => {
    const rules = await (await page.request.get('/api/alerts/rules')).json() as { name: string; config: unknown }[]
    return rules.find((rule) => rule.name === name)?.config
  }

  // 候補は、サーバーにイベントが無くても確かめられるように差し替える。
  await page.route('**/api/events/event-types?*', (route) => route.fulfill({ json: { event_types: ['vim.event.Known'] } }))
  try {
    await page.goto('/#/settings/alerts')
    await form.getByLabel('ルール名', { exact: true }).fill(name)
    await form.getByLabel('タイプ').selectOption('baseline_unusual')
    await expect(form.getByLabel(label)).toHaveAccessibleDescription(/使い始めの約 2 週間は、.*回復は知らせません。/)
    // 多すぎると、理由を出して欄に移り、送らない。
    await form.getByLabel(label).fill(Array.from({ length: 201 }, (_, i) => `t${i}`).join('\n'))
    await form.getByRole('button', { name: '追加', exact: true }).press('Enter')
    await expect(form.getByText('除く種別は 200 件までです（今は 201 件）。減らしてから保存してください。')).toBeVisible()
    await expect(form.getByLabel(label)).toBeFocused()
    expect(await stored()).toBeUndefined()

    await page.keyboard.press('ControlOrMeta+A')
    await page.keyboard.type(' vim.event.First ')
    await page.keyboard.press('Enter')
    await page.keyboard.press('Enter')
    await page.keyboard.type('vim.event.First')
    // 候補から加える。Enter でフォームは送られない。
    await page.keyboard.press('Tab')
    await expect(form.getByLabel('記録のある種別から探す')).toBeFocused()
    await page.keyboard.type('vim.event.Known')
    // 加えずに「追加」を押すと、止めて候補の欄へ戻す。
    await form.getByRole('button', { name: '追加', exact: true }).press('Enter')
    await expect(form.getByText('まだ加えていない種別があります。「加える」を押すか、欄を空にしてください。')).toBeVisible()
    await expect(form.getByLabel('記録のある種別から探す')).toBeFocused()
    expect(await stored()).toBeUndefined()
    await page.keyboard.press('Tab')
    await page.keyboard.press('Enter')
    await expect(form.getByRole('status')).toHaveText('「vim.event.Known」を加えました。')
    expect(await stored()).toBeUndefined()
    await form.getByRole('button', { name: '追加', exact: true }).press('Enter')
    await expect(summary).toContainText('平常より多いイベント種別（除く種別 2 件）')
    await expect(form.getByLabel(label)).toHaveValue('')
    expect(await stored()).toEqual({ exclude_event_types: ['vim.event.First', 'vim.event.Known'] })

    await page.reload()
    await summary.press('Enter')
    await expect(excluded).toHaveValue('vim.event.First\nvim.event.Known')
    // 材料だけを変えても、除く種別は残る。
    await row.getByLabel(`${name} の発火の時点の材料を保存する`).press('Space')
    await row.getByRole('button', { name: '保存' }).press('Enter')
    await expect(summary).toContainText('材料を保存')
    expect(await stored()).toEqual({ exclude_event_types: ['vim.event.First', 'vim.event.Known'], capture_evidence: true })

    await excluded.focus()
    // 先頭に 1 行足す（末尾へ移るキーは OS で違う）。
    await page.keyboard.press('ControlOrMeta+A')
    await page.keyboard.press('ArrowLeft')
    await page.keyboard.type('vim.event.Third')
    await page.keyboard.press('Enter')
    await expect(row.getByText(/^保存すると、加えた種別で発火中のアラートを、/)).toBeVisible()
    await row.getByRole('button', { name: '保存' }).press('Enter')
    await expect(summary).toContainText('除く種別 3 件')
    await page.reload()
    await summary.press('Enter')
    await expect(excluded).toHaveValue('vim.event.Third\nvim.event.First\nvim.event.Known')

    await excluded.focus()
    await page.keyboard.press('ControlOrMeta+A')
    await page.keyboard.press('Delete')
    await row.getByRole('button', { name: '保存' }).press('Enter')
    await expect(summary).not.toContainText('除く種別')
    expect(await stored()).toEqual({ capture_evidence: true })
    await expectNoErrorBanner(page)
  } finally {
    // 後片付け（共有の DB に残さない）。
    const rules = await (await page.request.get('/api/alerts/rules')).json() as { id: number; name: string }[]
    const created = rules.find((rule) => rule.name === name)
    if (created) {
      await page.request.delete(`/api/alerts/rules/${created.id}`, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
    }
  }
})
