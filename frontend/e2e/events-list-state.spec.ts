import { expect, test } from './fixtures'
import { openMainTab } from './helpers'

/** イベント一覧の読み込み中と取得の失敗（Issue #500・#501）。 */
test.describe('イベント一覧の状態', () => {
  test('応答が遅いあいだは「読み込み中…」と aria-busy を出し、「全 0 件」と空の文言を出さない', async ({ page }) => {
    let release!: () => void
    const released = new Promise<void>((resolve) => { release = resolve })
    await page.route('**/api/events?**', async (route) => {
      await released
      await route.continue()
    })
    await page.goto('/')
    await openMainTab(page, 'イベント')

    const panel = page.locator('main .panel:visible')
    const list = panel.locator('.events-list')
    await expect(panel.getByRole('status').first()).toHaveText('読み込み中…')
    await expect(list).toHaveAttribute('aria-busy', 'true')
    await expect(panel.getByText('全 0 件')).toHaveCount(0)
    await expect(panel.getByText('条件に一致するイベントはありません')).toHaveCount(0)

    release()
    await expect(list).not.toHaveAttribute('aria-busy')
    await expect(panel.getByRole('status').first()).not.toHaveText('読み込み中…')
  })

  test('500 で失敗したら一覧の位置に「再試行」を出し、API が戻った後に押すと一覧を表示する', async ({ page }) => {
    let failing = true
    await page.route('**/api/events?**', (route) =>
      failing
        ? route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"Internal Server Error"}' })
        : route.continue(),
    )
    await page.goto('/')
    await openMainTab(page, 'イベント')

    const panel = page.locator('main .panel:visible')
    const list = panel.locator('.events-list')
    const alert = panel.getByRole('alert')
    await expect(alert).toContainText('イベントを取得できませんでした。')
    await expect(panel.getByRole('status').first()).toContainText('全 — 件')
    await expect(panel.getByText('全 0 件')).toHaveCount(0)
    await expect(panel.getByText('条件に一致するイベントはありません')).toHaveCount(0)
    await expect(panel.getByRole('button', { name: 'CSV をダウンロード' })).toBeDisabled()

    failing = false
    // キーボードで押しても、回復した後のフォーカスが失われない（一覧へ移る）
    await alert.getByRole('button', { name: '再試行' }).focus()
    await page.keyboard.press('Enter')
    await expect(panel.getByRole('status').first()).toHaveText(/^全 \d+ 件/)
    await expect(alert).toHaveCount(0)
    await expect(panel.getByText('全 — 件')).toHaveCount(0)
    await expect(list).toBeFocused()
  })
})
