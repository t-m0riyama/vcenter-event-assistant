/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('./panels/metrics/MetricsPanel', () => ({ MetricsPanel: () => <div /> }))
vi.mock('./panels/chat/ChatPanel', () => ({ ChatPanel: () => <div /> }))

import App from './App'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS } from './routing/timelineHash'
import { emptyViewResponse, jsonResponse } from './test/timelineViewFixtures'

const VC = '11111111-1111-4111-8111-111111111111'
const FROM = '2026-12-08T01:00:00.000Z'
const TO = '2026-12-08T03:00:00.000Z'
const LABEL = 'タイムラインの条件を使う'

const urls: string[] = []
const eventRequests = () => urls.filter((u) => u.includes('/api/events?')).map((u) => new URL(u, 'http://x').searchParams)
const tabNav = () => document.querySelector('nav.tabs') as HTMLElement

describe('App: タイムラインの条件を使う（Issue #549）', () => {
  beforeEach(() => {
    localStorage.clear()
    urls.length = 0
    window.history.replaceState(null, '', `/${buildTimelineHash({
      ...DEFAULT_TIMELINE_CONDITIONS,
      range: { mode: 'fixed', from: FROM, to: TO },
      vcenterId: VC,
    })}`)
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      urls.push(url)
      if (url.includes('/api/config')) {
        return Promise.resolve(jsonResponse({ event_retention_days: 7, metric_retention_days: 7, perf_sample_interval_seconds: 300 }))
      }
      if (url.endsWith('/api/vcenters')) return Promise.resolve(jsonResponse([{ id: VC, name: 'vc-main' }]))
      if (url.endsWith('/api/incident-timeline/view') && init?.method === 'POST') {
        return Promise.resolve(jsonResponse(emptyViewResponse({ from_utc: FROM, to_utc: TO })))
      }
      if (url.includes('/api/events?')) return Promise.resolve(jsonResponse({ items: [], total: 0 }))
      return Promise.resolve(new Response('not found', { status: 404 }))
    }))
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    window.history.replaceState(null, '', '/')
  })

  it('タイムラインを読み込んだ後にイベントのタブで押すと、同じ期間・vCenter で 1 回だけ読み込み、URL も合わせる', async () => {
    render(<App />)
    await waitFor(() => expect(urls.some((u) => u.endsWith('/api/incident-timeline/view'))).toBe(true), { timeout: 10_000 })
    fireEvent.click(within(tabNav()).getByRole('button', { name: 'イベント' }))
    const button = await waitFor(() => {
      const el = screen.getByRole('button', { name: LABEL })
      expect(el).toBeEnabled()
      return el
    }, { timeout: 10_000 })
    await waitFor(() => expect(eventRequests().length).toBeGreaterThan(0))
    const before = eventRequests().length
    expect(eventRequests().at(-1)?.get('vcenter_id')).toBeNull()
    fireEvent.click(button)
    await waitFor(() => expect(eventRequests().length).toBe(before + 1))
    const query = eventRequests().at(-1)!
    expect(query.get('vcenter_id')).toBe(VC)
    expect(query.get('from')).toBe(FROM)
    expect(query.get('to')).toBe(TO)
    await new Promise((r) => setTimeout(r, 50))
    expect(eventRequests().length).toBe(before + 1)
    expect(window.location.hash).toMatch(/^#\/events\?/)
    const hash = new URLSearchParams(window.location.hash.split('?')[1])
    expect(hash.get('vcenter_id')).toBe(VC)
    expect(hash.get('from')).toBe(FROM)
    expect(hash.get('to')).toBe(TO)
  })
})
