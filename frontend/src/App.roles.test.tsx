/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Me, Role } from './api/schemas'
import { AuthContext } from './auth/authContext'
import { roleAtLeast } from './auth/roles'
import { emptyViewResponse } from './test/timelineViewFixtures'

vi.mock('./panels/metrics/MetricsPanel', () => ({ MetricsPanel: () => <div /> }))

import App from './App'

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

const VCENTER = {
  id: '11111111-1111-4111-8111-111111111111',
  name: 'vc-lab',
  host: 'vc.example.com',
  protocol: 'https',
  port: 443,
  username: 'reader',
  verify_ssl: true,
  is_enabled: true,
  created_at: '2026-01-01T00:00:00Z',
}

const ALERT_RULE = {
  id: 7,
  name: '高スコアイベント',
  rule_type: 'event_score',
  is_enabled: true,
  alert_level: 'warning',
  config: { threshold: 60, cooldown_minutes: 45 },
  created_at: '2026-01-01T00:00:00Z',
  revision: '81d535f3-9d2b-4050-a276-284566833a48',
}

function mockDiagnosticsConfig(enabled: boolean | undefined) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input)
    if (path === '/api/config') return jsonResponse({
      event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300,
      diagnostics_enabled: enabled,
    })
    if (path === '/api/diagnostics/commands') return jsonResponse({ builtin: [], custom: [], parameter_types: [] })
    return jsonResponse([])
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const refresh = async () => {}

function renderAs(role: Role, overrides: Partial<Me> = {}) {
  const me: Me = {
    auth_enabled: true,
    username: `${role}-user`,
    display_name: null,
    role,
    realm: 'local',
    can_change_password: true,
    ...overrides,
  }
  return render(
    <AuthContext.Provider value={{ me, hasRole: (r) => roleAtLeast(me.role, r), logout: async () => {}, refresh }}>
      <App />
    </AuthContext.Provider>,
  )
}

function mainNav(): HTMLElement {
  const el = document.querySelector('nav.tabs')
  if (!el) throw new Error('nav.tabs not found')
  return el as HTMLElement
}

async function openSettings(label: string) {
  fireEvent.click(within(mainNav()).getByRole('button', { name: '設定' }))
  const subNav = await screen.findByRole('navigation', { name: '設定' })
  fireEvent.click(within(subNav).getByRole('button', { name: label }))
}

describe('App のロールによる出し分け', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/')
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/api/config')) {
          return Promise.resolve(
            jsonResponse({ event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300 }),
          )
        }
        if (url.includes('/api/vcenters')) return Promise.resolve(jsonResponse([VCENTER]))
        if (url === '/api/incident-timeline/view') return Promise.resolve(jsonResponse(emptyViewResponse()))
        if (url === '/api/inventory/status') {
          return Promise.resolve(jsonResponse({
            enabled: true,
            config_enabled: true,
            interval_seconds: 600,
            timeout_seconds: 300,
            vcenters: [{
              vcenter_id: VCENTER.id,
              vcenter_name: VCENTER.name,
              is_enabled: VCENTER.is_enabled,
              first_success_at: null,
              last_started_at: null,
              last_success_at: null,
              last_failure_at: null,
              last_error: null,
              last_warning: null,
              last_warning_at: null,
              object_count: null,
              relation_count: null,
            }],
          }))
        }
        if (url.includes('/api/event-score-rules')) {
          return Promise.resolve(jsonResponse([{ id: 1, event_type: 'vim.event.VmPoweredOnEvent', score_delta: 10 }]))
        }
        if (url.includes('/api/alerts/rules')) return Promise.resolve(jsonResponse([ALERT_RULE]))
        if (url.includes('/api/auth/users')) return Promise.resolve(jsonResponse([]))
        if (url.includes('/api/auth/directories/policy')) {
          return Promise.resolve(jsonResponse({ allow_insecure_tls: true, allow_no_transport_security: true }))
        }
        if (url.includes('/api/auth/directories')) return Promise.resolve(jsonResponse([]))
        return Promise.resolve(new Response('not found', { status: 404 }))
      }),
    )
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('viewer にはチャットタブを出さず、URL で開いても概要に戻す', async () => {
    window.history.replaceState(null, '', '/#/chat')
    renderAs('viewer')
    await waitFor(() => expect(window.location.hash).toBe('#/summary'))
    expect(within(mainNav()).queryByRole('button', { name: 'チャット' })).not.toBeInTheDocument()
    expect(within(mainNav()).getByRole('button', { name: '概要' })).toHaveClass('active')
    fireEvent.click(within(mainNav()).getByRole('button', { name: 'タブを切り替え' }))
    const menu = within(mainNav()).getByRole('menu')
    expect(within(menu).queryByRole('menuitemradio', { name: 'チャット' })).not.toBeInTheDocument()
    expect(within(menu).getByRole('menuitemradio', { name: '概要' })).toHaveAttribute('aria-checked', 'true')
    // 保存した要約のまたぐ一覧は operator 以上の API なので、viewer では呼ばない（Issue #555 の PR G）。
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => String(url).includes('/api/incident-llm-texts'))).toEqual([])
  })

  it('operator にはチャットタブを出す', async () => {
    renderAs('operator')
    expect(await within(mainNav()).findByRole('button', { name: 'チャット' })).toBeInTheDocument()
    fireEvent.click(within(mainNav()).getByRole('button', { name: 'タブを切り替え' }))
    expect(within(mainNav()).getByRole('menuitemradio', { name: 'チャット' })).toBeInTheDocument()
  })

  it('viewer もタイムラインの調査資料を出力できる', async () => {
    window.history.replaceState(null, '', '/#/timeline')
    renderAs('viewer')
    await waitFor(
      () => {
        expect(screen.getByRole('button', { name: '調査資料を Markdown で出力' })).toBeEnabled()
        expect(screen.getByRole('button', { name: '調査資料を ZIP で出力' })).toBeEnabled()
      },
      { timeout: 10_000 },
    )
  })

  it('viewer にはサーバ保存の設定を閲覧専用で見せ、エクスポートも出さない', async () => {
    renderAs('viewer')
    await openSettings('スコアルール')
    expect(await screen.findByRole('note')).toHaveTextContent('閲覧のみです')
    expect(await screen.findByText('vim.event.VmPoweredOnEvent')).toBeInTheDocument()
    expect(screen.getByLabelText('vim.event.VmPoweredOnEvent の加算')).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'ファイルにエクスポート' })).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'エクスポート' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'ファイルからインポート' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '追加' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '削除' })).not.toBeInTheDocument()
  })

  it('アラートルールは viewer でも行を展開して詳細（再通知間隔）を確認できる', async () => {
    renderAs('viewer')
    await openSettings('アラート')
    fireEvent.click(await screen.findByLabelText(/^高スコアイベント、/))
    const cooldown = await screen.findByLabelText(/高スコアイベント の再通知間隔/)
    expect(cooldown).toHaveValue(45)
    expect(cooldown).toHaveAttribute('readonly')
    expect(screen.getByLabelText('高スコアイベント のアラートレベル')).toBeDisabled()
    expect(screen.queryByRole('button', { name: '保存' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '削除' })).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '追加' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '追加' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'ファイルにエクスポート' })).not.toBeInTheDocument()
  })

  it.each(['スコアルール', 'イベント種別ガイド', 'アラート'])(
    '%s のファイルへのエクスポートは operator 以上にだけ出す（インポートは admin だけ）',
    async (label) => {
      const { unmount } = renderAs('viewer')
      await openSettings(label)
      expect(await screen.findByRole('note')).toHaveTextContent('閲覧のみです')
      expect(screen.queryByRole('button', { name: 'ファイルにエクスポート' })).not.toBeInTheDocument()
      unmount()

      renderAs('operator')
      await openSettings(label)
      expect(await screen.findByRole('button', { name: 'ファイルにエクスポート' })).toBeEnabled()
      expect(screen.getByRole('heading', { name: 'エクスポート' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'ファイルからインポート' })).not.toBeInTheDocument()
    },
  )

  it('ブラウザに保存する設定（一般）は viewer でも編集できる', async () => {
    renderAs('viewer')
    await openSettings('一般')
    await screen.findByText((content, el) => el?.tagName === 'P' && content.includes('このブラウザで使用する基本設定'))
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
  })

  it('vCenter は viewer に操作ボタンを出さず、operator には接続テストだけ出す', async () => {
    const { unmount } = renderAs('viewer')
    await openSettings('vCenter')
    expect(await screen.findByText('vc-lab')).toBeInTheDocument()
    const relation = within(await screen.findByRole('group', { name: '関係の収集' }))
    expect(await relation.findByText('最後の成功 未収集')).toBeInTheDocument()
    const config = within(await screen.findByRole('group', { name: '構成の読み取り' }))
    expect(config.getByText('最後の成功 未収集')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '接続テスト' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '編集' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '追加' })).not.toBeInTheDocument()
    unmount()

    renderAs('operator')
    await openSettings('vCenter')
    expect(await screen.findByRole('button', { name: '接続テスト' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '編集' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '削除' })).not.toBeInTheDocument()
  })

  it('ユーザー管理は admin にだけ出し、ほかのロールが URL で開いても一般に戻す', async () => {
    window.history.replaceState(null, '', '/#/settings/users')
    const { unmount } = renderAs('operator')
    await waitFor(() => expect(window.location.hash).toBe('#/settings/general'))
    const subNav = await screen.findByRole('navigation', { name: '設定' })
    expect(within(subNav).queryByRole('button', { name: 'ユーザー' })).not.toBeInTheDocument()
    unmount()

    window.history.replaceState(null, '', '/#/settings/users')
    renderAs('admin')
    expect(await screen.findByRole('heading', { name: 'ローカルユーザーの作成' })).toBeInTheDocument()
    expect(window.location.hash).toBe('#/settings/users')
  })

  it('認証ディレクトリは admin にだけ出し、ほかのロールが URL で開いても一般に戻す', async () => {
    window.history.replaceState(null, '', '/#/settings/directories')
    const { unmount } = renderAs('operator')
    await waitFor(() => expect(window.location.hash).toBe('#/settings/general'))
    const subNav = await screen.findByRole('navigation', { name: '設定' })
    expect(within(subNav).queryByRole('button', { name: '認証ディレクトリ' })).not.toBeInTheDocument()
    unmount()

    window.history.replaceState(null, '', '/#/settings/directories')
    renderAs('admin')
    expect(await screen.findByRole('button', { name: 'ディレクトリを追加' })).toBeInTheDocument()
    expect(window.location.hash).toBe('#/settings/directories')
  })

  it.each([
    ['viewer', true],
    ['operator', true],
    ['admin', false],
    ['admin', undefined],
  ] as const)('診断の設定を出さない（%s、機能フラグ %s）', async (role, enabled) => {
    window.history.replaceState(null, '', '/#/settings/diagnostics')
    const fetchMock = mockDiagnosticsConfig(enabled)
    renderAs(role)

    await waitFor(() => expect(window.location.hash).toBe('#/settings/general'))
    // 設定の取得・反映が終わってから、ナビゲーションと API 呼び出しを確認する。
    await act(async () => {})
    const subNav = await screen.findByRole('navigation', { name: '設定' })
    expect(within(subNav).queryByRole('button', { name: '診断' })).not.toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith('/api/diagnostics/'))).toBe(false)
  })

  it('admin 以外が診断の URL を開くと設定の取得を待たずに一般に戻る', async () => {
    window.history.replaceState(null, '', '/#/settings/diagnostics')
    const fetchMock = vi.fn((input: RequestInfo | URL) => String(input) === '/api/config'
      ? new Promise<Response>(() => {})
      : Promise.resolve(jsonResponse([])))
    vi.stubGlobal('fetch', fetchMock)
    renderAs('operator')

    await waitFor(() => expect(window.location.hash).toBe('#/settings/general'))
    expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith('/api/diagnostics/'))).toBe(false)
  })

  it('機能が有効なら admin は診断の設定を URL で直接開ける', async () => {
    window.history.replaceState(null, '', '/#/settings/diagnostics')
    mockDiagnosticsConfig(true)
    renderAs('admin')

    expect(await screen.findByRole('heading', { name: '実行の対象' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '診断' })).toHaveAttribute('aria-current', 'page')
    expect(window.location.hash).toBe('#/settings/diagnostics')
  })

  it('認証が無効なサーバではユーザー管理と認証ディレクトリを出さない', async () => {
    renderAs('admin', { auth_enabled: false })
    fireEvent.click(within(mainNav()).getByRole('button', { name: '設定' }))
    const subNav = await screen.findByRole('navigation', { name: '設定' })
    expect(within(subNav).queryByRole('button', { name: 'ユーザー' })).not.toBeInTheDocument()
    expect(within(subNav).queryByRole('button', { name: '認証ディレクトリ' })).not.toBeInTheDocument()
  })

  it('admin には閲覧専用の表示を出さない', async () => {
    renderAs('admin')
    await openSettings('vCenter')
    expect(await screen.findByRole('button', { name: '編集' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '追加' })).toBeInTheDocument()
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
  })

  it('ヘッダーのアバターから利用者名とロールを出す（ディレクトリの利用者にはパスワード変更を出さない）', async () => {
    renderAs('operator', { display_name: 'Olivia', can_change_password: false })
    const avatar = await screen.findByRole('button', { name: 'アカウントメニュー（Olivia・オペレーター）' })
    fireEvent.click(avatar)
    const menu = screen.getByRole('menu', { name: 'アカウント' })
    expect(within(menu).getByText('Olivia')).toBeInTheDocument()
    expect(within(menu).getByText('オペレーター')).toBeInTheDocument()
    expect(within(menu).getByRole('menuitem', { name: 'ログアウト' })).toBeInTheDocument()
    expect(within(menu).queryByRole('menuitem', { name: 'パスワード変更' })).not.toBeInTheDocument()
  })

  it('認証が無効なサーバではユーザーメニューを出さない', async () => {
    renderAs('admin', { auth_enabled: false })
    await screen.findByRole('heading', { name: 'vCenter Event Assistant' })
    expect(screen.queryByRole('button', { name: /アカウントメニュー/ })).not.toBeInTheDocument()
  })
})
