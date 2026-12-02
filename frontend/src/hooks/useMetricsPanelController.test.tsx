import type { ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../api'
import { incidentTimelineManualSnapshotListItemSchema } from '../api/schemas'
import { TimeZoneProvider } from '../datetime/TimeZoneProvider'
import { ThemeProvider } from '../theme/ThemeProvider'
import { useMetricsPanelController, type MetricsSnapshotReplayInput } from './useMetricsPanelController'

vi.mock('../api', () => ({ apiGet: vi.fn() }))
const vcenterId = '00000000-0000-4000-8000-000000000001'
const item = incidentTimelineManualSnapshotListItemSchema.parse({
  snapshot_id: 'snapshot-1', operator_note: 'test',
  from: '2026-05-07T00:00:00Z', to: '2026-05-08T00:00:00Z',
  timestamp_utc: '2026-05-07T01:00:00Z',
  build_request_payload: { from: '2026-05-07T00:00:00Z', to: '2026-05-08T00:00:00Z' },
  graph_context: {
    vcenter_id: vcenterId, metric_key: 'host.memory_usage_pct', chart_event_type: 'VmPoweredOnEvent',
    captured_range: { from: '2026-05-07T02:00:00Z', to: '2026-05-07T03:00:00Z' },
  },
})
function wrapper({ children }: { children: ReactNode }) {
  return <ThemeProvider><TimeZoneProvider>{children}</TimeZoneProvider></ThemeProvider>
}
const metricRequests = () => vi.mocked(apiGet).mock.calls
  .map(([url]) => url).filter(url => url.startsWith('/api/metrics?'))

beforeEach(() => {
  localStorage.setItem('vea.displayTimeZone', 'UTC')
  vi.mocked(apiGet).mockReset().mockImplementation(async path => {
    if (path.startsWith('/api/metrics/keys')) return { metric_keys: ['host.cpu_usage_pct', 'host.memory_usage_pct'] }
    if (path.startsWith('/api/metrics?')) return { items: [], total: 0 }
    if (path.startsWith('/api/events/event-types')) return { event_types: [] }
    return []
  })
})
afterEach(() => localStorage.removeItem('vea.displayTimeZone'))

describe('useMetricsPanelController', () => {
  it('selects the default metric and clears hidden legend selections when the metric changes', async () => {
    const onError = vi.fn()
    const { result } = renderHook(() => useMetricsPanelController(onError, 300), { wrapper })
    await waitFor(() => expect(metricRequests().length).toBeGreaterThan(0))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.metricKeys).toContain(result.current.metricKey)
    act(() => result.current.onMetricsLegendClick({ dataKey: 'value' }))
    expect(result.current.hiddenSeriesDataKeys.has('value')).toBe(true)
    const selected = result.current.metricKey
    act(() => result.current.setMetricKey(selected === 'host.memory_usage_pct' ? 'host.cpu_usage_pct' : 'host.memory_usage_pct'))
    expect(result.current.hiddenSeriesDataKeys.size).toBe(0)
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(onError).not.toHaveBeenCalledWith(expect.any(String))
  })

  it('replays saved selections and range, preserves edits on normal rerenders, and clears the marker on exit', async () => {
    const onError = vi.fn()
    const { result, rerender } = renderHook(
      ({ replay }: { replay: MetricsSnapshotReplayInput | null }) => useMetricsPanelController(onError, 300, replay),
      { wrapper, initialProps: { replay: { item, nonce: 1 } } },
    )
    await waitFor(() => expect(metricRequests().length).toBeGreaterThan(0))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.vcenterId).toBe(vcenterId)
    expect(result.current.metricKey).toBe('host.memory_usage_pct')
    expect(result.current.chartEventType).toBe('VmPoweredOnEvent')
    expect(result.current.snapshotChartGuidelineMs).toBe(Date.parse(item.timestamp_utc))
    expect(result.current.chartGuidelineLabel).toBe('スナップショット')
    expect(result.current.rangeParts.fromTime).toBe('02:00')
    const request = new URL(metricRequests().at(-1)!, 'http://test')
    expect(request.searchParams.get('vcenter_id')).toBe(vcenterId)
    expect(request.searchParams.get('metric_key')).toBe('host.memory_usage_pct')
    expect(Date.parse(request.searchParams.get('from')!)).toBe(Date.parse('2026-05-07T02:00:00Z'))
    const resetKey = result.current.chartResetKey
    act(() => result.current.setChartEventType('edited'))
    rerender({ replay: { item, nonce: 1 } })
    expect(result.current.chartEventType).toBe('edited')
    expect(result.current.chartResetKey).toBe(resetKey)
    const before = metricRequests().length
    rerender({ replay: { item, nonce: 2 } })
    await waitFor(() => expect(metricRequests().length).toBeGreaterThan(before))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.chartEventType).toBe('VmPoweredOnEvent')
    expect(result.current.chartResetKey).toBe(resetKey + 1)
    rerender({ replay: null })
    expect(result.current.snapshotChartGuidelineMs).toBeNull()
    expect(result.current.metricKey).toBe('host.memory_usage_pct')
    expect(onError).not.toHaveBeenCalledWith(expect.any(String))
  })

  it('applies a snapshot-independent focus: vCenter, range and the marker, without forcing a metric', async () => {
    const onError = vi.fn()
    const focus = {
      from: '2026-05-07T04:00:00Z', to: '2026-05-07T05:00:00Z', vcenterId, markerUtc: '2026-05-07T04:30:00',
    }
    const { result } = renderHook(
      () => useMetricsPanelController(onError, 300, { focus, nonce: 1 }),
      { wrapper },
    )
    await waitFor(() => expect(metricRequests().length).toBeGreaterThan(0))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.vcenterId).toBe(vcenterId)
    expect(result.current.metricKey).not.toBe('')
    expect(result.current.metricKeys).toContain(result.current.metricKey)
    expect(result.current.chartEventType).toBe('')
    // Z の無い時刻は UTC として読む
    expect(result.current.snapshotChartGuidelineMs).toBe(Date.parse('2026-05-07T04:30:00Z'))
    expect(result.current.chartGuidelineLabel).toBe('選んだ行')
    expect(result.current.rangeParts.fromTime).toBe('04:00')
    const request = new URL(metricRequests().at(-1)!, 'http://test')
    expect(request.searchParams.get('vcenter_id')).toBe(vcenterId)
    expect(Date.parse(request.searchParams.get('from')!)).toBe(Date.parse('2026-05-07T04:00:00Z'))
    // グラフの入力は分単位で、終わりはその分の 59 秒までを含む（スナップショットと同じ）
    expect(Date.parse(request.searchParams.get('to')!)).toBe(Date.parse('2026-05-07T05:00:59Z'))
    expect(onError).not.toHaveBeenCalledWith(expect.any(String))
  })

  describe('focus without a snapshot: metric selection', () => {
    const focusBase = { from: '2026-05-07T04:00:00Z', to: '2026-05-07T05:00:00Z', vcenterId, markerUtc: '2026-05-07T04:30:00Z' }
    type Replay = Parameters<typeof useMetricsPanelController>[2]

    it('selects the focus metric and event type when the vCenter has that metric', async () => {
      const focus = { ...focusBase, metricKey: 'host.memory_usage_pct', chartEventType: 'VmPoweredOffEvent' }
      const { result } = renderHook(() => useMetricsPanelController(vi.fn(), 300, { focus, nonce: 1 }), { wrapper })
      await waitFor(() => expect(result.current.metricKey).toBe('host.memory_usage_pct'))
      await waitFor(() => expect(result.current.loading).toBe(false))
      expect(result.current.metricKey).toBe('host.memory_usage_pct')
      expect(result.current.chartEventType).toBe('VmPoweredOffEvent')
      const request = new URL(metricRequests().at(-1)!, 'http://test')
      expect(request.searchParams.get('metric_key')).toBe('host.memory_usage_pct')
    })

    it('keeps the current metric when the focus has no metric, and when the metric is not available', async () => {
      const { result, rerender } = renderHook(
        ({ replay }: { replay: Replay }) => useMetricsPanelController(vi.fn(), 300, replay),
        { wrapper, initialProps: { replay: null as Replay } },
      )
      await waitFor(() => expect(result.current.metricKeys.length).toBeGreaterThan(0))
      act(() => result.current.setMetricKey('host.memory_usage_pct'))
      await waitFor(() => expect(result.current.loading).toBe(false))
      rerender({ replay: { focus: focusBase, nonce: 1 } })
      await waitFor(() => expect(result.current.vcenterId).toBe(vcenterId))
      await waitFor(() => expect(result.current.loading).toBe(false))
      expect(result.current.metricKey).toBe('host.memory_usage_pct')
      rerender({ replay: { focus: { ...focusBase, metricKey: 'no.such.metric_key' }, nonce: 2 } })
      await waitFor(() => expect(result.current.loading).toBe(false))
      expect(result.current.metricKey).toBe('host.memory_usage_pct')
      expect(result.current.metricKeys).not.toContain('no.such.metric_key')
    })
  })
})

describe('useMetricsPanelController の平常の帯', () => {
  it('単独の vCenter で host の系列が 1 つなら帯を取得して行に重ねる', async () => {
    const hourStart = new Date(Math.floor((Date.now() - 3 * 3_600_000) / 3_600_000) * 3_600_000)
    const at = (min: number) => new Date(hourStart.getTime() + min * 60_000).toISOString()
    const hostPoints = [
      { vcenter_id: vcenterId, entity_moid: 'host-1', entity_name: 'esxi-1', metric_key: 'host.cpu_usage_pct', value: 10, sampled_at: at(5) },
      { vcenter_id: vcenterId, entity_moid: 'host-1', entity_name: 'esxi-1', metric_key: 'host.cpu_usage_pct', value: 12, sampled_at: at(30) },
    ]
    vi.mocked(apiGet).mockReset().mockImplementation(async path => {
      if (path.startsWith('/api/metrics/keys')) return { metric_keys: ['host.cpu_usage_pct'] }
      if (path.startsWith('/api/metrics/baseline'))
        return { enabled: true, weeks: 4, points: [{ hour_start: hourStart.toISOString(), low: 5, median: 9, high: 15, weeks: 4 }] }
      if (path.startsWith('/api/metrics?')) return { points: hostPoints, total: 2 }
      if (path.startsWith('/api/events/event-types')) return { event_types: [] }
      return []
    })
    const onError = vi.fn()
    const { result } = renderHook(() => useMetricsPanelController(onError, 300), { wrapper })
    act(() => result.current.setVcenterId(vcenterId))
    await waitFor(() => expect(result.current.loading).toBe(false))
    act(() => result.current.setMetricKey('host.cpu_usage_pct'))
    await waitFor(() => expect(result.current.points.length).toBe(2))
    await waitFor(() => expect(result.current.baselineBand?.weeks).toBe(4))
    const call = vi.mocked(apiGet).mock.calls.map(([u]) => u).find(u => u.startsWith('/api/metrics/baseline'))!
    const q = new URL(call, 'http://test').searchParams
    expect(q.get('vcenter_id')).toBe(vcenterId)
    expect(q.get('entity_moid')).toBe('host-1')
    expect(q.get('metric_key')).toBe('host.cpu_usage_pct')
    const metricsQuery = new URL(metricRequests().at(-1)!, 'http://test').searchParams
    expect(q.get('from')).toBe(metricsQuery.get('from'))
    expect(q.get('to')).toBe(metricsQuery.get('to'))
    expect(result.current.chartData.some(r => (r as { baselineBand?: unknown }).baselineBand != null)).toBe(true)
    expect(result.current.hiddenSeriesDataKeys.size).toBe(0)
  })
})
