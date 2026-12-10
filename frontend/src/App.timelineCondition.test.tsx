/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import App from './App'
import { buildTimelineHash, DEFAULT_TIMELINE_CONDITIONS } from './routing/timelineHash'
import { emptyViewResponse, jsonResponse } from './test/timelineViewFixtures'

const VC = '11111111-1111-4111-8111-111111111111'
const FROM = '2026-12-08T01:00:00.000Z'
const TO = '2026-12-08T03:00:00.000Z'
/** タイムラインは終わりを含まない。イベント・ログの API は含むので、1ms 前を送る */
const TO_INCLUSIVE = '2026-12-08T02:59:59.999Z'
const LABEL = 'タイムラインの条件を使う'
const VM_METRIC = 'vm.cpu.ready_pct'

const urls: string[] = []
const requests = (path: string) => urls.filter((u) => u.includes(`${path}?`)).map((u) => new URL(u, 'http://x').searchParams)
const eventRequests = () => requests('/api/events')
const tabNav = () => document.querySelector('nav.tabs') as HTMLElement
const openTab = (name: string) => fireEvent.click(within(tabNav()).getByRole('button', { name }))
/** 表示中のタブのボタン（隠れたタブのボタンは役割で引けない）が押せるようになるまで待つ。 */
const enabledButton = () => waitFor(() => {
  const el = screen.getByRole('button', { name: LABEL })
  expect(el).toBeEnabled()
  return el
}, { timeout: 10_000 })
const visibleNotice = (button: HTMLElement) => button.closest('.use-timeline-condition')!.querySelector('[aria-live="polite"]')

async function loadTimeline() {
  render(<App />)
  await waitFor(() => expect(urls.some((u) => u.endsWith('/api/incident-timeline/view'))).toBe(true), { timeout: 10_000 })
}

function navigate(url: string) {
  act(() => {
    const oldURL = window.location.href
    window.history.replaceState(null, '', url)
    window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL, newURL: window.location.href }))
  })
}

describe('App: タイムラインの条件を使う（Issue #549）', () => {
  beforeEach(() => {
    localStorage.clear()
    urls.length = 0
    window.history.replaceState(null, '', `/${buildTimelineHash({
      ...DEFAULT_TIMELINE_CONDITIONS,
      range: { mode: 'fixed', from: FROM, to: TO },
      vcenterId: VC,
      entity: 'web-01',
      entityMoid: 'vm-42',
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
      if (url.includes('/api/logs?')) return Promise.resolve(jsonResponse({ items: [], total: 0 }))
      if (url.includes('/api/plugins/collectors')) return Promise.resolve(jsonResponse({ generation: 1, collectors: [] }))
      if (url.includes('/api/metrics/keys')) return Promise.resolve(jsonResponse({ metric_keys: ['host.cpu.usage_pct', VM_METRIC] }))
      if (url.includes('/api/metrics?')) return Promise.resolve(jsonResponse({ items: [], total: 0 }))
      if (url.includes('/api/events/event-types')) return Promise.resolve(jsonResponse({ event_types: [] }))
      return Promise.resolve(new Response('not found', { status: 404 }))
    }))
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    window.history.replaceState(null, '', '/')
  })

  it('イベント: 同じ期間（moid で写すので終わりはそのまま）・vCenter・対象の moid で 1 回だけ読み込み、URL も合わせる', async () => {
    await loadTimeline()
    openTab('イベント')
    const button = await enabledButton()
    await waitFor(() => expect(eventRequests().length).toBeGreaterThan(0))
    const before = eventRequests().length
    expect(eventRequests().at(-1)?.get('vcenter_id')).toBeNull()
    fireEvent.click(button)
    await waitFor(() => expect(eventRequests().length).toBe(before + 1))
    const query = eventRequests().at(-1)!
    expect(query.get('vcenter_id')).toBe(VC)
    expect(query.get('from')).toBe(FROM)
    expect(query.get('to')).toBe(TO)
    expect(query.get('entity_moid')).toBe('vm-42')
    expect(query.get('entity_contains')).toBeNull()
    // moid の無い古いイベントは、タイムラインと同じく名前で拾う
    expect(query.get('entity')).toBe('web-01')
    await new Promise((r) => setTimeout(r, 50))
    expect(eventRequests().length).toBe(before + 1)
    expect(window.location.hash).toMatch(/^#\/events\?/)
    const hash = new URLSearchParams(window.location.hash.split('?')[1])
    expect(hash.get('vcenter_id')).toBe(VC)
    expect(hash.get('from')).toBe(FROM)
    expect(hash.get('to')).toBe(TO)
    expect(hash.get('entity_moid')).toBe('vm-42')
    expect(hash.get('entity')).toBe('web-01')
    expect(visibleNotice(button)).toHaveTextContent('写した: 期間・vCenter・対象。対象は moid（vm-42）で一致するものと、moid の無い古いイベントのうち対象名が「web-01」のもの（関連する対象を含む。タイムラインと同じ）。')
  })

  it('イベント: 写したあとログのタブへ移り、写した URL に戻っても、写したあとに入れた絞り込みを消さない', async () => {
    await loadTimeline()
    openTab('イベント')
    fireEvent.click(await enabledButton())
    await waitFor(() => expect(eventRequests().at(-1)?.get('vcenter_id')).toBe(VC))
    fireEvent.change(screen.getByLabelText('種別（含む）'), { target: { value: 'Host' } })
    await waitFor(() => expect(eventRequests().at(-1)?.get('event_type_contains')).toBe('Host'))
    const copied = window.location.href
    openTab('ログ')
    await waitFor(() => expect(window.location.hash).toMatch(/^#\/logs/))
    navigate(copied)
    await new Promise((r) => setTimeout(r, 50))
    expect(screen.getByLabelText('種別（含む）')).toHaveValue('Host')
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('')
    expect(screen.getByText(/対象を moid/)).toHaveTextContent('vm-42')
    expect(eventRequests().at(-1)?.get('event_type_contains')).toBe('Host')
    expect(eventRequests().at(-1)?.get('entity_moid')).toBe('vm-42')
  })

  it('ログ: 同じ期間（終わりは 1ms 前）・vCenter で 1 回だけ読み込み、対象は写していないと言う', async () => {
    await loadTimeline()
    openTab('ログ')
    const button = await enabledButton()
    await waitFor(() => expect(requests('/api/logs').length).toBeGreaterThan(0))
    const before = requests('/api/logs').length
    fireEvent.click(button)
    await waitFor(() => expect(requests('/api/logs').length).toBe(before + 1))
    const query = requests('/api/logs').at(-1)!
    expect(query.get('vcenter_id')).toBe(VC)
    expect(query.get('from')).toBe(FROM)
    expect(query.get('to')).toBe(TO_INCLUSIVE)
    expect(visibleNotice(button)).toHaveTextContent('写した: 期間・vCenter ／ 写していない: 対象。')
    await new Promise((r) => setTimeout(r, 50))
    expect(requests('/api/logs').length).toBe(before + 1)
  })

  it('グラフ: VM の指標なら VM の対象も写し、期間は分の端（終わりは 1ms 前の分の 59 秒）で読み込む', async () => {
    await loadTimeline()
    openTab('グラフ')
    const button = await enabledButton()
    await waitFor(() => expect(requests('/api/metrics').length).toBeGreaterThan(0))
    fireEvent.change(screen.getByRole('combobox', { name: 'メトリクスキー' }), { target: { value: VM_METRIC } })
    await waitFor(() => expect(requests('/api/metrics').at(-1)?.get('metric_key')).toBe(VM_METRIC))
    fireEvent.click(button)
    await waitFor(() => expect(requests('/api/metrics').at(-1)?.get('entity_moid')).toBe('vm-42'))
    const query = requests('/api/metrics').at(-1)!
    expect(query.get('vcenter_id')).toBe(VC)
    expect(query.get('metric_key')).toBe(VM_METRIC)
    expect(query.get('from')).toBe(FROM)
    expect(query.get('to')).toBe('2026-12-08T02:59:59.000Z')
    expect(visibleNotice(button)).toHaveTextContent('写した: 期間・vCenter・対象。期間を固定し、直近の自動の追従を止めました。')
  })

  it('チャット: 期間・vCenter を写し、送らない。対象は写していないと言う', async () => {
    await loadTimeline()
    openTab('チャット')
    const button = await enabledButton()
    fireEvent.click(button)
    expect(visibleNotice(button)).toHaveTextContent('写した: 期間・vCenter ／ 写していない: 対象。')
    await new Promise((r) => setTimeout(r, 50))
    expect(urls.some((u) => /\/api\/chat(\/preview)?$/.test(u))).toBe(false)
  })
})
