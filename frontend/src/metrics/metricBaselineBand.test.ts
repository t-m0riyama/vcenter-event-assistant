import { describe, expect, it } from 'vitest'
import type { MetricChartRowHost, MetricChartSeriesLine } from './buildMetricsChartModel'
import {
  fallbackBaselineTarget,
  nextRememberedBaselineTarget,
  mergeBaselineIntoRows,
  needsSingleSeriesForBaseline,
  pickBaselineTarget,
  resolveBaselineRange,
} from './metricBaselineBand'

const series = (n: number): MetricChartSeriesLine[] =>
  Array.from({ length: n }, (_, i) => ({
    dataKey: `m_h${i}`,
    legendName: `h${i}`,
    vcenterId: 'vc1',
    moid: `host-${i}`,
  }))

const base = (over: Partial<Parameters<typeof pickBaselineTarget>[0]> = {}) => ({
  chartModel: { mode: 'host' as const, metricSeries: series(1) },
  metricKey: 'host.cpu_usage_pct',
  vcenterId: 'vc1',
  hiddenSeriesDataKeys: new Set<string>(),
  ...over,
})

describe('fallbackBaselineTarget', () => {
  const remembered = { metricKey: 'host.cpu_usage_pct', target: { vcenterId: 'vc1', moid: 'host-1', name: 'h1' } }
  const empty = { mode: 'host' as const, metricSeries: [] }
  it('系列が無いときだけ、同じ vCenter・指標で覚えた対象を返す', () => {
    expect(fallbackBaselineTarget(base({ chartModel: empty }), remembered)).toEqual(remembered.target)
    expect(fallbackBaselineTarget(base(), remembered)).toBeNull()
    expect(fallbackBaselineTarget(base({ chartModel: empty, vcenterId: 'vc2' }), remembered)).toBeNull()
    expect(fallbackBaselineTarget(base({ chartModel: empty, metricKey: 'host.mem.usage_pct' }), remembered)).toBeNull()
    expect(fallbackBaselineTarget(base({ chartModel: empty }), null)).toBeNull()
  })
})

describe('nextRememberedBaselineTarget', () => {
  const x = { vcenterId: 'vc1', moid: 'host-1', name: 'h1' }
  const key = 'host.cpu_usage_pct'
  it('選んだ対象を覚え、同じなら同じオブジェクトを返す。名前が変われば覚え直す', () => {
    const r = nextRememberedBaselineTarget(null, x, key, true)
    expect(r).toEqual({ metricKey: key, target: x })
    expect(nextRememberedBaselineTarget(r, { ...x }, key, true)).toBe(r)
    expect(nextRememberedBaselineTarget(r, { ...x, name: 'h1-new' }, key, true)?.target.name).toBe('h1-new')
  })
  it('系列があるのに選ばれていなければ忘れ、系列が無ければ残す', () => {
    const r = { metricKey: key, target: x }
    expect(nextRememberedBaselineTarget(r, null, key, true)).toBeNull()
    expect(nextRememberedBaselineTarget(r, null, key, false)).toBe(r)
  })
})

describe('pickBaselineTarget', () => {
  it('host.* ・vCenter 単独・系列 1 つなら対象を返す', () => {
    expect(pickBaselineTarget(base())).toEqual({ vcenterId: 'vc1', moid: 'host-0', name: 'h0' })
  })
  it('凡例で他を隠して 1 つだけ表示なら対象を返す', () => {
    const t = pickBaselineTarget(
      base({ chartModel: { mode: 'host', metricSeries: series(3) }, hiddenSeriesDataKeys: new Set(['m_h0', 'm_h2']) }),
    )
    expect(t).toEqual({ vcenterId: 'vc1', moid: 'host-1', name: 'h1' })
  })
  it('複数表示・全て非表示・vCenter 全て・host 以外・single モードは null', () => {
    const three = { mode: 'host' as const, metricSeries: series(3) }
    expect(pickBaselineTarget(base({ chartModel: three }))).toBeNull()
    expect(pickBaselineTarget(base({ hiddenSeriesDataKeys: new Set(['m_h0']) }))).toBeNull()
    expect(pickBaselineTarget(base({ vcenterId: '' }))).toBeNull()
    expect(pickBaselineTarget(base({ metricKey: 'datastore.used_pct' }))).toBeNull()
    expect(pickBaselineTarget(base({ chartModel: { mode: 'single', metricSeries: series(1) } }))).toBeNull()
  })
})

describe('needsSingleSeriesForBaseline', () => {
  it('host.* で vCenter 指定かつ複数表示のときだけ真', () => {
    const three = { mode: 'host' as const, metricSeries: series(3) }
    expect(needsSingleSeriesForBaseline(base({ chartModel: three }))).toBe(true)
    expect(needsSingleSeriesForBaseline(base())).toBe(false)
    expect(needsSingleSeriesForBaseline(base({ chartModel: three, vcenterId: '' }))).toBe(false)
    expect(needsSingleSeriesForBaseline(base({ chartModel: three, metricKey: 'datastore.x' }))).toBe(false)
  })
})

describe('resolveBaselineRange', () => {
  it('range モードはそのまま返し、31 日超・逆順は null', () => {
    expect(resolveBaselineRange({ mode: 'range', from: '2026-01-01T00:00:00Z', to: '2026-01-02T00:00:00Z' }, [])).toEqual({
      from: '2026-01-01T00:00:00Z',
      to: '2026-01-02T00:00:00Z',
    })
    expect(resolveBaselineRange({ mode: 'range', from: '2026-01-01T00:00:00Z', to: '2026-02-05T00:00:00Z' }, [])).toBeNull()
    expect(resolveBaselineRange({ mode: 'range', from: '2026-01-02T00:00:00Z', to: '2026-01-01T00:00:00Z' }, [])).toBeNull()
  })
  it('none モードは読み込んだ点の最小〜最大、点が 1 つ以下なら null', () => {
    const p = (t: string) => ({ sampled_at: t }) as never
    expect(
      resolveBaselineRange({ mode: 'none' }, [p('2026-01-01T03:00:00Z'), p('2026-01-01T01:00:00Z'), p('2026-01-01T02:00:00Z')]),
    ).toEqual({ from: '2026-01-01T01:00:00.000Z', to: '2026-01-01T03:00:00.000Z' })
    expect(resolveBaselineRange({ mode: 'none' }, [p('2026-01-01T01:00:00Z')])).toBeNull()
    expect(resolveBaselineRange({ mode: 'none' }, [])).toBeNull()
    expect(resolveBaselineRange({ mode: 'invalid', message: 'x' }, [])).toBeNull()
  })
})

describe('mergeBaselineIntoRows', () => {
  const h = (iso: string) => Date.parse(iso)
  const pt = (hour: string, low: number, high: number) => ({
    hour_start: hour,
    low,
    median: (low + high) / 2,
    high,
    weeks: 4,
  })
  const range = { fromMs: h('2026-01-01T00:30:00Z'), toMs: h('2026-01-01T05:00:00Z') }

  it('時間帯内の行に帯を付け、帯だけの行と終端の行を足してソートする（入力は不変）', () => {
    const rows: MetricChartRowHost[] = [
      { tMs: h('2026-01-01T01:10:00Z'), evCount: 0, m_a: 5 },
      { tMs: h('2026-01-01T04:10:00Z'), evCount: 0, m_a: 6 },
    ]
    const snapshot = JSON.stringify(rows)
    const out = mergeBaselineIntoRows(
      rows,
      [pt('2026-01-01T00:00:00Z', 1, 3), pt('2026-01-01T01:00:00Z', 2, 4), pt('2026-01-01T02:00:00Z', 3, 5)],
      range,
      h('2026-01-02T00:00:00Z'),
    )
    expect(JSON.stringify(rows)).toBe(snapshot)
    expect(out.map((r) => r.tMs)).toEqual([
      h('2026-01-01T00:30:00Z'), // 帯の開始を期間の開始に切り詰め
      h('2026-01-01T01:00:00Z'),
      h('2026-01-01T01:10:00Z'),
      h('2026-01-01T02:00:00Z'),
      h('2026-01-01T03:00:00Z'), // 最後の帯の終わり
      h('2026-01-01T04:10:00Z'),
    ])
    expect(out[0].baselineBand).toEqual([1, 3])
    expect(out[2]).toMatchObject({ m_a: 5, baselineBand: [2, 4], baselineMedian: 3 })
    expect(out[4]).toMatchObject({ baselineBand: [3, 5], baselineMedian: 4 })
    expect(out[5].baselineBand).toBeUndefined()
  })

  it('終端は期間の終わりと現在時刻のどちらか早い方に切り詰める', () => {
    const out = mergeBaselineIntoRows([], [pt('2026-01-01T04:00:00Z', 1, 2)], range, h('2026-01-01T04:20:00Z'))
    expect(out.map((r) => r.tMs)).toEqual([h('2026-01-01T04:00:00Z'), h('2026-01-01T04:20:00Z')])
    const out2 = mergeBaselineIntoRows([], [pt('2026-01-01T04:00:00Z', 1, 2)], range, h('2026-01-03T00:00:00Z'))
    expect(out2.at(-1)!.tMs).toBe(h('2026-01-01T05:00:00Z'))
  })

  it('30 分ずれたタイムゾーンの時間帯でも、その 1 時間の行に帯を付ける。帯だけの行は件数を持たない', () => {
    const rows: MetricChartRowHost[] = [
      { tMs: h('2026-01-01T01:20:00Z'), evCount: 2, m_a: 5 }, // 00:30〜01:30 の帯
      { tMs: h('2026-01-01T01:40:00Z'), evCount: 1, m_a: 6 }, // 01:30〜02:30 の帯
    ]
    const out = mergeBaselineIntoRows(
      rows, [pt('2026-01-01T00:30:00Z', 1, 3), pt('2026-01-01T01:30:00Z', 7, 9)], range, h('2026-01-02T00:00:00Z'),
    )
    expect(out.find((r) => r.tMs === h('2026-01-01T01:20:00Z'))?.baselineBand).toEqual([1, 3])
    expect(out.find((r) => r.tMs === h('2026-01-01T01:40:00Z'))?.baselineBand).toEqual([7, 9])
    expect(out.find((r) => r.tMs === h('2026-01-01T01:30:00Z'))?.evCount).toBeNull()
  })

  it('使える週が足りず抜けた時間帯には、前の帯を延ばさない', () => {
    const out = mergeBaselineIntoRows(
      [], [pt('2026-01-01T01:00:00Z', 1, 2), pt('2026-01-01T03:00:00Z', 5, 6)], range, h('2026-01-02T00:00:00Z'),
    )
    expect(out.map((r) => [r.tMs, r.baselineBand ?? null])).toEqual([
      [h('2026-01-01T01:00:00Z'), [1, 2]],
      [h('2026-01-01T02:00:00Z'), [1, 2]], // 01:00 の帯の終わり
      [h('2026-01-01T02:00:00Z') + 1, null], // 切れ目
      [h('2026-01-01T03:00:00Z'), [5, 6]],
      [h('2026-01-01T04:00:00Z'), [5, 6]],
    ])
  })

  it('抜けた時間帯の先頭に生データの行があれば、その行には帯を付けず 1 ms 前で帯を終える', () => {
    const rows: MetricChartRowHost[] = [{ tMs: h('2026-01-01T02:00:00Z'), evCount: 0, m_a: 9 }]
    const out = mergeBaselineIntoRows(
      rows, [pt('2026-01-01T01:00:00Z', 1, 2), pt('2026-01-01T03:00:00Z', 5, 6)], range, h('2026-01-02T00:00:00Z'),
    )
    expect(out.find((r) => r.tMs === h('2026-01-01T02:00:00Z'))?.baselineBand).toBeUndefined()
    expect(out.find((r) => r.tMs === h('2026-01-01T02:00:00Z') - 1)?.baselineBand).toEqual([1, 2])
  })

  it('期間より前に終わる時間帯の帯（前の応答の残り）では行を足さない', () => {
    const out = mergeBaselineIntoRows(
      [], [pt('2025-12-31T22:00:00Z', 1, 2), pt('2026-01-01T00:00:00Z', 3, 4), pt('2026-01-01T01:00:00Z', 5, 6)],
      range, h('2026-01-02T00:00:00Z'),
    )
    expect(Math.min(...out.map((r) => r.tMs))).toBe(range.fromMs)
    expect(out.map((r) => r.tMs)).toEqual([range.fromMs, h('2026-01-01T01:00:00Z'), h('2026-01-01T02:00:00Z')])
  })

  it('今より先の時間帯の帯は描かない', () => {
    const out = mergeBaselineIntoRows(
      [], [pt('2026-01-01T02:00:00Z', 1, 2), pt('2026-01-01T03:00:00Z', 3, 4), pt('2026-01-01T04:00:00Z', 5, 6)],
      range, h('2026-01-01T02:30:00Z'),
    )
    expect(out.map((r) => r.tMs)).toEqual([h('2026-01-01T02:00:00Z'), h('2026-01-01T02:30:00Z')])
    expect(out.every((r) => r.baselineBand?.[0] === 1)).toBe(true)
  })

  it('帯が空なら行のコピーだけを返す', () => {
    const rows: MetricChartRowHost[] = [{ tMs: 1, evCount: 0 }]
    const out = mergeBaselineIntoRows(rows, [], range)
    expect(out).toEqual(rows)
    expect(out[0]).not.toBe(rows[0])
  })
})
