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
const server = {
  fired: [] as (typeof firedRow)[],
  alarms: [] as (typeof alarmRow)[],
  /** /api/alarms/active の vCenter ごとの取得状態 */
  vcenters: [] as { status: string }[],
}

function source(status: string, id = 'vc-1') {
  return { vcenter_id: id, vcenter_name: id, status, last_success_at: null, red_count: 0, yellow_count: 0 }
}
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
    if (url.pathname === '/api/alarms/active') return json({ vcenters: server.vcenters, items: [], next_cursor: null })
    return Promise.resolve(new Response('{}', { status: 404 }))
  }))
}

/** 見た記憶の値 */
function seenValue(): { historyId: number; alarmsAt: string | null; alarms: unknown[] } | null {
  const raw = localStorage.getItem(NEW_ALERT_SEEN_KEY)
  return raw === null ? null : JSON.parse(raw).value
}

/** 開いていたパネルが、最初の応答の後の読み直しで見たことにするまで待つ（その後に行を足す） */
async function settlePanelReload(panelPath: string) {
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.filter((c) => String(c[0]).startsWith(panelPath)).length).toBeGreaterThan(1))
  await waitFor(() => expect(seenValue()).not.toBeNull())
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
  server.vcenters = []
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
    await settlePanelReload('/api/dashboard/firing-alerts')
    server.fired = [firedRow]
    await pollNow()
    await waitFor(() => expect(document.title).toBe(`(1) ${BASE_TITLE}`))
    act(() => { document.dispatchEvent(new Event('visibilitychange')) })
    await pollNow()
    expect(document.title).toBe(`(1) ${BASE_TITLE}`)
    // 開いた直後の読み直しで見たのは、届く前の 5 まで
    expect(seenValue()?.historyId).toBe(5)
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
    // パネルが一覧を読み終えて（表に出て）から確かめる
    await screen.findByText(/通知履歴はまだありません|通知履歴がありません|0 件/)
    await pollNow()
    expect(document.title).toBe(`(1) ${BASE_TITLE}`)
    expect(localStorage.getItem(NEW_ALERT_SEEN_KEY)).toBeNull()
  })

  it.each([
    ['概要', '#/summary', '/api/dashboard/firing-alerts'],
    ['通知履歴', '#/alerts', '/api/alerts/history'],
  ])('%sを開いたまま読み直しても、最初の応答の後に表示を残して読み直し、件数を消す（レビューの指摘 1）', async (_name, hash, panelPath) => {
    window.location.hash = hash
    server.fired = [firedRow]
    render(<App />)
    const panelCalls = () => vi.mocked(fetch).mock.calls.filter((c) => String(c[0]).startsWith(panelPath)).length
    // 最初の応答で基準が分かった後に、パネルが表示を残して読み直し、そこで見たことにする
    await waitFor(() => expect(panelCalls()).toBeGreaterThan(1))
    await waitFor(() => expect(seenValue()?.historyId).toBe(6))
    await pollNow()
    await waitFor(() => expect(attentionUrls.at(-1)).toContain('fired_after_id=6'))
    await waitFor(() => expect(document.title).toBe(BASE_TITLE))
  })

  it('概要の重大アラームの区画は、有効な vCenter がすべて取得できているときだけ見たことにする（レビューの指摘 5）', async () => {
    window.location.hash = '#/summary'
    server.vcenters = [source('ready'), source('failed', 'vc-2')]
    render(<App />)
    await settlePanelReload('/api/alarms/active')
    server.alarms = [alarmRow]
    await pollNow()
    await waitFor(() => expect(document.title).toBe(`(1) ${BASE_TITLE}`))
    // 一部の vCenter が取得できていない間は、入り直しても消さない
    fireEvent.click(screen.getByRole('button', { name: /^イベント/ }))
    fireEvent.click(screen.getByRole('button', { name: /^概要/ }))
    await screen.findByText('1/2 台の vCenter だけを確かめました')
    // 区画を読み終えた時点で、重大アラームを見たことにしていない（発火の区画の分は書かれてよい）
    expect(seenValue()?.alarms ?? []).toEqual([])
    await pollNow()
    expect(document.title).toBe(`(1) ${BASE_TITLE}`)
    // すべて取得できたら、入り直したときに消す
    server.vcenters = [source('ready'), source('ready', 'vc-2')]
    fireEvent.click(screen.getByRole('button', { name: /^イベント/ }))
    fireEvent.click(screen.getByRole('button', { name: /^概要/ }))
    await waitFor(() => expect(document.title).toBe(BASE_TITLE))
  })

  it('アンマウントしたらタイトルを元に戻す', async () => {
    server.fired = [firedRow]
    const { unmount } = render(<App />)
    await waitFor(() => expect(document.title).toBe(`(1) ${BASE_TITLE}`))
    unmount()
    expect(document.title).toBe(BASE_TITLE)
  })
})
