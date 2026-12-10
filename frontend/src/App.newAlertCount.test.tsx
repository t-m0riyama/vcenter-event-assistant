/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { NEW_ALERT_BASELINE_KEY, NEW_ALERT_SEEN_KEY, resetNewAlertCountForTests } from './alerts/newAlertCount'

const BASE_TITLE = 'vCenter Event Assistant'
const OWNER = 'auth-disabled'

const firedRow = {
  id: 6, rule_id: 1, rule_name: 'CPU 高負荷', rule_type: 'metric_threshold', alert_level: 'critical',
  context_key: 'ctx', occurred_at: '2026-12-10T01:00:00Z', vcenter_id: null, entity_moid: null,
  entity_name: 'esx-01', scope_name: null,
}
const alarmRow = {
  id: 'a1', vcenter_id: 'vc-1', alarm_name: 'Host connection lost', entity_name: 'esx-02',
  entity_moid: 'host-2', triggered_at: '2026-12-10T00:59:00Z', first_seen_at: '2026-12-10T01:00:00Z',
}

/** サーバーの状態。テストの途中で行を足す */
const server = { fired: [] as (typeof firedRow)[], alarms: [] as (typeof alarmRow)[] }
const attentionUrls: string[] = []

function json(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }))
}

function stubServer() {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname === '/api/dashboard/attention') {
      attentionUrls.push(url.search)
      const after = Number(url.searchParams.get('fired_after_id') ?? NaN)
      const alarmsAfter = url.searchParams.get('red_alarms_after')
      const fired = server.fired.filter((row) => row.id > after)
      const alarms = alarmsAfter === null ? [] : server.alarms.filter((row) => row.first_seen_at > alarmsAfter)
      return json({
        notable_events_last_24h: 0,
        firing_alerts: server.fired.length,
        latest_fired_history_id: Math.max(5, ...server.fired.map((row) => row.id)),
        latest_alarm_seen_at: server.alarms[0]?.first_seen_at ?? '2026-12-10T00:00:00Z',
        new_fired: Number.isFinite(after) ? { total: fired.length, items: fired } : null,
        new_red_alarms: alarmsAfter === null ? null : { total: alarms.length, items: alarms },
      })
    }
    if (url.pathname === '/api/alerts/history') return json({ items: [], total: 0 })
    if (url.pathname === '/api/dashboard/firing-alerts') return json({ total: 0, enabled_rule_count: 1, items: [] })
    if (url.pathname === '/api/alarms/active') return json({ vcenters: [], items: [], next_cursor: null })
    return Promise.resolve(new Response('{}', { status: 404 }))
  }))
}

/** 次の間隔を待たずに問い合わせる（オフラインから戻ったときの即時の問い合わせで起こす） */
async function pollNow() {
  const before = attentionUrls.length
  act(() => { window.dispatchEvent(new Event('online')) })
  await waitFor(() => expect(attentionUrls.length).toBeGreaterThan(before))
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  resetNewAlertCountForTests({ user: OWNER, session: OWNER })
  server.fired = []
  server.alarms = []
  attentionUrls.length = 0
  document.title = BASE_TITLE
  // 既に基準を取ったタブ（最初の問い合わせから基準を付ける）
  sessionStorage.setItem(NEW_ALERT_BASELINE_KEY, JSON.stringify({
    owner: OWNER, value: { historyId: 5, alarmsAt: '2026-12-10T00:00:00Z', alarms: [] },
  }))
  window.location.hash = '#/events'
  stubServer()
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  resetNewAlertCountForTests(null)
  window.location.hash = ''
})

describe('新しいアラートの件数（Issue #556）', () => {
  it('どのタブでも、新しく発火したアラートの件数をページのタイトルに出す', async () => {
    server.fired = [firedRow]
    render(<App />)
    await waitFor(() => expect(document.title).toBe(`(1) ${BASE_TITLE}`))
    expect(attentionUrls[0]).toContain('fired_after_id=5')
  })

  it('通知履歴に入ると、パネルが読み直し終えた時点で件数が消える。重大アラームの件数は残す', async () => {
    render(<App />)
    await waitFor(() => expect(attentionUrls.length).toBeGreaterThan(0))
    server.fired = [firedRow]
    server.alarms = [alarmRow]
    await pollNow()
    await waitFor(() => expect(document.title).toBe(`(2) ${BASE_TITLE}`))
    fireEvent.click(screen.getByRole('button', { name: /通知履歴/ }))
    await waitFor(() => expect(document.title).toBe(`(1) ${BASE_TITLE}`))
    expect(attentionUrls.at(-1)).toContain('fired_after_id=6')
    // ほかのタブにいる間に届いた発火も、入り直したときの読み直しで消える
    fireEvent.click(screen.getByRole('button', { name: /^イベント/ }))
    server.fired = [{ ...firedRow, id: 7 }, firedRow]
    await pollNow()
    await waitFor(() => expect(document.title).toBe(`(2) ${BASE_TITLE}`))
    fireEvent.click(screen.getByRole('button', { name: /通知履歴/ }))
    await waitFor(() => expect(document.title).toBe(`(1) ${BASE_TITLE}`))
  })

  it('概要を開いたまま届いた発火は、ブラウザのタブに戻っただけでは消さず、概要に入り直して読み直したら消す', async () => {
    window.location.hash = '#/summary'
    render(<App />)
    await waitFor(() => expect(attentionUrls.length).toBeGreaterThan(0))
    server.fired = [firedRow]
    await pollNow()
    await waitFor(() => expect(document.title).toBe(`(1) ${BASE_TITLE}`))
    act(() => { document.dispatchEvent(new Event('visibilitychange')) })
    await pollNow()
    expect(document.title).toBe(`(1) ${BASE_TITLE}`)
    expect(localStorage.getItem(NEW_ALERT_SEEN_KEY)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /^イベント/ }))
    fireEvent.click(screen.getByRole('button', { name: /^概要/ }))
    await waitFor(() => expect(document.title).toBe(BASE_TITLE))
  })

  it('ページが隠れている間にパネルが読み直しても、件数は消さない', async () => {
    render(<App />)
    await waitFor(() => expect(attentionUrls.length).toBeGreaterThan(0))
    server.fired = [firedRow]
    await pollNow()
    await waitFor(() => expect(document.title).toBe(`(1) ${BASE_TITLE}`))
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    fireEvent.click(screen.getByRole('button', { name: /通知履歴/ }))
    await act(async () => { await new Promise((r) => setTimeout(r, 20)) })
    await pollNow()
    expect(document.title).toBe(`(1) ${BASE_TITLE}`)
  })

  it('アンマウントしたらタイトルを元に戻す', async () => {
    server.fired = [firedRow]
    const { unmount } = render(<App />)
    await waitFor(() => expect(document.title).toBe(`(1) ${BASE_TITLE}`))
    unmount()
    expect(document.title).toBe(BASE_TITLE)
  })
})
