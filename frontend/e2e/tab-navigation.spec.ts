import { expect, test } from '@playwright/test'

test('三点メニューから全タブにアクセスでき、狭い画面でも設定への切り替えと履歴が同期する', async ({ page }) => {
  await page.route('**/api/dashboard/attention', (route) => route.fulfill({
    json: { notable_events_last_24h: 2, firing_alerts: 1 },
  }))
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto('/#/events')

  const nav = page.getByRole('navigation', { name: 'メインタブ' })
  const toggle = nav.getByRole('button', { name: /^タブを切り替え/ })
  const menu = nav.getByRole('menu', { name: 'タブを切り替え' })
  const allTabs = menu.getByRole('menuitemradio')
  const expectedLabels = [
    /^概要.*要注意あり/, 'イベント', 'ログ', 'グラフ', 'ダイジェスト', /^通知履歴.*要注意あり/,
    'チャット', 'タイムライン', 'インシデント', '設定',
  ]

  await expect(nav.getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page')
  await toggle.click()
  await expect(allTabs).toHaveText(expectedLabels)
  await expect(menu.getByRole('menuitemradio', { name: 'イベント' })).toHaveAttribute('aria-checked', 'true')
  await page.getByRole('heading', { name: 'vCenter Event Assistant' }).click()
  await expect(menu).toBeHidden()

  await nav.getByRole('button', { name: 'ダイジェスト' }).focus()
  await page.setViewportSize({ width: 520, height: 720 })
  await expect(nav.getByRole('button', { name: '設定', exact: true })).toBeHidden()
  await expect(toggle).toBeFocused()
  const track = nav.locator('.tabs__track')
  await expect(track).toHaveCSS('overflow-x', 'clip')

  await toggle.press('ArrowUp')
  await expect(allTabs.last()).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(allTabs.first()).toBeFocused()
  await allTabs.first().dispatchEvent('keydown', { key: 'ロ' })
  await expect(menu.getByRole('menuitemradio', { name: 'ログ' })).toBeFocused()
  await page.keyboard.press('Home')
  await expect(allTabs.first()).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(toggle).toBeFocused()

  await toggle.press('ArrowDown')
  await expect(allTabs).toHaveText(expectedLabels)
  await expect(allTabs.first()).toBeFocused()
  await page.keyboard.press('ArrowUp')
  await expect(allTabs.last()).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(menu).toBeHidden()
  await expect(toggle).toBeFocused()

  await toggle.press('Enter')
  await page.keyboard.press('End')
  await page.keyboard.press('Enter')
  await expect(menu).toBeHidden()
  await expect(toggle).toBeFocused()
  await expect(toggle).toHaveAccessibleName('タブを切り替え（現在: 設定）')
  await expect(page).toHaveURL(/#\/settings\/general$/)

  const settings = page.getByRole('navigation', { name: '設定', exact: true })
  await expect(settings).toBeVisible()
  await expect.poll(() => settings.evaluate((element) => ({
    horizontalOverflow: element.scrollWidth > element.clientWidth,
    verticalOverflow: element.scrollHeight > element.clientHeight,
  }))).toEqual({ horizontalOverflow: true, verticalOverflow: false })
  await settings.getByRole('button', { name: 'チャット', exact: true }).click()
  await expect(settings.getByRole('button', { name: 'チャット', exact: true })).toHaveAttribute('aria-selected', 'true')
  await expect.poll(() => settings.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0)

  await page.setViewportSize({ width: 1280, height: 720 })
  await expect(nav.getByRole('button', { name: 'ダイジェスト' })).toBeVisible()
  await toggle.click()
  await expect(menu.getByRole('menuitemradio', { name: '設定' })).toHaveAttribute('aria-checked', 'true')
  await page.keyboard.press('Tab')
  await expect(menu).toBeHidden()

  await page.evaluate(() => { window.location.hash = '#/events' })
  await expect(settings).toBeHidden()
  await page.goBack()
  await expect(settings.getByRole('button', { name: 'チャット', exact: true })).toHaveAttribute('aria-selected', 'true')
  await page.goForward()
  await expect(nav.getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page')
})

test('要注意ドットでタブ幅が増えるとメインタブ列の収まりを再計算する', async ({ page }) => {
  let showAttention!: () => void
  const releaseAttention = new Promise<void>((resolve) => { showAttention = resolve })
  await page.route('**/api/dashboard/attention', async (route) => {
    await releaseAttention
    await route.fulfill({ json: { notable_events_last_24h: 1, firing_alerts: 0 } })
  })
  await page.setViewportSize({ width: 600, height: 720 })
  await page.goto('/#/events')

  const nav = page.getByRole('navigation', { name: 'メインタブ' })
  const events = nav.getByRole('button', { name: 'イベント', exact: true })
  await page.evaluate(() => document.fonts.ready)
  const tightWidth = await events.evaluate((button) => {
    const trackRight = button.parentElement!.getBoundingClientRect().right
    const buttonRight = button.getBoundingClientRect().right
    return Math.ceil(window.innerWidth - (trackRight - buttonRight)) + 1
  })
  await page.setViewportSize({ width: tightWidth, height: 720 })
  try {
    await expect(events).toBeVisible()
  } finally {
    showAttention()
  }
  await expect(nav.getByRole('button', { name: /^概要.*要注意あり/ })).toBeVisible()
  await expect(events).toBeHidden()
  await expect(nav.getByRole('button', { name: 'タブを切り替え（現在: イベント）' })).toBeVisible()
})
