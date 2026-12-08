import { expect, test } from './fixtures'
import { expectNoErrorBanner, openMainTab } from './helpers'

/**
 * 設定の vCenter の一覧で、状態の読み取り（Issue #564）の収集の状態が見えること。
 * テスト用のサーバーは空の DB を共有するので、vCenter を作らずに一覧と収集の状態を差し替える。
 */
test('vCenter の一覧に状態の読み取りの最後の成功と失敗が出る', async ({ page }) => {
  const id = '11111111-1111-4111-8111-111111111111'
  await page.route('**/api/vcenters', (route) => route.fulfill({
    json: [{
      id, name: 'e2e-state-vc', host: 'vc.example.local', protocol: 'https', port: 443, username: 'operator',
      is_enabled: true, verify_ssl: true, created_at: '2026-12-08T00:00:00Z',
    }],
  }))
  await page.route('**/api/inventory/status', (route) => route.fulfill({
    json: {
      enabled: true, config_enabled: true, state_enabled: true, interval_seconds: 600, timeout_seconds: 300,
      vcenters: [{
        vcenter_id: id, vcenter_name: 'e2e-state-vc', is_enabled: true,
        first_success_at: '2026-12-08T00:00:00Z', last_started_at: '2026-12-08T00:10:00Z',
        last_success_at: '2026-12-08T00:10:05Z', last_failure_at: null, last_error: null,
        last_warning: null, last_warning_at: null, object_count: 30, relation_count: 40,
        config_last_success_at: '2026-12-08T00:10:08Z',
        state_first_success_at: '2026-12-08T00:00:00Z', state_last_started_at: '2026-12-08T00:00:00Z',
        state_last_success_at: '2026-12-08T00:00:05Z', state_last_failure_at: '2026-12-08T00:10:06Z',
        state_last_error: 'EntityStateReadTimeout: 状態の読み取りがタイムアウトしました。',
        state_last_warning: null, state_last_warning_at: null, state_object_count: 23,
      }],
    },
  }))
  await page.goto('/')
  await openMainTab(page, '設定')
  await page.getByRole('button', { name: 'vCenter' }).click()

  const group = page.getByRole('group', { name: '状態の読み取り' })
  await expect(group).toBeVisible()
  await expect(group.getByText('失敗中')).toBeVisible()
  await expect(group.getByText('最後の成功')).toBeVisible()
  await expect(group.getByText('最後の失敗')).toBeVisible()
  await expect(group.getByText('VM とホスト 23 件')).toBeVisible()
  await expect(page.getByRole('group', { name: '構成の読み取り' }).getByText('失敗中')).toHaveCount(0)
  await expectNoErrorBanner(page)
})
