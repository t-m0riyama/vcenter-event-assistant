import { renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiGet } from '../api'
import { useMetricBaselineBand } from './useMetricBaselineBand'

vi.mock('../api', () => ({ apiGet: vi.fn() }))

const band = (low: number) => ({
  enabled: true,
  weeks: 4,
  points: [{ hour_start: '2026-01-01T00:00:00Z', low, median: low + 1, high: low + 2, weeks: 4 }],
})

describe('useMetricBaselineBand', () => {
  beforeEach(() => {
    vi.mocked(apiGet).mockReset().mockImplementation(() => new Promise(() => {}))
  })

  it('期間だけが動いたときは、新しい応答が届くまで前の帯を返す。系列が変われば返さない', async () => {
    let resolveSecond: (value: unknown) => void = () => {}
    vi.mocked(apiGet)
      .mockResolvedValueOnce(band(10))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveSecond = resolve }))
    const target = { vcenterId: 'vc-1', moid: 'host-1' }
    const { result, rerender } = renderHook(
      ({ t, from }) => useMetricBaselineBand(t, 'host.cpu.usage_pct', { from, to: '2026-01-01T02:00:00Z' }),
      { initialProps: { t: target as typeof target | null, from: '2026-01-01T00:00:00Z' } },
    )
    await waitFor(() => expect(result.current?.points[0].low).toBe(10))

    rerender({ t: target, from: '2026-01-01T00:05:00Z' })
    expect(result.current?.points[0].low).toBe(10)
    resolveSecond(band(20))
    await waitFor(() => expect(result.current?.points[0].low).toBe(20))

    rerender({ t: { vcenterId: 'vc-1', moid: 'host-2' }, from: '2026-01-01T00:05:00Z' })
    expect(result.current).toBeNull()
  })

  it('集計の対象外（aggregated: false）でも、点があれば今までどおり帯を返す（グラフのタブの表示を変えない）', async () => {
    vi.mocked(apiGet).mockResolvedValueOnce({ ...band(10), aggregated: false })
    const { result } = renderHook(() =>
      useMetricBaselineBand({ vcenterId: 'vc-1', moid: 'host-1' }, 'host.cpu.usage_pct', {
        from: '2026-01-01T00:00:00Z',
        to: '2026-01-01T02:00:00Z',
      }),
    )
    await waitFor(() => expect(result.current?.points[0].low).toBe(10))
  })
})
