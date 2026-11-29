import { expect, test } from '@playwright/test'
import { openMainTab } from './helpers'

test.describe('アプリのスモーク', () => {
  test('見出し・タブ遷移・設定の一般でエラーが出ない', async ({ page }) => {
    await page.goto('/')

    await expect(
      page.getByRole('heading', { name: 'vCenter Event Assistant' }),
    ).toBeVisible()

    const tabs = ['概要', 'イベント', 'グラフ', 'ダイジェスト', '設定'] as const
    for (const name of tabs) {
      await openMainTab(page, name)
      await expect(page.locator('[role="alert"]')).toHaveCount(0)
    }

    await page.getByRole('button', { name: '一般' }).click()
    await expect(
      page.getByText(
        'ライト、ダーク、または OS の表示設定に合わせた外観を選択します。設定はこのブラウザに保存されます。',
      ),
    ).toBeVisible()
    await expect(
      page.getByText('日時の表示に使用するタイムゾーンです。設定はこのブラウザに保存されます。'),
    ).toBeVisible()
    await expect(page.locator('[role="alert"]')).toHaveCount(0)
  })
})
