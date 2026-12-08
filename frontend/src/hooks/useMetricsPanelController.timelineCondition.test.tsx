import type { ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../api'
import { TimeZoneProvider } from '../datetime/TimeZoneProvider'
import { ThemeProvider } from '../theme/ThemeProvider'
import { useMetricsPanelController } from './useMetricsPanelController'

vi.mock('../api', () => ({ apiGet: vi.fn() }))

const VC = '00000000-0000-4000-8000-000000000001'
const shared = {
  from: '2026-12-08T01:00:00.000Z',
  to: '2026-12-08T01:30:00.000Z',
  vcenterId: VC,
  entity: 'esx-01',
  entityMoid: 'host-1',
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
    if (path.startsWith('/api/metrics/keys')) return { metric_keys: ['host.cpu_usage_pct', 'host.memory_usage_pct'] }
    if (path.startsWith('/api/metrics?')) return { items: [], total: 0 }
    if (path.startsWith('/api/events/event-types')) return { event_types: [] }
    return []
  })
})
afterEach(() => localStorage.removeItem('vea.displayTimeZone'))

async function ready() {
  const hook = renderHook(() => useMetricsPanelController(vi.fn(), 300), { wrapper })
  await waitFor(() => expect(metricRequests().length).toBeGreaterThan(0))
  await waitFor(() => expect(hook.result.current.loading).toBe(false))
  return hook
}

describe('グラフ: タイムラインの条件を使う（Issue #549）', () => {
  it('期間を固定の端点で、vCenter と対象（moid）を写して 1 回だけ読み込む。指標とイベント種別は変えない', async () => {
    const { result } = await ready()
    act(() => result.current.setChartEventType('VmPoweredOnEvent'))
    const metric = result.current.metricKey
    const before = metricRequests().length
    let copy: ReturnType<typeof result.current.applyTimelineCondition> | undefined
    act(() => { copy = result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(metricRequests()).toHaveLength(before + 1))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(lastParams().get('vcenter_id')).toBe(VC)
    expect(lastParams().get('entity_moid')).toBe('host-1')
    expect(Date.parse(lastParams().get('from')!)).toBe(Date.parse(shared.from))
    // グラフの欄は分単位で、終了はその分の終わり（59 秒）までを含む（既存の仕様）
    const to = Date.parse(lastParams().get('to')!)
    expect(to).toBeGreaterThanOrEqual(Date.parse(shared.to))
    expect(to).toBeLessThan(Date.parse(shared.to) + 60_000)
    expect(result.current.vcenterId).toBe(VC)
    expect(result.current.entityFilter).toEqual({ moid: 'host-1', name: 'esx-01' })
    expect(result.current.metricKey).toBe(metric)
    expect(result.current.chartEventType).toBe('VmPoweredOnEvent')
    // 直近 N 時間の追従はやめ、タイムラインで見ている時間帯に固定する
    expect(result.current.graphRangeDisplayLabel).not.toMatch(/直近/)
    expect(result.current.rangeParts).toEqual({ fromDate: '2026-12-08', fromTime: '01:00', toDate: '2026-12-08', toTime: '01:30' })
    expect(result.current.snapshotChartGuidelineMs).toBeNull()
    expect(copy).toEqual({ copied: ['期間', 'vCenter', '対象'], skipped: ['起点'], extra: '指標は今のままです。' })
    await new Promise((r) => setTimeout(r, 30))
    expect(metricRequests()).toHaveLength(before + 1)
  })

  it('同じ条件でもう一度写すと読み直す', async () => {
    const { result } = await ready()
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBe(VC))
    await waitFor(() => expect(result.current.loading).toBe(false))
    const before = metricRequests().length
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(metricRequests()).toHaveLength(before + 1))
  })

  it('対象が名前だけ（moid なし）なら対象を写さず、前の対象の絞り込みも外す', async () => {
    const { result } = await ready()
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(result.current.entityFilter).not.toBeNull())
    let copy: ReturnType<typeof result.current.applyTimelineCondition> | undefined
    act(() => { copy = result.current.applyTimelineCondition({ ...shared, vcenterId: '', entityMoid: null, anchor: null }) })
    await waitFor(() => expect(lastParams().get('vcenter_id')).toBeNull())
    expect(lastParams().get('entity_moid')).toBeNull()
    expect(result.current.entityFilter).toBeNull()
    expect(copy).toEqual({ copied: ['期間', 'vCenter'], skipped: ['対象'] })
  })

  it('表示タイムゾーンの壁時計で欄に出す（30 分ずれる地域）', async () => {
    localStorage.setItem('vea.displayTimeZone', 'Asia/Kolkata')
    const { result } = await ready()
    act(() => { result.current.applyTimelineCondition(shared) })
    await waitFor(() => expect(result.current.rangeParts.fromTime).toBe('06:30'))
    expect(result.current.rangeParts.toTime).toBe('07:00')
    await waitFor(() => expect(Date.parse(lastParams().get('from')!)).toBe(Date.parse(shared.from)))
  })
})
