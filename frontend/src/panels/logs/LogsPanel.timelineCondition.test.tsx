/** @vitest-environment happy-dom */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { LogsPanel } from './LogsPanel'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { publishTimelineConditionShare } from '../../hooks/timelineConditionShare'

const row = {
  id: 1, vcenter_id: 'vc-1', source_id: 'esxi-1', host: 'esxi.local', log_kind: 'vmkernel',
  file_generation: 'gen-1', byte_offset: 12, occurred_at: null,
  collected_at: '2026-10-02T10:00:00Z', effective_at: '2026-10-02T10:00:00Z', severity: 'error', message: 'Storage error',
}
const response = (data: unknown) => Promise.resolve(new Response(JSON.stringify(data), { status: 200 }))

const shared = {
  from: '2026-12-08T01:00:15.000Z',
  to: '2026-12-08T01:30:45.000Z',
  vcenterId: 'vc-2',
  entity: 'esx-01',
  entityMoid: 'host-1',
  anchor: '2026-12-08T01:15:00.000Z',
}

afterEach(() => {
  localStorage.removeItem('vea.displayTimeZone')
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

function show({ hash = '#/logs', timeZone = 'UTC' }: { hash?: string; timeZone?: string } = {}) {
  localStorage.setItem('vea.displayTimeZone', timeZone)
  window.history.replaceState(null, '', `/${hash}`)
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const { pathname } = new URL(String(input), 'http://test')
    if (pathname === '/api/vcenters') return response([{ id: 'vc-1', name: 'Lab' }, { id: 'vc-2', name: 'Prod' }])
    if (pathname === '/api/plugins/collectors') return response({ generation: 1, collectors: [] })
    if (pathname === '/api/logs/patterns') return response({ items: [], total: 0, truncated: false, pending_count: 0 })
    return response({ items: [row], total: 1 })
  })
  vi.stubGlobal('fetch', fetchMock)
  render(<TimeZoneProvider><LogsPanel onError={vi.fn()} /></TimeZoneProvider>)
  const logRequests = () => fetchMock.mock.calls
    .map(([input]) => new URL(String(input), 'http://test'))
    .filter(({ pathname }) => pathname === '/api/logs')
  return { logRequests, last: () => logRequests().at(-1)!.searchParams }
}

const button = () => screen.getByRole('button', { name: 'タイムラインの条件を使う' })
const notice = () => document.querySelector('[aria-live="polite"]')

describe('ログ: タイムラインの条件を使う（Issue #549）', () => {
  it('タイムラインを読み込んでいなければ押せない。保存結果の表示中も押せない', async () => {
    show()
    await screen.findByText('esxi.local')
    expect(button()).toBeDisabled()
    expect(button()).toHaveAccessibleDescription('タイムラインを読み込むと使えます')
    act(() => publishTimelineConditionShare({ status: 'saved' }))
    expect(button()).toHaveAccessibleDescription('タイムラインは保存結果の表示中です')
  })

  it('押すと期間（秒まで）と vCenter を写して 1 回だけ読み込み、対象と起点は写さないと知らせる。ほかの絞り込みは残す', async () => {
    const { logRequests, last } = show({ timeZone: 'Asia/Kolkata' })
    await screen.findByText('esxi.local')
    fireEvent.change(screen.getByLabelText('本文（含む）'), { target: { value: 'error' } })
    await waitFor(() => expect(last().get('message_contains')).toBe('error'))
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    const before = logRequests().length

    fireEvent.click(button())

    await waitFor(() => expect(logRequests()).toHaveLength(before + 1))
    expect(last().get('from')).toBe(shared.from)
    expect(last().get('to')).toBe(shared.to)
    expect(last().get('vcenter_id')).toBe('vc-2')
    expect(last().get('message_contains')).toBe('error')
    expect(screen.getByRole('combobox', { name: 'vCenter' })).toHaveValue('vc-2')
    expect(screen.getByLabelText('開始時刻')).toHaveValue('06:30')
    expect(screen.getByLabelText('終了時刻')).toHaveValue('07:00')
    expect(notice()).toHaveTextContent(
      'タイムラインの条件を写しました（期間・vCenter）。対象・起点はこのタブでは使えないため写していません。',
    )
    await new Promise((r) => setTimeout(r, 30))
    expect(logRequests()).toHaveLength(before + 1)
    expect(window.location.hash).toBe(`#/logs?vcenter_id=vc-2&from=${encodeURIComponent(shared.from)}&to=${encodeURIComponent(shared.to)}`)
    // URL の書き換えで本文の絞り込みを消さない（happy-dom は replaceState でも hashchange を送る）
    expect(screen.getByLabelText('本文（含む）')).toHaveValue('error')
  })

  it('押さなければ、タイムラインの条件が変わってもログの条件は変わらない', async () => {
    const { logRequests } = show()
    await screen.findByText('esxi.local')
    const before = logRequests().length
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    await new Promise((r) => setTimeout(r, 30))
    expect(logRequests()).toHaveLength(before)
    expect(screen.getByRole('combobox', { name: 'vCenter' })).toHaveValue('')
  })

  it('同じ条件でもう一度押すと読み直す。vCenter が「すべて」なら URL のクエリを外す', async () => {
    const { logRequests, last } = show({ hash: '#/logs?vcenter_id=vc-1&from=2026-10-02T09:00:00Z&to=2026-10-02T11:00:00Z' })
    await screen.findByText('esxi.local')
    act(() => publishTimelineConditionShare({
      status: 'loaded', condition: { ...shared, vcenterId: '', entity: '', entityMoid: null, anchor: null },
    }))
    fireEvent.click(button())
    await waitFor(() => expect(last().get('from')).toBe(shared.from))
    expect(last().get('vcenter_id')).toBeNull()
    expect(window.location.hash).toBe('#/logs')
    expect(notice()).toHaveTextContent('タイムラインの条件を写しました（期間・vCenter）。')
    const before = logRequests().length
    fireEvent.click(button())
    await waitFor(() => expect(logRequests()).toHaveLength(before + 1))
  })

  it('型で絞り込み中に別の vCenter を写したら、型の絞り込みを解除して知らせる', async () => {
    const { last } = show({ hash: '#/logs?vcenter_id=vc-1&from=2026-10-02T09:00:00Z&to=2026-10-02T11:00:00Z&pattern_key=abcdef0123456789' })
    await screen.findByText('esxi.local')
    expect(last().get('pattern_key')).toBe('abcdef0123456789')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, entity: '', entityMoid: null, anchor: null } }))
    fireEvent.click(button())
    await waitFor(() => expect(last().get('vcenter_id')).toBe('vc-2'))
    expect(last().get('pattern_key')).toBeNull()
    expect(screen.queryByRole('button', { name: '型の絞り込みを解除' })).not.toBeInTheDocument()
    expect(notice()).toHaveTextContent('タイムラインの条件を写しました（期間・vCenter）。型の絞り込みを解除しました。')
  })
})
