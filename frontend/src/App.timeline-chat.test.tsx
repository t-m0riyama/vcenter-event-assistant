/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Me, Role } from './api/schemas'
import { AuthContext } from './auth/authContext'
import { roleAtLeast } from './auth/roles'

vi.mock('./panels/metrics/MetricsPanel', () => ({ MetricsPanel: () => <div /> }))
// チャットのタブへ渡された条件をそのまま表示するスタブ
const received = vi.hoisted(() => [] as { focus: Record<string, unknown>; nonce: number }[])
vi.mock('./panels/chat/ChatPanel', async () => {
  const React = await import('react')
  return {
    ChatPanel: ({ handoff, onHandoffApplied, active }: { handoff?: unknown; onHandoffApplied?: () => void; active?: boolean }) => {
      // 本物のチャットと同じく、引き継ぎを受けたら適用したことを知らせる
      React.useEffect(() => {
        if (!handoff) return
        received.push(handoff as (typeof received)[number])
        onHandoffApplied?.()
      }, [handoff, onHandoffApplied])
      return <pre data-testid="chat-handoff" data-active={String(active)}>{JSON.stringify(handoff ?? null)}</pre>
    },
  }
})

import App from './App'
import { emptyViewResponse, jsonResponse } from './test/timelineViewFixtures'

function tabNav(): HTMLElement {
  return document.querySelector('nav.tabs') as HTMLElement
}

function findEnabledHandoff() {
  return waitFor(() => {
    const button = screen.getByRole('button', { name: 'この範囲をチャットで分析' })
    expect(button).toBeEnabled()
    return button
  }, { timeout: 10_000 })
}

function renderAs(role: Role) {
  const me: Me = {
    auth_enabled: true,
    username: `${role}-user`,
    display_name: null,
    role,
    realm: 'local',
    can_change_password: true,
  }
  return render(
    <AuthContext.Provider
      value={{ me, hasRole: (r) => roleAtLeast(me.role, r), logout: async () => {}, refresh: async () => {} }}
    >
      <App />
    </AuthContext.Provider>,
  )
}

describe('App: タイムラインからチャットへ', () => {
  beforeEach(() => {
    localStorage.clear()
    received.length = 0
    window.history.replaceState(null, '', '/#/timeline')
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        if (url.includes('/api/config')) {
          return Promise.resolve(
            jsonResponse({ event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300 }),
          )
        }
        if (url.endsWith('/api/incident-timeline/view') && init?.method === 'POST') {
          return Promise.resolve(jsonResponse(emptyViewResponse()))
        }
        return Promise.resolve(jsonResponse([]))
      }),
    )
  })
  afterEach(() => vi.unstubAllGlobals())

  it('operator は「この範囲をチャットで分析」でチャットのタブに移り、期間と vCenter だけが渡る', async () => {
    renderAs('operator')
    fireEvent.click(await findEnabledHandoff())
    await waitFor(() => expect(window.location.hash).toBe('#/chat'))
    expect(tabNav().querySelector('button.active')).toHaveTextContent('チャット')
    // 適用したら App が引き継ぎを消す（作り直されても当て直さない）
    await waitFor(() => expect(screen.getByTestId('chat-handoff').textContent).toBe('null'))
  })

  it('渡す条件は期間と vCenter と、絞り込みを引き継がないことの印だけ。2 回続けて押すと、独立した連番で 2 回渡る', async () => {
    renderAs('operator')
    const press = async () => {
      fireEvent.click(await findEnabledHandoff())
      await waitFor(() => expect(window.location.hash).toBe('#/chat'))
      fireEvent.click(within(tabNav()).getByRole('button', { name: 'タイムライン' }))
      await waitFor(() => expect(window.location.hash).toContain('#/timeline'))
    }
    await press()
    await press()
    expect(received.map((r) => r.nonce)).toEqual([1, 2])
    expect(Object.keys(received[0].focus).sort()).toEqual(['from', 'fromSavedSnapshot', 'narrowedBy', 'to', 'vcenterId'])
    expect(received[0].focus.vcenterId).toBeNull()
    expect(received[0].focus.narrowedBy).toEqual([])
    expect(received[0].focus.fromSavedSnapshot).toBe(false)
  })

  it('チャットのタブには表示中かどうかを渡し、隠れたら確認を取りやめにできるようにする（Issue #528）', async () => {
    renderAs('operator')
    fireEvent.click(await findEnabledHandoff())
    await waitFor(() => expect(screen.getByTestId('chat-handoff')).toHaveAttribute('data-active', 'true'))
    fireEvent.click(within(tabNav()).getByRole('button', { name: 'タイムライン' }))
    await waitFor(() => expect(screen.getByTestId('chat-handoff')).toHaveAttribute('data-active', 'false'))
  })

  it('viewer にはタイムラインのチャット引き継ぎを権限の理由付きで表示し、押せない', async () => {
    renderAs('viewer')
    await screen.findByText(/読み込んだ期間/, {}, { timeout: 10_000 })
    expect(within(tabNav()).queryByRole('button', { name: 'チャット' })).not.toBeInTheDocument()
    const button = screen.getByRole('button', { name: 'この範囲をチャットで分析' })
    expect(button).toBeVisible()
    expect(button).toBeDisabled()
    expect(button).toHaveAccessibleDescription('viewer の権限では使えません（operator 以上）')
    fireEvent.click(button)
    expect(window.location.hash).toContain('#/timeline')
    expect(received).toEqual([])
  })
})

describe('App: イベントの行から「この出来事を説明させる」（Issue #557）', () => {
  const EVENT = {
    id: 7, vcenter_id: 'vc-1', occurred_at: '2026-10-03T01:00:00Z', event_type: 'HostConnectionLostEvent',
    message: 'm', severity: 'warning', notable_score: 50, entity_name: 'esx01', entity_moid: 'host-10',
  }
  beforeEach(() => {
    localStorage.clear()
    received.length = 0
    window.history.replaceState(null, '', '/#/events')
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/api/config')) {
          return Promise.resolve(jsonResponse({ event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300 }))
        }
        if (url.includes('/api/events?')) return Promise.resolve(jsonResponse({ items: [EVENT], total: 1 }))
        return Promise.resolve(jsonResponse([]))
      }),
    )
  })
  afterEach(() => vi.unstubAllGlobals())

  it('operator は 1 回押すとチャットのタブに移り、期間・vCenter・下書きが渡る', async () => {
    renderAs('operator')
    const button = await screen.findByRole('button', { name: /HostConnectionLostEvent・esx01（.+）をチャットで説明させる/ }, { timeout: 10_000 })
    fireEvent.click(button)
    await waitFor(() => expect(window.location.hash).toBe('#/chat'))
    expect(received).toHaveLength(1)
    expect(received[0].focus).toMatchObject({
      from: '2026-10-03T00:30:00.000Z', to: '2026-10-03T01:30:00.000Z', vcenterId: 'vc-1', origin: 'explain',
    })
    expect(received[0].focus.draft).toEqual(expect.stringContaining('HostConnectionLostEvent'))
  })

  it('viewer（チャットのタブが無い）には出さない', async () => {
    renderAs('viewer')
    await screen.findByRole('link', { name: /esx01（.+）をタイムラインで見る/ }, { timeout: 10_000 })
    expect(within(tabNav()).queryByRole('button', { name: 'チャット' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /チャットで説明させる/ })).not.toBeInTheDocument()
  })
})
