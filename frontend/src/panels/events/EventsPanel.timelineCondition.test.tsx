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

/** 別の画面へ移る・戻る（hashchange は oldURL・newURL 付き。happy-dom は replaceState でも送るので、重なっても同じ結果になること）。 */
function navigate(url: string) {
  act(() => {
    const oldURL = window.location.href
    window.history.replaceState(null, '', url)
    window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL, newURL: window.location.href }))
  })
}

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

  it('押すと期間・vCenter・対象名を写して 1 回だけ読み込み、ほかの絞り込みは残す。終わりは 1ms 前にする（タイムラインは終わりを含まない）', async () => {
    show('Asia/Kolkata')
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.change(screen.getByRole('spinbutton', { name: '最小スコア' }), { target: { value: '0' } })
    fireEvent.change(screen.getByLabelText('種別（含む）'), { target: { value: 'Host' } })
    await waitFor(() => expect(lastParams().get('event_type_contains')).toBe('Host'))
    // 名前だけで絞ったタイムライン（moid が無い）
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, entityMoid: null } }))
    const before = eventPaths().length

    fireEvent.click(button())

    await waitFor(() => expect(eventPaths()).toHaveLength(before + 1))
    const params = lastParams()
    expect(params.get('from')).toBe(shared.from)
    expect(params.get('to')).toBe('2026-12-08T01:30:44.999Z')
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
      '写した: 期間・vCenter・対象 ／ 写していない: 起点。対象は名前に「esx01」を含むもの（似た名前も含む）。',
    )
    await new Promise((r) => setTimeout(r, 30))
    expect(eventPaths()).toHaveLength(before + 1)
  })

  it('終わりが分のちょうどなら、送る終わりは 1ms 前で、欄の終わりはその前の分になる', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    act(() => publishTimelineConditionShare({
      status: 'loaded', condition: { ...shared, entityMoid: null, from: '2026-12-08T01:00:00.000Z', to: '2026-12-08T01:30:00.000Z' },
    }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    expect(lastParams().get('from')).toBe('2026-12-08T01:00:00.000Z')
    expect(lastParams().get('to')).toBe('2026-12-08T01:29:59.999Z')
    expect(screen.getByLabelText('終了時刻')).toHaveValue('01:29')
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

  it('タイムラインが vCenter と moid で絞っていれば、moid で写す（名前の欄は空にし、終わりはそのまま。moid の一覧は終わりを含まない）', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.change(screen.getByLabelText('対象（含む）'), { target: { value: '前の値' } })
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('host-10'))
    expect(lastParams().get('vcenter_id')).toBe(VC)
    expect(lastParams().get('from')).toBe(shared.from)
    expect(lastParams().get('to')).toBe(shared.to)
    expect(lastParams().get('entity_contains')).toBeNull()
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('')
    expect(screen.getByText(/対象を moid/)).toHaveTextContent('host-10')
    expect(notice()).toHaveTextContent(
      '写した: 期間・vCenter・対象 ／ 写していない: 起点。対象は moid（host-10）で一致するものと、moid の無い古いイベントのうち対象名が「esx01」のもの（関連する対象を含む。タイムラインと同じ）。',
    )
  })

  it('タイムラインに名前と moid の両方があれば、名前も写して moid の無い古いイベントを名前で拾う（タイムラインと同じ。PR #632 の指摘）', async () => {
    window.history.replaceState(null, '', '/#/events')
    show()
    await screen.findByText('HostConnectionLostEvent')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('host-10'))
    // 名前は部分一致の欄（entity_contains）とは別の引数で送る
    expect(lastParams().get('entity')).toBe('esx01')
    expect(lastParams().get('entity_contains')).toBeNull()
    expect(screen.getByText(/対象を moid/)).toHaveTextContent('moid の無い古いイベントは、対象名「esx01」で拾います')
    // URL にも残す（再読み込みで同じ一覧）
    const hash = new URLSearchParams(window.location.hash.split('?')[1])
    expect(hash.get('entity_moid')).toBe('host-10')
    expect(hash.get('entity')).toBe('esx01')
    // 対象の絞り込みを外すと、名前も外れる
    fireEvent.click(screen.getByRole('button', { name: '対象の絞り込みを外す' }))
    await waitFor(() => expect(lastParams().has('entity_moid')).toBe(false))
    expect(lastParams().has('entity')).toBe(false)
  })

  it('moid だけのタイムライン（名前なし）なら名前は送らない', async () => {
    window.history.replaceState(null, '', '/#/events')
    show()
    await screen.findByText('HostConnectionLostEvent')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, entity: '' } }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('host-10'))
    expect(lastParams().has('entity')).toBe(false)
    expect(new URLSearchParams(window.location.hash.split('?')[1]).has('entity')).toBe(false)
  })

  it('moid だけで絞ったタイムライン（名前なし）も moid で写す', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, entity: '', anchor: null } }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('host-10'))
    expect(lastParams().get('to')).toBe(shared.to)
    expect(notice()).toHaveTextContent('写した: 期間・vCenter・対象。対象は moid（host-10）で一致するもの（関連する対象を含む。タイムラインと同じ）。')
  })

  it('詳細画面のリンクの moid で絞っている一覧にタイムラインの条件を写すと、タイムラインの moid に入れ替わる。名前だけのタイムラインなら moid は外れる', async () => {
    window.history.replaceState(null, '', `/#/events?vcenter_id=${VC}&from=2026-12-08T00:00:00.000Z&to=2026-12-08T06:00:00.000Z&min_score=1&entity_moid=host-99`)
    show()
    await screen.findByText('HostConnectionLostEvent')
    expect(lastParams().get('entity_moid')).toBe('host-99')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: shared }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('from')).toBe(shared.from))
    expect(lastParams().get('entity_moid')).toBe('host-10')
    // 写した条件は URL にも残す（再読み込みで同じ一覧）
    expect(window.location.hash).toContain('entity_moid=host-10')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, entityMoid: null } }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().has('entity_moid')).toBe(false))
    expect(lastParams().get('entity_contains')).toBe('esx01')
    expect(screen.queryByText(/対象を moid/)).not.toBeInTheDocument()
  })

  it('タイムラインに対象が無ければ、対象の欄を空にして知らせる（前も空なら何も言わない）', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.change(screen.getByLabelText('対象（含む）'), { target: { value: '前の値' } })
    act(() => publishTimelineConditionShare({
      status: 'loaded', condition: { ...shared, vcenterId: '', entity: '', entityMoid: null, anchor: null },
    }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('entity_contains')).toBeNull())
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('')
    expect(notice()).toHaveTextContent('写した: 期間・vCenter。タイムラインに対象がないため、対象の絞り込みを外しました。')
    fireEvent.click(button())
    expect(notice()).toHaveTextContent(/^写した: 期間・vCenter。$/)
  })

  it('URL の条件も写したあとの条件に合わせる（種別を含める。終わりは 1ms 前。vCenter が「すべて」ならクエリを外す）', async () => {
    window.history.replaceState(null, '', `/#/events?vcenter_id=${VC2}&from=2026-10-03T00:00:00Z&to=2026-10-03T03:00:00Z&event_type=Host`)
    show()
    await screen.findByText('HostConnectionLostEvent')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, entityMoid: null } }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    expect(window.location.hash.startsWith('#/events?')).toBe(true)
    const hash = new URLSearchParams(window.location.hash.split('?')[1])
    expect(hash.get('vcenter_id')).toBe(VC)
    expect(hash.get('from')).toBe(shared.from)
    expect(hash.get('to')).toBe('2026-12-08T01:30:44.999Z')
    expect(hash.get('event_type')).toBe('Host')
    // URL の書き換えで、写した対象を消さない（happy-dom は replaceState でも hashchange を送る）
    await new Promise((r) => setTimeout(r, 30))
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('esx01')

    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, vcenterId: '', entityMoid: null } }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBeNull())
    expect(window.location.hash).toBe('#/events')
  })

  it('写したあと別の画面へ移って戻っても、ほかの絞り込みを消さない。別の URL のリンクは今までどおり取り込む', async () => {
    window.history.replaceState(null, '', '/#/events')
    show()
    await screen.findByText('HostConnectionLostEvent')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...shared, entityMoid: null } }))
    fireEvent.click(button())
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    fireEvent.change(screen.getByLabelText('種別（含む）'), { target: { value: 'Host' } })
    const copied = window.location.href

    navigate(`/#/logs?vcenter_id=${VC}&from=2026-12-08T01:00:00Z&to=2026-12-08T02:00:00Z`)
    navigate(copied)
    await new Promise((r) => setTimeout(r, 30))
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('esx01')
    expect(screen.getByLabelText('種別（含む）')).toHaveValue('Host')

    // 別の URL の相関リンクは取り込む（ほかの絞り込みを外す）
    navigate(`/#/events?vcenter_id=${VC2}&from=2026-10-03T00:00:00Z&to=2026-10-03T03:00:00Z`)
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC2))
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('')
    expect(screen.getByLabelText('種別（含む）')).toHaveValue('')

    // 取り込んだあとに写した URL へ戻ったら、それはもう自分の今の条件ではないので取り込む
    navigate(copied)
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    expect(lastParams().get('to')).toBe('2026-12-08T01:30:44.999Z')
  })
})
