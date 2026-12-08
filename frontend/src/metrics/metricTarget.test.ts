import { describe, expect, it } from 'vitest'
import { buildMetricsChartModel } from './buildMetricsChartModel'
import type { MetricPoint } from './normalizeMetricSeriesResponse'
import { chartPeak, metricTargetKind, moidTargetKind, pickedMsFromChartClick, targetCandidatesFromPoints } from './metricTarget'

const VC = '00000000-0000-4000-8000-000000000001'
const point = (over: Partial<MetricPoint>): MetricPoint => ({
  sampled_at: '2026-12-08T01:00:00Z', value: 1, entity_name: 'esx-01', entity_moid: 'host-1',
  metric_key: 'host.cpu.usage_pct', vcenter_id: VC, ...over,
})

describe('グラフの対象の種類（Issue #548）', () => {
  it('対象を選べるのは VM とホストの指標だけ。データストアやほかの指標は選べない', () => {
    expect(metricTargetKind('vm.cpu.ready_pct')).toBe('vm')
    expect(metricTargetKind('host.cpu.usage_pct')).toBe('host')
    expect(metricTargetKind('datastore.space.used_pct')).toBeNull()
    expect(metricTargetKind('plugin.custom.value')).toBeNull()
    expect(metricTargetKind('')).toBeNull()
  })

  it('moid の形（vSphere の vm- と host-）で、タイムラインの対象の種類を見分ける', () => {
    expect(moidTargetKind('vm-42')).toBe('vm')
    expect(moidTargetKind('host-1')).toBe('host')
    expect(moidTargetKind('datastore-1')).toBeNull()
    expect(moidTargetKind('domain-c7')).toBeNull()
    expect(moidTargetKind(null)).toBeNull()
  })
})

describe('対象の候補', () => {
  it('今の vCenter・指標の点から、対象を名前の順に重ねずに出す', () => {
    const points = [
      point({ entity_moid: 'host-2', entity_name: 'esx-02' }),
      point({}),
      point({ sampled_at: '2026-12-08T01:05:00Z' }),
      // 別の指標・別の vCenter の点（取り直しの途中に残った応答）は数えない
      point({ entity_moid: 'host-9', entity_name: 'other-metric', metric_key: 'host.mem.usage_pct' }),
      point({ entity_moid: 'host-8', entity_name: 'other-vc', vcenter_id: 'x' }),
    ]
    expect(targetCandidatesFromPoints(points, { vcenterId: VC, metricKey: 'host.cpu.usage_pct' })).toEqual([
      { moid: 'host-1', name: 'esx-01' },
      { moid: 'host-2', name: 'esx-02' },
    ])
  })

  it('当てはまる点が無ければ null（前の候補を残す）。名前が空なら moid を名前にする', () => {
    expect(targetCandidatesFromPoints([point({ metric_key: 'x' })], { vcenterId: VC, metricKey: 'host.cpu.usage_pct' })).toBeNull()
    expect(targetCandidatesFromPoints([point({ entity_name: '' })], { vcenterId: VC, metricKey: 'host.cpu.usage_pct' }))
      .toEqual([{ moid: 'host-1', name: 'host-1' }])
  })
})

describe('最大値の時刻', () => {
  const at = (minute: number) => `2026-12-08T01:${String(minute).padStart(2, '0')}:00Z`

  it('表示している系列の中で最大の値の時刻と系列の名前を返す。凡例で隠した系列は数えない', () => {
    const points = [
      point({ sampled_at: at(0), value: 10 }),
      point({ sampled_at: at(5), value: 70 }),
      point({ sampled_at: at(0), value: 90, entity_moid: 'host-2', entity_name: 'esx-02' }),
      point({ sampled_at: at(5), value: 20, entity_moid: 'host-2', entity_name: 'esx-02' }),
    ]
    const model = buildMetricsChartModel('host.cpu.usage_pct', points, 300, false, new Map(), new Map(), false)
    expect(chartPeak(model, new Set())).toEqual({ tMs: Date.parse(at(0)), value: 90, seriesName: 'esx-02' })
    const hidden = model.metricSeries.find((s) => s.legendName.includes('esx-02'))!.dataKey
    expect(chartPeak(model, new Set([hidden]))).toEqual({ tMs: Date.parse(at(5)), value: 70, seriesName: 'esx-01' })
  })

  it('同じ最大値が複数あれば最初の時刻。系列がすべて隠れているか点が無ければ null', () => {
    const points = [point({ sampled_at: at(0), value: 5 }), point({ sampled_at: at(5), value: 5 })]
    const model = buildMetricsChartModel('host.cpu.usage_pct', points, 300, false, new Map(), new Map(), false)
    expect(chartPeak(model, new Set())?.tMs).toBe(Date.parse(at(0)))
    expect(chartPeak(model, new Set(model.metricSeries.map((s) => s.dataKey)))).toBeNull()
    const empty = buildMetricsChartModel('host.cpu.usage_pct', [], 300, false, new Map(), new Map(), false)
    expect(chartPeak(empty, new Set())).toBeNull()
  })
})

describe('グラフを押した位置から時刻を出す（Issue #548）', () => {
  // 行 1 は平常の帯だけの行（系列の値が無い）
  const rows = [
    { tMs: 1_000, 'host-1': 5 },
    { tMs: 2_000, baselineBand: [1, 2], baselineMedian: 1.5 },
    { tMs: 3_000, 'host-1': 7 },
  ]
  const keys = ['host-1']

  it('凡例や余白・軸のラベルを押したとき（描画域の外）は時刻を選ばない', () => {
    expect(pickedMsFromChartClick({ activeLabel: undefined, activeTooltipIndex: null }, rows, keys)).toBeNull()
    expect(pickedMsFromChartClick({ activeLabel: undefined, activeTooltipIndex: undefined }, rows, keys)).toBeNull()
    expect(pickedMsFromChartClick({ activeLabel: '3000', activeTooltipIndex: 2, isTooltipActive: false }, rows, keys)).toBeNull()
  })

  it('押した点の時刻（activeLabel）を使う', () => {
    expect(pickedMsFromChartClick({ activeLabel: '1733620000000' }, rows, keys)).toBe(1733620000000)
    expect(pickedMsFromChartClick({ activeLabel: 3000, activeTooltipIndex: 2, isTooltipActive: true }, rows, keys)).toBe(3000)
  })

  it('activeLabel が読めなければ、行の番号から時刻を引く', () => {
    expect(pickedMsFromChartClick({ activeLabel: undefined, activeTooltipIndex: '2' }, rows, keys)).toBe(3000)
    expect(pickedMsFromChartClick({ activeLabel: '', activeTooltipIndex: 0 }, rows, keys)).toBe(1000)
    expect(pickedMsFromChartClick({ activeLabel: undefined, activeTooltipIndex: 9 }, rows, keys)).toBeNull()
  })

  it('平常の帯だけの行（表示している系列の値が無い行）は選ばない', () => {
    expect(pickedMsFromChartClick({ activeLabel: undefined, activeTooltipIndex: 1 }, rows, keys)).toBeNull()
    expect(pickedMsFromChartClick({ activeLabel: '2000', activeTooltipIndex: 1 }, rows, keys)).toBeNull()
    // 表示している系列が無ければ、どの行も選ばない
    expect(pickedMsFromChartClick({ activeLabel: '3000', activeTooltipIndex: 2 }, rows, [])).toBeNull()
  })

  it('押した位置が描画域（プロットの枠）の外なら選ばない。Recharts は左の軸の文字の上でも最初の点を有効と返す', () => {
    // Chromium で確かめた、Y 軸の文字の上を押したときの Recharts の状態
    const leftOfPlot = { activeLabel: 1000, activeTooltipIndex: '0', isTooltipActive: true }
    const plotArea = { x: 125, y: 74, width: 889, height: 218 }
    expect(pickedMsFromChartClick(leftOfPlot, rows, keys, { pointer: { x: 5, y: 180 }, plotArea })).toBeNull()
    expect(pickedMsFromChartClick(leftOfPlot, rows, keys, { pointer: { x: 3, y: 3 }, plotArea })).toBeNull()
    expect(pickedMsFromChartClick(leftOfPlot, rows, keys, { pointer: { x: 500, y: 310 }, plotArea })).toBeNull()
    // 枠の中（端を含む）なら選ぶ
    expect(pickedMsFromChartClick(leftOfPlot, rows, keys, { pointer: { x: 125, y: 180 }, plotArea })).toBe(1000)
    expect(pickedMsFromChartClick(leftOfPlot, rows, keys, { pointer: { x: 600, y: 74 }, plotArea })).toBe(1000)
  })
})
