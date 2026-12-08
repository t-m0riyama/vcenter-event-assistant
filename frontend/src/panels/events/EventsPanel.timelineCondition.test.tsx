/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { EventsPanel } from './EventsPanel'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { apiGet } from '../../api'
import { publishTimelineConditionShare } from '../../hooks/timelineConditionShare'

vi.mock('../../api', () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiPut: vi.fn(), apiPatch: vi.fn(), apiDelete: vi.fn() }))
vi.mock('../../preferences/useAutoRefreshPreferences', () => ({
  useAutoRefreshPreferences: () => ({ autoRefreshEnabled: false, autoRefreshIntervalMinutes: 1 }),
}))

const VC = '11111111-1111-4111-8111-111111111111'
const VC2 = '22222222-2222-4222-8222-222222222222'

const shared = {
  from: '2026-12-08T01:00:15.000Z',
  to: '2026-12-08T01:30:45.000Z',
  vcenterId: VC,
  entity: 'esx01',
  entityMoid: 'host-10',
  anchor: '2026-12-08T01:15:00.000Z',
}

const eventPaths = () => vi.mocked(apiGet).mock.calls.map(([p]) => p).filter((p) => p.startsWith('/api/events?'))
const lastParams = () => new URLSearchParams(eventPaths().at(-1)!.split('?')[1])
const button = () => screen.getByRole('button', { name: 'タイムラインの条件を使う' })
const notice = () => document.querySelector('[aria-live="polite"]')

function show(timeZone = 'UTC') {
  return render(
    <TimeZoneContext.Provider value={{ timeZone, setTimeZone: vi.fn() }}>
      <EventsPanel onError={vi.fn()} />
    </TimeZoneContext.Provider>,
  )
}

beforeEach(() => {
  window.history.replaceState(null, '', '/')
  vi.clearAllMocks()
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (path.startsWith('/api/vcenters')) return [{ id: VC, name: 'vc-1' }, { id: VC2, name: 'vc-2' }]
    return {
      total: 1,
      items: [{
        id: 1, vcenter_id: VC, severity: 'warning', notable_score: 50, message: 'メッセージ', user_comment: null,
        notable_tags: [], user_name: null, entity_type: null, event_type: 'HostConnectionLostEvent',
        occurred_at: '2026-10-03T01:00:00Z', entity_name: 'esx01', entity_moid: 'host-10',
      }],
    }
  })
})

afterEach(() => {
  window.history.replaceState(null, '', '/')
})

describe('イベント: タイムラインの条件を使う（Issue #549）', () => {
  it('タイムラインを読み込んでいなければ押せない。保存結果の表示中も押せない', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    expect(button()).toBeDisabled()
    expect(button()).toHaveAccessibleDescription('タイムラインを読み込むと使えます')
    act(() => publishTimelineConditionShare({ status: 'saved' }))
    expect(button()).toBeDisabled()
    expect(button()).toHaveAccessibleDescription('タイムラインは保存結果の表示中です')
  })

  it('押すと期間（秒まで）・vCenter・対象名を写して 1 回だけ読み込み、ほかの絞り込みは残す。欄は表示タイムゾーンの壁時計で出す', async () => {
    show('Asia/Kolkata')
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.change(screen.getByRole('spinbutton', { name: '最小スコア' }), { target: { value: '0' } })
    fireEvent.change(screen.getByLabelText('種別（含む）'), { target: { value: 'Host' } })
    await waitFor(() => expect(lastParams().get('event_type_contains')).toBe('Host'))
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    const before = eventPaths().length

    fireEvent.click(button())

    await waitFor(() => expect(eventPaths()).toHaveLength(before + 1))
    const params = lastParams()
    expect(params.get('from')).toBe(shared.from)
    expect(params.get('to')).toBe(shared.to)
    expect(params.get('vcenter_id')).toBe(VC)
    expect(params.get('entity_contains')).toBe('esx01')
    expect(params.get('min_score')).toBe('0')
    expect(params.get('event_type_contains')).toBe('Host')
    expect(screen.getByRole('combobox', { name: 'vCenter' })).toHaveValue(VC)
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('esx01')
    // Asia/Kolkata は UTC+5:30。欄は分単位の壁時計で、送る値は秒まで保つ
    expect(screen.getByLabelText('開始日')).toHaveValue('2026-12-08')
    expect(screen.getByLabelText('開始時刻')).toHaveValue('06:30')
    expect(screen.getByLabelText('終了時刻')).toHaveValue('07:00')
    expect(notice()).toHaveTextContent(
      'タイムラインの条件を写しました（期間・vCenter・対象（名前の部分一致））。起点はこのタブでは使えないため写していません。',
    )
    await new Promise((r) => setTimeout(r, 30))
    expect(eventPaths()).toHaveLength(before + 1)
  })

  it('押さなければ、タイムラインの条件が変わっても一覧の条件は変わらない', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    const before = eventPaths().length
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    await new Promise((r) => setTimeout(r, 30))
    expect(eventPaths()).toHaveLength(before)
    expect(screen.getByRole('combobox', { name: 'vCenter' })).toHaveValue('')
    expect(screen.getByLabelText('開始日')).toHaveValue('')
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('')
  })

  it('同じ条件でもう一度押すと読み直す', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    const before = eventPaths().length
    fireEvent.click(button())
    await waitFor(() => expect(eventPaths()).toHaveLength(before + 1))
    expect(lastParams().get('from')).toBe(shared.from)
  })

  it('対象が moid だけ（名前なし）なら対象を写さずに知らせる。タイムラインに対象が無ければ対象の欄を空にする', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.change(screen.getByLabelText('対象（含む）'), { target: { value: '前の値' } })
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, entity: '', anchor: null } }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    expect(lastParams().get('entity_contains')).toBeNull()
    expect(notice()).toHaveTextContent(
      'タイムラインの条件を写しました（期間・vCenter）。対象はこのタブでは使えないため写していません。',
    )

    act(() => publishTimelineConditionShare({
      status: 'loaded', condition: { ...shared, vcenterId: '', entity: '', entityMoid: null, anchor: null },
    }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBeNull())
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('')
    expect(notice()).toHaveTextContent('タイムラインの条件を写しました（期間・vCenter）。')
  })

  it('URL の条件も写したあとの条件に合わせる（vCenter が「すべて」ならクエリを外す）', async () => {
    window.history.replaceState(null, '', `/#/events?vcenter_id=${VC2}&from=2026-10-03T00:00:00Z&to=2026-10-03T03:00:00Z`)
    show()
    await screen.findByText('HostConnectionLostEvent')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    expect(window.location.hash.startsWith('#/events?')).toBe(true)
    const hash = new URLSearchParams(window.location.hash.split('?')[1])
    expect(hash.get('vcenter_id')).toBe(VC)
    expect(hash.get('from')).toBe(shared.from)
    expect(hash.get('to')).toBe(shared.to)
    // URL の書き換えで、写した対象を消さない（happy-dom は replaceState でも hashchange を送る）
    await new Promise((r) => setTimeout(r, 30))
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('esx01')

    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, vcenterId: '', entityMoid: null } }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBeNull())
    expect(window.location.hash).toBe('#/events')
  })
})
