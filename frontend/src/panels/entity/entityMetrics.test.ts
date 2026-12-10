import { describe, expect, it } from 'vitest'

import type { MetricSeriesResponse } from '../../metrics/normalizeMetricSeriesResponse'
import { metricName, metricUnit } from '../../metrics/metricLabels'
import { mergeBaselineIntoRows } from '../../metrics/metricBaselineBand'
import { ENTITY_METRIC_DEFAULTS, metricLineRows, seriesRows } from './entityMetrics'

const VC = '11111111-1111-4111-8111-111111111111'
const series = (...points: [string, number][]): MetricSeriesResponse => ({
  total: points.length,
  points: points.map(([sampled_at, value]) => ({
    sampled_at, value, entity_name: 'esx-01', entity_moid: 'host-10', metric_key: 'host.cpu.usage_pct', vcenter_id: VC,
  })),
}) as MetricSeriesResponse
const ms = (iso: string) => Date.parse(iso)

describe('seriesRows', () => {
  it('puts a row without a value after the earlier point when two points are more than 2.5 intervals apart', () => {
    const rows = seriesRows(series(['2026-12-09T00:00:00Z', 10], ['2026-12-09T00:01:00Z', 11], ['2026-12-09T00:10:00Z', 12]), 60)
    expect(rows).toEqual([
      { tMs: ms('2026-12-09T00:00:00Z'), evCount: null, v: 10 },
      { tMs: ms('2026-12-09T00:01:00Z'), evCount: null, v: 11 },
      { tMs: ms('2026-12-09T00:02:00Z'), evCount: null, v: null },
      { tMs: ms('2026-12-09T00:10:00Z'), evCount: null, v: 12 },
    ])
  })

  it('does not cut the line when the gap is 2.5 intervals or less', () => {
    // 150 秒（60 秒の 2.5 倍ちょうど）と 120 秒の間は切らない
    const rows = seriesRows(series(['2026-12-09T00:00:00Z', 1], ['2026-12-09T00:02:30Z', 2], ['2026-12-09T00:04:30Z', 3]), 60)
    expect(rows.map((r) => r.v)).toEqual([1, 2, 3])
  })

  it('sorts the points by time and uses the given interval for the gap', () => {
    const rows = seriesRows(series(['2026-12-09T00:20:00Z', 2], ['2026-12-09T00:00:00Z', 1]), 300)
    expect(rows).toEqual([
      { tMs: ms('2026-12-09T00:00:00Z'), evCount: null, v: 1 },
      { tMs: ms('2026-12-09T00:05:00Z'), evCount: null, v: null },
      { tMs: ms('2026-12-09T00:20:00Z'), evCount: null, v: 2 },
    ])
    expect(seriesRows(series(['2026-12-09T00:00:00Z', 1], ['2026-12-09T00:10:00Z', 2]), 300).map((r) => r.v)).toEqual([1, 2])
  })

  it('returns no rows for an empty series', () => {
    expect(seriesRows(series(), 60)).toEqual([])
  })
})

describe('ENTITY_METRIC_DEFAULTS', () => {
  it('takes the name and the unit of every metric from metricLabels (not written by hand in the section)', () => {
    for (const metric of Object.values(ENTITY_METRIC_DEFAULTS).flat()) {
      expect(metricName(metric.key)).toBeDefined()
      expect(metric.name).toBe(metricName(metric.key))
      expect(metric.unit).toBe(metricUnit(metric.key))
      expect(metric.title).toBe(`${metricName(metric.key)}（${metricUnit(metric.key)}）`)
    }
    expect(ENTITY_METRIC_DEFAULTS.host.find((m) => m.key === 'host.disk.max_latency_ms')?.title).toBe('ディスク遅延（ms）')
  })
})

describe('metricLineRows', () => {
  const band = (hour: string) => ({ hour_start: hour, low: 1, median: 2, high: 3, weeks: 3 })
  const range = { fromMs: ms('2026-12-09T03:00:00Z'), toMs: ms('2026-12-09T06:00:00Z') }

  it('keeps the line connected across a band-only row that falls between two points', () => {
    // 300 秒ごとの点の間（04:00）に帯の時間帯の始まりが落ちる。帯だけの行は v を持たない
    const base = seriesRows(series(['2026-12-09T03:58:00Z', 10], ['2026-12-09T04:03:00Z', 11]), 300)
    const merged = mergeBaselineIntoRows(base, [band('2026-12-09T04:00:00Z')], range, ms('2026-12-09T06:00:00Z'))
    expect(merged.some((r) => r.tMs === ms('2026-12-09T04:00:00Z') && r.v === undefined)).toBe(true)
    const line = metricLineRows(merged)
    expect(line.map((r) => [r.tMs, r.v])).toEqual([[ms('2026-12-09T03:58:00Z'), 10], [ms('2026-12-09T04:03:00Z'), 11]])
  })

  it('still cuts the line at a gap in the collection (the null row stays)', () => {
    const base = seriesRows(series(['2026-12-09T03:00:00Z', 10], ['2026-12-09T04:30:00Z', 11]), 300)
    const merged = mergeBaselineIntoRows(base, [band('2026-12-09T04:00:00Z')], range, ms('2026-12-09T06:00:00Z'))
    expect(metricLineRows(merged).map((r) => r.v)).toEqual([10, null, 11])
  })
})
