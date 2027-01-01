import type { Page } from '@playwright/test'

import { expect, test } from './fixtures'
import { expectNoErrorBanner } from './helpers'

/**
 * IP で集めたログに、設定の画面でホストの対応を付けると、そのホストで絞ったタイムラインに出て、外すと出なくなる（Issue #569 の PR D）。
 * 専用のサーバー（playwright.config.ts の log-host-links プロジェクト。シードつき・認証は無効）で、応答を差し替えずに通す。
 */
const NOTATION = '192.0.2.21'
const HEADERS = { 'X-Requested-With': 'XMLHttpRequest' }

type LogHosts = { vcenters: {
  vcenter_id: string; vcenter_name: string
  inventory_hosts: { host_moid: string; host_name: string }[]
  hosts: { host: string; link: { id: string; revision: string; host_moid: string } | null }[]
}[] }

async function readLogHost(page: Page) {
  const { vcenters: [vcenter] } = await (await page.request.get('/api/log-hosts')).json() as LogHosts
  return { vcenter, link: vcenter.hosts.find(({ host }) => host === NOTATION)?.link ?? null }
}
async function removeLink(page: Page) {
  const { link } = await readLogHost(page)
  if (link) await page.request.delete(`/api/log-hosts/links/${link.id}?revision=${link.revision}`, { headers: HEADERS })
}

test('IP で集めたログにホストの対応を付けるとタイムラインに出て、外すと出なくなる', async ({ page }) => {
  // やり直し（CI の再試行）でも、対応の無い所から始める。
  await removeLink(page)
  const { vcenter } = await readLogHost(page)
  const [target] = vcenter.inventory_hosts
  const params = new URLSearchParams({
    from: new Date(Date.now() - 3 * 3600_000).toISOString(), to: new Date().toISOString(),
    vcenter_id: vcenter.vcenter_id, entity_moid: target.host_moid,
  })
  const items = page.getByRole('region', { name: '出来事の一覧' })
  const logRow = items.getByRole('listitem').filter({ hasText: NOTATION })
  const noLogs = page.getByRole('region', { name: '件数の推移' }).getByText(/^対象名も、使えるログのホストの対応も無いため/)
  const openTimeline = async () => {
    // ハッシュだけの移動では読み込み直さないので、一度離れる。
    await page.goto('about:blank')
    await page.goto(`/#/timeline?${params}`)
    await expect(page.getByRole('status', { name: 'タイムラインの読み込み' })).toContainText('件の出来事を表示しています')
  }
  const openSettings = async () => {
    await page.goto('about:blank')
    await page.goto('/#/settings/plugins')
  }
  const name = `${NOTATION}（${vcenter.vcenter_name}）`
  const row = page.getByRole('region', { name: 'ログのホストの対応' }).getByRole('listitem').filter({ hasText: NOTATION })
  const targetText = `${target.host_name}（${target.host_moid}）`

  try {
    await openTimeline()
    await expect(noLogs).toBeVisible()
    await expect(logRow).toHaveCount(0)

    // キーボードだけで付ける。
    await openSettings()
    await row.getByRole('button', { name: `${name}の対応を付ける` }).press('Enter')
    const select = row.getByLabel('結ぶ ESXi ホスト')
    await expect(select).toBeFocused()
    await select.selectOption(target.host_moid)
    await row.getByRole('button', { name: '内容を確かめる' }).press('Enter')
    const dialog = page.getByRole('alertdialog')
    await expect(dialog).toContainText(targetText)
    await dialog.getByRole('button', { name: '対応を付ける' }).press('Enter')
    await expect(row).toContainText('対応を付けました。')
    await expect(row).toContainText('使用中')
    await expect(row.getByRole('button', { name: `${name}の対応を付け替える` })).toBeFocused()
    expect((await readLogHost(page)).link?.host_moid).toBe(target.host_moid)

    await openTimeline()
    await expect(logRow.first()).toBeVisible()
    await expect(noLogs).toHaveCount(0)

    await openSettings()
    await row.getByRole('button', { name: `${name}の対応を外す` }).click()
    await expect(dialog).toContainText(targetText)
    await dialog.getByRole('button', { name: '対応を外す' }).click()
    await expect(row).toContainText('対応を外しました。')
    await expect(row).toContainText('対応なし')
    await expectNoErrorBanner(page)

    await openTimeline()
    await expect(noLogs).toBeVisible()
    await expect(logRow).toHaveCount(0)
  } finally {
    await removeLink(page)
  }
})
