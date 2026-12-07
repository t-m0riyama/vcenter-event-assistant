/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import App from './App'

// 強制的な localStorage モック
const storage: Record<string, string> = {}
const localStorageMock = {
  getItem: vi.fn((key: string) => storage[key] || null),
  setItem: vi.fn((key: string, value: string) => { storage[key] = value }),
  clear: vi.fn(() => { for (const key in storage) delete storage[key] }),
  removeItem: vi.fn((key: string) => { delete storage[key] }),
  length: 0,
  key: vi.fn((index: number) => Object.keys(storage)[index] || null),
}

const emptyConfig = {
  event_retention_days: 7,
  metric_retention_days: 7,
  perf_sample_interval_seconds: 300,
}

function jsonResponse(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

/** 設定パネル内のサブタブ（TDD 受け入れ条件） */
const SETTINGS_SUBTAB_LABELS = [
  '一般',
  'vCenter',
  'スコアルール',
  'イベント種別ガイド',
  'アラート',
  'プラグイン',
  'チャット',
] as const

const SETTINGS_SUBTAB_INTRO_MARKERS: Record<(typeof SETTINGS_SUBTAB_LABELS)[number], string> = {
  一般: 'このブラウザで使用する基本設定',
  vCenter: 'パスワードは暗号化',
  スコアルール: '取り込み済みのイベントのスコアの再計算にも反映されます',
  イベント種別ガイド: '「対処が必要」をオンにすると',
  アラート: '判定の対象となるのは、有効にしたルールのみです',
  プラグイン: '設定は TOML ファイルまたは環境変数で変更し',
  チャット: '既定の行も、ここから編集・削除できます',
}

async function openSettingsSubtab(label: (typeof SETTINGS_SUBTAB_LABELS)[number]) {
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: '設定' }))
  const subNav = await screen.findByRole('navigation', { name: '設定' })
  fireEvent.click(within(subNav).getByRole('button', { name: label }))

  return await waitFor(() => {
    const intro = screen.getByText((content, element) => {
      return element?.tagName === 'P' && content.includes(SETTINGS_SUBTAB_INTRO_MARKERS[label])
    })
    const panel = intro.closest('.panel')
    expect(panel).toBeInTheDocument()
    return panel as HTMLElement
  })
}

describe('App 設定サブタブ', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  beforeEach(() => {
    window.history.replaceState(null, '', '/')
    vi.stubGlobal('localStorage', localStorageMock)
    localStorage.clear()
    vi.clearAllMocks()
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/api/config')) {
          return Promise.resolve(jsonResponse(emptyConfig))
        }
        if (
          url.includes('/api/vcenters') ||
          url.includes('/api/event-score-rules') ||
          url.includes('/api/event-type-guides') ||
          url.includes('/api/alerts/rules')
        ) {
          return Promise.resolve(jsonResponse([]))
        }
        if (url.includes('/api/plugins/collectors')) {
          return Promise.resolve(jsonResponse({ generation: 1, collectors: [] }))
        }
        return Promise.resolve(new Response('not found', { status: 404 }))
      }),
    )
  })

  it.each(SETTINGS_SUBTAB_LABELS)(
    '設定表示後「%s」ボタンに accessible name と装飾用 svg 1つがある',
    async (label) => {
      render(<App />)
      fireEvent.click(await screen.findByRole('button', { name: '設定' }))
      const subNav = await screen.findByRole('navigation', { name: '設定' })
      const btn = within(subNav).getByRole('button', { name: label })
      const svgs = btn.querySelectorAll('svg')
      expect(svgs.length).toBe(1)
      expect(svgs[0]).toHaveAttribute('aria-hidden', 'true')
      expect(svgs[0]).toHaveAttribute('focusable', 'false')
    },
  )

  const deleteCases = [
    {
      label: 'スコアルール',
      url: '/api/event-score-rules',
      rows: [{ id: 3, event_type: 'vim.event.VmPoweredOffEvent', score_delta: 20 }],
      title: 'スコアルールの削除',
      openRow: async (panel: HTMLElement) => (await within(panel).findByDisplayValue('20')).closest('tr')!,
    },
    {
      label: 'イベント種別ガイド',
      url: '/api/event-type-guides',
      rows: [{ id: 5, event_type: 'vim.event.HostConnectionLostEvent', action_required: false }],
      title: 'イベント種別ガイドの削除',
      openRow: async (panel: HTMLElement) => {
        const summary = await within(panel).findByLabelText(/^vim\.event\.HostConnectionLostEvent/, { selector: 'summary' })
        fireEvent.click(summary)
        return summary.closest('details')!
      },
    },
    {
      label: 'アラート',
      url: '/api/alerts/rules',
      rows: [{
        id: 7, name: 'High score', rule_type: 'event_score', is_enabled: true, alert_level: 'critical',
        config: { threshold: 80, cooldown_minutes: 30 }, created_at: '2026-10-01T00:00:00Z',
        revision: '11111111-1111-4111-8111-111111111111',
      }],
      title: 'アラートルールの削除',
      openRow: async (panel: HTMLElement) => {
        const summary = await within(panel).findByLabelText(/^High score、/, { selector: 'summary' })
        fireEvent.click(summary)
        return summary.closest('details')!
      },
    },
  ] as const

  it.each(deleteCases)('$label の削除の確認を開いたまま別のサブタブへ移ると、確認を取りやめにして削除しない（Issue #528）', async (c) => {
    const methods: string[] = []
    const base = globalThis.fetch as (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      methods.push(init?.method ?? 'GET')
      if (String(input).split('?')[0] === c.url) return Promise.resolve(jsonResponse(c.rows))
      return base(input, init)
    }))
    const panel = await openSettingsSubtab(c.label)
    const row = await c.openRow(panel)
    fireEvent.click(within(row).getByRole('button', { name: '削除' }))
    await screen.findByRole('alertdialog', { name: c.title })

    const subNav = screen.getByRole('navigation', { name: '設定' })
    fireEvent.click(within(subNav).getByRole('button', { name: c.label === 'スコアルール' ? 'vCenter' : 'スコアルール' }))
    // パネルは隠すだけで残るので、隠れた中に開いたままになっていないことも確かめる
    await waitFor(() => expect(screen.queryByRole('alertdialog', { hidden: true })).not.toBeInTheDocument())
    fireEvent.click(within(subNav).getByRole('button', { name: c.label }))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(methods).not.toContain('DELETE')
  })

  it('チャットの「既定に戻す」の確認を開いたまま別のサブタブへ移ると、確認を取りやめにする（Issue #528）', async () => {
    await openSettingsSubtab('チャット')
    fireEvent.click(screen.getByRole('button', { name: '既定に戻す' }))
    await screen.findByRole('alertdialog', { name: '既定のサンプルに戻す' })

    const subNav = screen.getByRole('navigation', { name: '設定' })
    fireEvent.click(within(subNav).getByRole('button', { name: 'スコアルール' }))
    // パネルは隠すだけで残るので、隠れた中に開いたままになっていないことも確かめる
    await waitFor(() => expect(screen.queryByRole('alertdialog', { hidden: true })).not.toBeInTheDocument())
    fireEvent.click(within(subNav).getByRole('button', { name: 'チャット' }))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('プラグインのアンインストールの確認を開いたまま別のサブタブへ移ると、確認を取りやめにする（Issue #528）', async () => {
    const deletes: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'DELETE') {
        deletes.push(url)
        return new Response(null, { status: 204 })
      }
      if (url.includes('/api/config')) return jsonResponse(emptyConfig)
      if (url.includes('/api/plugins/collectors')) {
        return jsonResponse({ generation: 1, collectors: [], management_enabled: true, reload_required: false })
      }
      if (url.includes('/api/plugins/installed')) {
        return jsonResponse({
          management_enabled: true,
          index_install_enabled: false,
          plugins: [{
            distribution: 'example-collector', version: '0.1.0', source: 'upload',
            origin: 'example_collector-0.1.0-py3-none-any.whl', status: 'installed', error: null,
            installed_at: '2026-09-12T01:00:00Z',
          }],
        })
      }
      if (url.includes('/api/')) return jsonResponse([])
      return new Response('not found', { status: 404 })
    }))
    window.history.replaceState(null, '', '/#/settings/plugins')
    render(<App />)
    await screen.findByText('example-collector')
    fireEvent.click(screen.getByRole('button', { name: '削除' }))
    await screen.findByRole('alertdialog', { name: 'プラグインのアンインストール' })

    const subNav = screen.getByRole('navigation', { name: '設定' })
    fireEvent.click(within(subNav).getByRole('button', { name: 'スコアルール' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog', { hidden: true })).not.toBeInTheDocument())
    fireEvent.click(within(subNav).getByRole('button', { name: 'プラグイン' }))
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(deletes).toEqual([])
  })

  it('プラグイン設定の URL を直接開ける', async () => {
    window.history.replaceState(null, '', '/#/settings/plugins')
    render(<App />)

    const subNav = await screen.findByRole('navigation', { name: '設定' })
    expect(within(subNav).getByRole('button', { name: 'プラグイン' }))
      .toHaveAttribute('aria-current', 'page')
    // 選択中だけに aria-current を付け、role の無い button に aria-selected を使わない（Issue #506）
    const buttons = within(subNav).getAllByRole('button')
    expect(buttons.filter((b) => b.hasAttribute('aria-current'))).toHaveLength(1)
    expect(buttons.filter((b) => b.hasAttribute('aria-selected'))).toHaveLength(0)
    expect(await screen.findByText((content, element) => {
      return element?.tagName === 'P' && content.includes('設定は TOML ファイルまたは環境変数で変更し')
    })).toBeInTheDocument()
  })

  it.each(SETTINGS_SUBTAB_LABELS)(
    '設定サブタブ「%s」は panel 直下の先頭に概要ヒントを表示する',
    async (label) => {
      const panel = await openSettingsSubtab(label)

      expect(panel.firstElementChild).toHaveClass('hint')
      expect(panel.firstElementChild?.tagName).toBe('P')
    },
  )

  it('アラート設定サブタブはスコアルールと同じく「追加」の見出しの下に追加フォームを出す', async () => {
    const panel = await openSettingsSubtab('アラート')

    expect(within(panel).getByRole('heading', { level: 2, name: '追加' })).toBeInTheDocument()
    expect(within(panel).getByLabelText('ルール名')).toBeInTheDocument()
    expect(within(panel).getByRole('button', { name: '追加' })).toBeInTheDocument()
    expect(within(panel).getByRole('heading', { level: 2, name: '一覧' })).toBeInTheDocument()
    expect(within(panel).queryByRole('button', { name: '新規ルール追加' })).not.toBeInTheDocument()
  })

  it('チャット設定サブタブは旧見出し「プロンプトスニペット」を表示しない', async () => {
    const panel = await openSettingsSubtab('チャット')

    expect(within(panel).queryByRole('heading', { level: 2, name: 'プロンプトスニペット' }))
      .not.toBeInTheDocument()
  })

  it('アラート設定サブタブは旧見出し「アラートルール設定」を表示しない', async () => {
    const panel = await openSettingsSubtab('アラート')

    expect(within(panel).queryByRole('heading', { level: 2, name: 'アラートルール設定' }))
      .not.toBeInTheDocument()
  })
})
