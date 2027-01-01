import type { ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../api'
import { TimeZoneProvider } from '../datetime/TimeZoneProvider'
import { installMetricCatalog, type MetricCatalogDefinition } from '../metrics/knownMetricKeys'
import { ThemeProvider } from '../theme/ThemeProvider'
import { useMetricsPanelController } from './useMetricsPanelController'

vi.mock('../api', () => ({ apiGet: vi.fn() }))

/**
 * グラフの最初の指標（Issue #563 の PR G）。並びで `datastore.space.used_bytes` より前に来るキーが増えても、
 * 最初の指標を変えない。カタログはモジュールに残るので、初回の描画と、カタログを読んだ後の描画の両方で確かめる。
 */
const VC = '00000000-0000-4000-8000-000000000001'
const DEFAULT = 'datastore.space.used_bytes'
const LATENCY = 'datastore.latency.read_ms'
const catalog: MetricCatalogDefinition[] = [LATENCY, DEFAULT].map((key) => ({
  collector_id: 'builtin', key, display_name: key, unit: '', entity_type: 'Datastore',
  series_mode: 'entity', category: 'storage', description: '',
}))

function wrapper({ children }: { children: ReactNode }) {
  return <ThemeProvider><TimeZoneProvider>{children}</TimeZoneProvider></ThemeProvider>
}
const requestedMetrics = () => vi.mocked(apiGet).mock.calls
  .map(([url]) => url).filter((url) => url.startsWith('/api/metrics?'))
  .map((url) => new URL(url, 'http://test').searchParams.get('metric_key'))

type Replay = Parameters<typeof useMetricsPanelController>[2]
async function renderLoaded(replay: Replay = null) {
  const before = requestedMetrics().length
  // onError は外で 1 つだけ作る（描画のたびに作ると、取得の失敗の後に再取得が止まらない）
  const onError = vi.fn()
  const hook = renderHook(() => useMetricsPanelController(onError, 300, replay), { wrapper })
  await waitFor(() => expect(hook.result.current.metricKeys).toContain(LATENCY))
  await waitFor(() => expect(requestedMetrics().length).toBeGreaterThan(before))
  await waitFor(() => expect(hook.result.current.loading).toBe(false))
  return hook
}

beforeEach(() => {
  localStorage.setItem('vea.displayTimeZone', 'UTC')
  installMetricCatalog([])
  vi.mocked(apiGet).mockReset().mockImplementation(async (path) => {
    if (path.startsWith('/api/metrics/catalog')) return { metrics: catalog }
    if (path.startsWith('/api/metrics/keys')) return { metric_keys: [LATENCY, DEFAULT, 'host.cpu.usage_pct'] }
    if (path.startsWith('/api/metrics?')) return { points: [], total: 0 }
    if (path.startsWith('/api/events/event-types')) return { event_types: [] }
    return []
  })
})
afterEach(() => {
  installMetricCatalog([])
  localStorage.removeItem('vea.displayTimeZone')
})

describe('グラフの最初の指標', () => {
  it('並びの先頭に別のデータストアの指標が入っても、容量の使用量のままにする（初回と、カタログを読んだ後の描画）', async () => {
    const first = await renderLoaded()
    expect(first.result.current.metricKeys[0]).toBe(LATENCY)
    expect(first.result.current.metricKey).toBe(DEFAULT)
    first.unmount()

    const second = await renderLoaded()
    expect(second.result.current.metricKeys[0]).toBe(LATENCY)
    expect(second.result.current.metricKey).toBe(DEFAULT)
    expect(new Set(requestedMetrics())).toEqual(new Set([DEFAULT]))
  })

  it('利用者が選んだ指標は、vCenter を替えて一覧を読み直しても変えない', async () => {
    const { result } = await renderLoaded()
    act(() => result.current.setMetricKey(LATENCY))
    await waitFor(() => expect(requestedMetrics().at(-1)).toBe(LATENCY))
    const before = requestedMetrics().length
    act(() => result.current.setVcenterId(VC))
    await waitFor(() => expect(requestedMetrics().length).toBeGreaterThan(before))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.metricKey).toBe(LATENCY)
  })

  it('タイムラインから指定された指標を開く', async () => {
    installMetricCatalog(catalog)
    const { result } = await renderLoaded({
      focus: {
        from: '2026-05-07T04:00:00Z', to: '2026-05-07T05:00:00Z', vcenterId: VC,
        markerUtc: '2026-05-07T04:30:00Z', metricKey: 'host.cpu.usage_pct',
      },
      nonce: 1,
    })
    await waitFor(() => expect(result.current.metricKey).toBe('host.cpu.usage_pct'))
    await waitFor(() => expect(requestedMetrics().at(-1)).toBe('host.cpu.usage_pct'))
  })
})
