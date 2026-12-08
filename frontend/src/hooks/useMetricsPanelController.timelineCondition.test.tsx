import type { ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../api'
import { TimeZoneProvider } from '../datetime/TimeZoneProvider'
import { ThemeProvider } from '../theme/ThemeProvider'
import { useMetricsPanelController } from './useMetricsPanelController'

vi.mock('../api', () => ({ apiGet: vi.fn() }))

const VC = '00000000-0000-4000-8000-000000000001'
/** VM の指標が 1 件も無い vCenter（指標を選び直すと VM 以外になる）。 */
const VC_NO_VM = '00000000-0000-4000-8000-000000000002'
/**
 * `HOST_CUSTOM` の無い vCenter。ホストの指標は既知の一覧に常にあるので、既知の一覧に無いホストの指標で、
 * 替わった先で指標を選び直す（先頭のデータストアの指標になる）場合を作る。
 */
const VC_NO_HOST = '00000000-0000-4000-8000-000000000003'
const HOST_CUSTOM = 'host.custom.ready_pct'
const VM_METRIC = 'vm.cpu.ready_pct'
const shared = {
  from: '2026-12-08T01:00:00.000Z',
  to: '2026-12-08T01:30:00.000Z',
  vcenterId: VC,
  entity: 'web-01',
  entityMoid: 'vm-42',
  anchor: '2026-12-08T01:15:00.000Z',
}

function wrapper({ children }: { children: ReactNode }) {
  return <ThemeProvider><TimeZoneProvider>{children}</TimeZoneProvider></ThemeProvider>
}
const metricRequests = () => vi.mocked(apiGet).mock.calls
  .map(([url]) => url).filter((url) => url.startsWith('/api/metrics?'))
const lastParams = () => new URL(metricRequests().at(-1)!, 'http://test').searchParams

beforeEach(() => {
  localStorage.setItem('vea.displayTimeZone', 'UTC')
  vi.mocked(apiGet).mockReset().mockImplementation(async (path) => {
    if (path.startsWith('/api/metrics/keys')) {
      if (path.includes(VC_NO_VM)) return { metric_keys: ['host.cpu.usage_pct'] }
      if (path.includes(VC_NO_HOST)) return { metric_keys: [VM_METRIC] }
      return { metric_keys: ['host.cpu.usage_pct', HOST_CUSTOM, VM_METRIC] }
    }
    if (path.startsWith('/api/metrics?')) return { items: [], total: 0 }
    if (path.startsWith('/api/events/event-types')) return { event_types: [] }
    return []
  })
})
afterEach(() => localStorage.removeItem('vea.displayTimeZone'))

async function ready({ vcenterId = '', metric = '' }: { vcenterId?: string; metric?: string } = {}) {
  const hook = renderHook(() => useMetricsPanelController(vi.fn(), 300), { wrapper })
  await waitFor(() => expect(metricRequests().length).toBeGreaterThan(0))
  await waitFor(() => expect(hook.result.current.loading).toBe(false))
  if (vcenterId) {
    act(() => hook.result.current.setVcenterId(vcenterId))
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(vcenterId))
  }
  if (metric) {
    act(() => hook.result.current.setMetricKey(metric))
    await waitFor(() => expect(lastParams().get('metric_key')).toBe(metric))
  }
  await waitFor(() => expect(hook.result.current.loading).toBe(false))
  return hook
}

type Copy = ReturnType<ReturnType<typeof useMetricsPanelController>['applyTimelineCondition']>

describe('グラフ: タイムラインの条件を使う（Issue #549）', () => {
  it('VM の指標を表示中で、タイムラインの対象が VM なら、期間・vCenter・対象を写して 1 回だけ読み込む', async () => {
    const { result } = await ready({ vcenterId: VC, metric: VM_METRIC })
    act(() => result.current.setChartEventType('VmPoweredOnEvent'))
    const before = metricRequests().length
    let copy: Copy | undefined
    act(() => { copy = result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(metricRequests()).toHaveLength(before + 1))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(lastParams().get('vcenter_id')).toBe(VC)
    expect(lastParams().get('entity_moid')).toBe('vm-42')
    expect(lastParams().get('metric_key')).toBe(VM_METRIC)
    expect(result.current.entityFilter).toEqual({ moid: 'vm-42', name: 'web-01', kind: 'vm' })
    expect(result.current.metricKey).toBe(VM_METRIC)
    expect(result.current.chartEventType).toBe('VmPoweredOnEvent')
    // 直近 N 時間の追従はやめ、タイムラインで見ている時間帯に固定する
    expect(result.current.graphRangeDisplayLabel).not.toMatch(/直近/)
    expect(result.current.snapshotChartGuidelineMs).toBeNull()
    expect(copy).toEqual({
      copied: ['期間', 'vCenter', '対象'],
      notCopied: ['起点'],
      notes: ['期間を固定し、直近の自動の追従を止めました', '指標は今のまま'],
    })
    await new Promise((r) => setTimeout(r, 30))
    expect(metricRequests()).toHaveLength(before + 1)
  })

  it('期間の終わりは 1ms 前の分にする（境目ちょうどは前の分）。始まりは分に切り捨てる', async () => {
    const { result } = await ready()
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    expect(result.current.rangeParts).toEqual({ fromDate: '2026-12-08', fromTime: '01:00', toDate: '2026-12-08', toTime: '01:29' })
    expect(lastParams().get('from')).toBe('2026-12-08T01:00:00.000Z')
    expect(lastParams().get('to')).toBe('2026-12-08T01:29:59.000Z')
  })

  it('秒の端数がある期間: 始まりはその分の 0 秒から、終わりはその分の 59 秒まで', async () => {
    const { result } = await ready()
    act(() => { result.current.applyTimelineCondition({ ...shared, from: '2026-12-08T01:00:15.250Z', to: '2026-12-08T01:30:45.500Z' }) })
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    expect(lastParams().get('from')).toBe('2026-12-08T01:00:00.000Z')
    expect(lastParams().get('to')).toBe('2026-12-08T01:30:59.000Z')
  })

  it('同じ条件でもう一度写すと読み直す。2 回目は追従の一言を言わない（もう固定のため）', async () => {
    const { result } = await ready({ vcenterId: VC, metric: VM_METRIC })
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('vm-42'))
    await waitFor(() => expect(result.current.loading).toBe(false))
    const before = metricRequests().length
    let copy: Copy | undefined
    act(() => { copy = result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(metricRequests()).toHaveLength(before + 1))
    expect(copy?.notes).toEqual(['指標は今のまま'])
  })

  it('VM・ホスト以外の対象・名前だけの対象は写さず、前の対象の絞り込みを外して理由を言う', async () => {
    const { result } = await ready({ vcenterId: VC, metric: VM_METRIC })
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(result.current.entityFilter).not.toBeNull())
    let copy: Copy | undefined
    act(() => { copy = result.current.applyTimelineCondition({ ...shared, entity: 'ds-01', entityMoid: 'datastore-1', anchor: null }) })
    await waitFor(() => expect(lastParams().get('entity_moid')).toBeNull())
    expect(result.current.entityFilter).toBeNull()
    expect(copy).toEqual({
      copied: ['期間', 'vCenter'],
      notCopied: [],
      notes: ['タイムラインの対象（ds-01）はこのタブでは絞れないため、対象の絞り込みを外しました', '指標は今のまま'],
    })
    act(() => { copy = result.current.applyTimelineCondition({ ...shared, entityMoid: null, anchor: null }) })
    expect(copy?.notes).toEqual(['タイムラインの対象（web-01）はこのタブでは絞れないため写していません', '指標は今のまま'])
  })

  it('ホストの対象は、今の指標がホストの指標なら写す（Issue #548 で広げた）。VM の指標では写さず、前の対象を外す', async () => {
    const { result } = await ready({ vcenterId: VC, metric: VM_METRIC })
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(result.current.entityFilter).not.toBeNull())
    let copy: Copy | undefined
    const host = { ...shared, entity: 'esx-01', entityMoid: 'host-1', anchor: null }
    act(() => { copy = result.current.applyTimelineCondition(host) })
    await waitFor(() => expect(lastParams().get('entity_moid')).toBeNull())
    expect(result.current.entityFilter).toBeNull()
    expect(copy?.notes).toEqual(['タイムラインの対象（esx-01）は今の指標では絞れないため、対象の絞り込みを外しました', '指標は今のまま'])

    act(() => result.current.setMetricKey('host.cpu.usage_pct'))
    await waitFor(() => expect(lastParams().get('metric_key')).toBe('host.cpu.usage_pct'))
    act(() => { copy = result.current.applyTimelineCondition(host) })
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('host-1'))
    expect(result.current.entityFilter).toEqual({ moid: 'host-1', name: 'esx-01', kind: 'host' })
    expect(copy?.copied).toEqual(['期間', 'vCenter', '対象'])
  })

  it('VM の対象でも、今の指標が VM の指標でなければ写さない', async () => {
    const { result } = await ready({ vcenterId: VC, metric: 'host.cpu.usage_pct' })
    let copy: Copy | undefined
    act(() => { copy = result.current.applyTimelineCondition({ ...shared, anchor: null }) })
    await waitFor(() => expect(metricRequests().length).toBeGreaterThan(0))
    expect(result.current.entityFilter).toBeNull()
    expect(copy?.notes).toContain('タイムラインの対象（web-01）は今の指標では絞れないため写していません')
  })

  it('タイムラインに対象が無ければ、前の対象の絞り込みを外して知らせる', async () => {
    const { result } = await ready({ vcenterId: VC, metric: VM_METRIC })
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(result.current.entityFilter).not.toBeNull())
    let copy: Copy | undefined
    act(() => { copy = result.current.applyTimelineCondition({ ...shared, entity: '', entityMoid: null, anchor: null }) })
    expect(result.current.entityFilter).toBeNull()
    expect(copy?.notes).toEqual(['タイムラインに対象がないため、対象の絞り込みを外しました', '指標は今のまま'])
  })

  it('vCenter が替わるときは「指標は今のまま」と言わない。替わった先で VM の指標が無ければ、対象と指標の組を崩さない', async () => {
    const { result } = await ready({ metric: VM_METRIC })
    let copy: Copy | undefined
    act(() => { copy = result.current.applyTimelineCondition({ ...shared, vcenterId: VC_NO_VM, anchor: null }) })
    expect(copy?.notes).not.toContain('指標は今のまま')
    await waitFor(() => expect(result.current.metricKey).not.toMatch(/^vm\./))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.entityFilter).toBeNull()
    // VM 以外の指標を、VM の moid で絞って取りに行かない（空のグラフになる）
    const mixed = metricRequests().map((u) => new URL(u, 'http://test').searchParams)
      .filter((p) => p.get('vcenter_id') === VC_NO_VM && p.get('entity_moid'))
    expect(mixed).toEqual([])
  })

  it.each([
    ['VM', VM_METRIC, VC_NO_VM, { entity: 'web-01', entityMoid: 'vm-42' }],
    ['ホスト', HOST_CUSTOM, VC_NO_HOST, { entity: 'esx-01', entityMoid: 'host-1' }],
  ] as const)('%s: vCenter が替わり、選び直した指標の種類が変わって対象を外したら、知らせを「写していない: 対象」と理由に直す', async (_, metric, vcenterId, target) => {
    const { result } = await ready({ vcenterId: VC, metric })
    let copy: Copy | undefined
    act(() => { copy = result.current.applyTimelineCondition({ ...shared, ...target, vcenterId, anchor: null }) })
    await waitFor(() => expect(result.current.entityFilter).toBeNull())
    expect(copy?.settled).toBeDefined()
    const settled = await copy!.settled!
    expect(settled.copied).toEqual(['期間', 'vCenter'])
    expect(settled.notCopied).toEqual(['対象'])
    expect(settled.notes).toEqual([
      '期間を固定し、直近の自動の追従を止めました',
      `vCenter を替えて選び直した指標ではタイムラインの対象（${target.entity}）を絞れないため、対象の絞り込みを外しました`,
    ])
  })

  it('vCenter が替わっても、選び直した指標の種類が同じなら、写した対象のまま知らせる', async () => {
    const { result } = await ready({ metric: VM_METRIC })
    let copy: Copy | undefined
    act(() => { copy = result.current.applyTimelineCondition({ ...shared, anchor: null }) })
    await waitFor(() => expect(lastParams().get('entity_moid')).toBe('vm-42'))
    const settled = await copy!.settled!
    expect(settled.copied).toEqual(['期間', 'vCenter', '対象'])
    expect(settled.notCopied).toEqual([])
    expect(result.current.entityFilter).toEqual({ moid: 'vm-42', name: 'web-01', kind: 'vm' })
  })

  it('表示タイムゾーンの壁時計で欄に出す（30 分ずれる地域）', async () => {
    localStorage.setItem('vea.displayTimeZone', 'Asia/Kolkata')
    const { result } = await ready()
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(result.current.rangeParts.fromTime).toBe('06:30'))
    expect(result.current.rangeParts.toTime).toBe('06:59')
    await waitFor(() => expect(lastParams().get('from')).toBe('2026-12-08T01:00:00.000Z'))
    expect(lastParams().get('to')).toBe('2026-12-08T01:29:59.000Z')
  })
})
