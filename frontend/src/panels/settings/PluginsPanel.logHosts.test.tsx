import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AuthContext, AUTH_DISABLED_ME } from '../../auth/authContext'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { PluginsPanel } from './PluginsPanel'

vi.mock('./PluginSetupPanel', () => ({
  default: ({ onApplied, onShowLogHosts }: { onApplied: () => Promise<void>; onShowLogHosts: () => void }) => <>
    <button type="button" onClick={() => void onApplied()}>適用</button>
    <button type="button" onClick={onShowLogHosts}>区画へ</button>
  </>,
}))

const collector = {
  id: 'vea.remote.logs', display_name: 'ログ', source: 'builtin', status: 'enabled', error: null, version: '1',
  api_version: 1, data_kinds: ['log'], interval_seconds: 60, timeout_seconds: 45, configuration_available: true, runs: [],
}
const heading = () => screen.findByRole('heading', { name: 'ログのホストの対応' })

let vcenters: unknown[] = []

function renderPanel({ management = false, admin = true, collectorsStatus = 200 } = {}) {
  let generation = 0
  const onError = vi.fn()
  const urls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    urls.push(url)
    if (url === '/api/log-hosts') return Response.json({ settings_readable: true, unreadable_collectors: [], vcenters })
    if (url === '/api/plugins/installed') {
      return Response.json({ management_enabled: true, index_install_enabled: false, plugins: [] })
    }
    generation += 1
    return Response.json(
      { generation, collectors: [collector], management_enabled: management, reload_required: false },
      { status: collectorsStatus },
    )
  }))
  const tree = (active: boolean) => (
    <AuthContext.Provider value={{ me: AUTH_DISABLED_ME, hasRole: () => admin, logout: async () => {}, refresh: async () => {} }}>
      <TimeZoneProvider><PluginsPanel onError={onError} active={active} /></TimeZoneProvider>
    </AuthContext.Provider>
  )
  const { rerender } = render(tree(true))
  return Object.assign(() => urls.filter((url) => url === '/api/log-hosts').length, { hide: () => rerender(tree(false)) })
}

describe('プラグインの設定の、ログのホストの対応の区画', () => {
  afterEach(() => {
    vcenters = []
    vi.unstubAllGlobals()
  })

  it('画面が隠れたら、区画の確認も取りやめる', async () => {
    const host = { host_moid: 'host-1', host_name: 'esx01' }
    vcenters = [{
      vcenter_id: 'vc', vcenter_name: '東京', inventory_synced: true, inventory_hosts: [host], hosts_total: 1,
      hosts: [{
        host: 'b1', link: { id: 'l', revision: 'r', vcenter_id: 'vc', host: 'b1', ...host }, link_status: 'ok',
        ambiguous: false, candidates: [],
      }],
    }]
    const panel = renderPanel()
    fireEvent.click(await screen.findByRole('button', { name: 'b1（東京）の対応を外す' }))
    await screen.findByRole('alertdialog')
    panel.hide()
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
  })

  it('プラグイン管理が無効でも、admin には出す', async () => {
    const reads = renderPanel()
    expect(await heading()).toBeInTheDocument()
    expect(await screen.findByText('vCenter が登録されていません。')).toBeInTheDocument()
    expect(reads()).toBe(1)
  })

  it('プラグインの一覧を読めなくても、区画は使える', async () => {
    renderPanel({ collectorsStatus: 503 })
    expect(await heading()).toBeInTheDocument()
  })

  it('admin 以外には出さず、一覧の API も呼ばない', async () => {
    const reads = renderPanel({ admin: false })
    await screen.findByText('vea.remote.logs')
    expect(screen.queryByRole('heading', { name: 'ログのホストの対応' })).toBeNull()
    expect(reads()).toBe(0)
  })

  it('収集の設定を適用すると取り直し、完了の画面から区画へ移れる', async () => {
    const reads = renderPanel({ management: true })
    fireEvent.click(await screen.findByRole('button', { name: 'ログ の詳細を開く' }))
    fireEvent.click(screen.getByRole('button', { name: '設定を始める' }))
    await waitFor(() => expect(reads()).toBe(1))
    fireEvent.click(screen.getByRole('button', { name: '適用' }))
    await waitFor(() => expect(reads()).toBe(2))
    fireEvent.click(screen.getByRole('button', { name: '区画へ' }))
    expect(await heading()).toHaveFocus()
  })
})
