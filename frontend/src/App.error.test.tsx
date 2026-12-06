import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import App from './App'

const emptySummary = {
  vcenter_count: 0,
  events_last_24h: 0,
  notable_events_last_24h: 0,
  top_notable_events: [] as unknown[],
  high_cpu_hosts: [] as unknown[],
  high_mem_hosts: [] as unknown[],
  top_event_types_24h: [] as unknown[],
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

function tabNav(): HTMLElement {
  const el = document.querySelector('nav.tabs')
  if (!el) throw new Error('nav.tabs not found')
  return el as HTMLElement
}

function mainRegion(): HTMLElement {
  const el = document.querySelector('main.main')
  if (!el) throw new Error('main.main not found')
  return el as HTMLElement
}

describe('App error display', () => {
  beforeEach(() => {
    localStorage.clear()
    window.history.replaceState(null, '', '/')
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('shows app-level alert when config fetch fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/api/config')) {
          return Promise.resolve(new Response('config fail', { status: 503 }))
        }
        if (url.includes('/api/dashboard/summary')) {
          return Promise.resolve(jsonResponse(emptySummary))
        }
        return Promise.resolve(new Response('n', { status: 404 }))
      }),
    )
    render(<App />)
    await waitFor(() => {
      const alert = screen.getByRole('alert')
      expect(alert).toHaveTextContent(
        'リクエストに失敗しました。時間をおいて再度お試しください。',
      )
      expect(alert.textContent).not.toContain('config fail')
    })
    expect(document.querySelector('.app-error-banner')).toBeInTheDocument()
  })

  it('shows panel alert when dashboard summary fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/api/config')) {
          return Promise.resolve(jsonResponse(emptyConfig))
        }
        return Promise.resolve(new Response('bad', { status: 500 }))
      }),
    )
    render(<App />)
    await waitFor(() => {
      const alert = within(mainRegion()).getByRole('alert')
      expect(alert).toHaveTextContent(
        'リクエストに失敗しました。時間をおいて再度お試しください。',
      )
      expect(alert.textContent).not.toContain('bad')
    })
    expect(document.querySelector('.app-error-banner')).not.toBeInTheDocument()
  })

  it('イベント一覧の取得の失敗は一覧の位置に出し、上の帯には重ねない', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/api/config')) {
          return Promise.resolve(jsonResponse(emptyConfig))
        }
        if (url.includes('/api/dashboard/summary')) {
          return Promise.resolve(jsonResponse(emptySummary))
        }
        if (url.includes('/api/events')) {
          return Promise.resolve(new Response('no', { status: 502 }))
        }
        if (url.includes('/api/vcenters')) {
          return Promise.resolve(jsonResponse([]))
        }
        return Promise.resolve(new Response('n', { status: 404 }))
      }),
    )
    render(<App />)
    await waitFor(() => {
      expect(screen.getByText('高 CPU ホスト（直近24h サンプル上位）')).toBeInTheDocument()
    })
    fireEvent.click(within(tabNav()).getByRole('button', { name: 'イベント' }))
    await waitFor(() => {
      const alert = within(mainRegion()).getByRole('alert')
      expect(alert).toHaveTextContent(
        'リクエストに失敗しました。時間をおいて再度お試しください。',
      )
      expect(alert.textContent).not.toContain('no')
      expect(alert).toHaveClass('events-list__error')
      expect(document.querySelector('.panel-error-banner, .app-error-banner')).toBeNull()
    })
  })

  it('shows panel alert when vcenters list fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/api/config')) {
          return Promise.resolve(jsonResponse(emptyConfig))
        }
        if (url.includes('/api/dashboard/summary')) {
          return Promise.resolve(jsonResponse(emptySummary))
        }
        if (url.includes('/api/vcenters')) {
          return Promise.resolve(new Response('vc fail', { status: 503 }))
        }
        return Promise.resolve(new Response('n', { status: 404 }))
      }),
    )
    render(<App />)
    await waitFor(() => {
      expect(screen.getByText('高 CPU ホスト（直近24h サンプル上位）')).toBeInTheDocument()
    })
    fireEvent.click(within(tabNav()).getByRole('button', { name: '設定' }))
    fireEvent.click(
      within(document.querySelector('nav.settings-subtabs') as HTMLElement).getByRole(
        'button',
        { name: 'vCenter' },
      ),
    )
    await waitFor(() => {
      const alert = within(mainRegion()).getByRole('alert')
      expect(alert).toHaveTextContent(
        'リクエストに失敗しました。時間をおいて再度お試しください。',
      )
      expect(alert.textContent).not.toContain('vc fail')
    })
  })

  it(
    'shows panel alert when metrics series fails',
    async () => {
      vi.stubGlobal(
        'fetch',
        vi.fn((input: RequestInfo | URL) => {
          const url = String(input)
          if (url.includes('/api/config')) {
            return Promise.resolve(jsonResponse(emptyConfig))
          }
          if (url.includes('/api/dashboard/summary')) {
            return Promise.resolve(jsonResponse(emptySummary))
          }
          if (url.includes('/api/vcenters')) {
            return Promise.resolve(jsonResponse([]))
          }
          if (url.includes('/api/metrics?')) {
            return Promise.resolve(new Response('m err', { status: 500 }))
          }
          if (url.includes('/api/metrics/keys')) {
            return Promise.resolve(jsonResponse({ metric_keys: ['host.cpu.usage_pct'] }))
          }
          if (url.includes('/api/events/event-types')) {
            return Promise.resolve(jsonResponse({ event_types: [] }))
          }
          return Promise.resolve(new Response('n', { status: 404 }))
        }),
      )
      render(<App />)
      await waitFor(() => {
        expect(screen.getByText('高 CPU ホスト（直近24h サンプル上位）')).toBeInTheDocument()
      })
      await import('./panels/metrics/MetricsPanel')
      fireEvent.click(within(tabNav()).getByRole('button', { name: 'グラフ' }))
      await waitFor(
        () => {
          expect(screen.queryByText('グラフを読み込み中…')).not.toBeInTheDocument()
        },
        { timeout: 10_000 },
      )
      await waitFor(() => {
        const alert = within(mainRegion()).getByRole('alert')
        expect(alert).toHaveTextContent(
          'リクエストに失敗しました。時間をおいて再度お試しください。',
        )
        expect(alert.textContent).not.toContain('m err')
      })
    },
    20_000,
  )
})
