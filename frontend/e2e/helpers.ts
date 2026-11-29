import { expect, type Page } from '@playwright/test'

export async function openMainTab(page: Page, label: string): Promise<void> {
  const nav = page.getByRole('navigation', { name: 'メインタブ' })
  const toggle = nav.getByRole('button', { name: /^タブを切り替え/ })
  const name = new RegExp(`^${label}(\\s|（|$)`)
  await expect(toggle).toBeVisible()
  const direct = nav.getByRole('button', { name })
  if (await direct.isVisible()) {
    await direct.click()
  } else {
    await toggle.click()
    await nav.getByRole('menuitemradio', { name }).click()
  }
}

/**
 * アプリ共通のエラーバナー（`role="alert"`）が表示されていないことを検証する。
 */
export async function expectNoErrorBanner(page: Page): Promise<void> {
  await expect(page.locator('[role="alert"]')).toHaveCount(0)
}

/**
 * アプリ共通のエラーバナー（`role="alert"`）が 1 件表示され、そのテキストに `substring` を含むことを検証する。
 */
export async function expectErrorBanner(
  page: Page,
  substring: string,
): Promise<void> {
  const alert = page.locator('[role="alert"]')
  await expect(alert).toHaveCount(1)
  await expect(alert).toContainText(substring)
}
