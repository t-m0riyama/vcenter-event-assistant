import { expect, test } from './fixtures'

/** 症状から調査を始める（Issue #554）。対象の候補は `/api/search` を差し替えて決め、タイムラインは本物のサーバーで開く。 */

const VC = '11111111-1111-4111-8111-111111111111'

test('概要で症状と対象を選ぶと、症状の条件のタイムラインが 1 回の操作で開き、案内が出る。案内を閉じると URL から症状が消え、フォーカスは要約の行の入口へ移る', async ({ page }) => {
  const searchedTypes: string[][] = []
  await page.route('**/api/search?*', (route) => {
    searchedTypes.push(new URL(route.request().url()).searchParams.getAll('entity_types'))
    return route.fulfill({
    json: {
      query: 'db',
      entities: {
        items: [
          { vcenter_id: VC, vcenter_name: 'vc-a', moid: 'vm-42', entity_type: 'VirtualMachine', name: 'db-01', removed_at: null },
          { vcenter_id: VC, vcenter_name: 'vc-a', moid: 'host-7', entity_type: 'HostSystem', name: 'db-host', removed_at: null },
        ],
        total: 2,
      },
      event_types: { items: [], total: 0 },
      incidents: { items: [], total: 0 },
    },
    })
  })
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto('/#/summary')

  const attention = page.getByRole('region', { name: '対処が必要なもの' })
  await attention.getByRole('button', { name: '症状から調査を始める' }).click()
  const dialog = page.getByRole('dialog', { name: '症状から調査を始める' })
  await dialog.getByRole('radio', { name: 'VM が遅い' }).check()
  await dialog.getByRole('searchbox', { name: /対象を探す/ }).fill('db')
  const candidates = dialog.getByRole('list', { name: '対象の候補' })
  // VM が遅いでは VM とホストだけをサーバーで探す
  await expect(candidates.getByRole('button')).toHaveText(['db-01（VM・vc-a）', 'db-host（ホスト・vc-a）'])
  expect(searchedTypes.at(-1)).toEqual(['VirtualMachine', 'HostSystem'])
  await candidates.getByRole('button', { name: 'db-01（VM・vc-a）' }).click()
  await dialog.getByRole('button', { name: 'タイムラインを開く' }).click()

  await expect(page).toHaveURL(/#\/timeline\?/)
  const params = new URL(page.url().replace('#/timeline', '/timeline')).searchParams
  expect(Object.fromEntries(params)).toEqual({
    range: '6h',
    vcenter_id: VC,
    entity: 'db-01',
    entity_moid: 'vm-42',
    sources: 'event,alert,metric',
    symptom: 'vm-slow',
  })
  const guide = page.getByRole('region', { name: '症状の案内' })
  await expect(guide).toContainText('症状「VM が遅い」から調査しています')
  await expect(guide).toContainText('原因は判定していません')
  await expect(guide.getByRole('listitem').first()).toBeVisible()
  // 最初に開く手掛かりのタブは、VM が遅いでは「初出と平常比較」
  await expect(page.getByRole('tab', { name: /^初出と平常比較/ })).toHaveAttribute('aria-selected', 'true')

  await guide.getByRole('button', { name: '案内を閉じる' }).click()
  await expect(guide).toBeHidden()
  await expect(page).not.toHaveURL(/symptom=/)
  await expect(page).toHaveURL(/entity_moid=vm-42/)
  // 閉じたら、要約の行に戻る入口へフォーカスを移す
  await expect(page.locator('.timeline-lead').getByRole('button', { name: '症状から調査を始める' })).toBeFocused()
})
