import type { MetricsGraphRangeResolve } from '../datetime/graphRange'
import { parseApiUtcInstantMs } from '../datetime/formatIsoInTimeZone'
import type { MetricBaselinePoint } from '../api/schemas/metrics'
import type {
  BuildMetricsChartModelResult,
  MetricChartRowHost,
  MetricChartSeriesLine,
} from './buildMetricsChartModel'
import type { MetricPoint } from './normalizeMetricSeriesResponse'

const HOUR_MS = 3_600_000
/** API が受け付ける最大の期間。 */
export const BASELINE_MAX_SPAN_MS = 31 * 86_400_000

export type BaselineTarget = { vcenterId: string; moid: string }

type TargetInput = {
  chartModel: Pick<BuildMetricsChartModelResult, 'mode'> & { metricSeries: MetricChartSeriesLine[] }
  metricKey: string
  vcenterId: string
  hiddenSeriesDataKeys: ReadonlySet<string>
}

function visibleSeries(input: TargetInput): MetricChartSeriesLine[] {
  return input.chartModel.metricSeries.filter((s) => !input.hiddenSeriesDataKeys.has(s.dataKey))
}

function isHostBandContext(input: TargetInput): boolean {
  return (
    input.chartModel.mode === 'host' &&
    input.metricKey.trim().startsWith('host.') &&
    input.vcenterId.trim() !== ''
  )
}

/** 平常の帯を出す対象。host.* ・vCenter 単独・表示中の系列がちょうど 1 つのときだけ返す。 */
export function pickBaselineTarget(input: TargetInput): BaselineTarget | null {
  if (!isHostBandContext(input)) return null
  const visible = visibleSeries(input)
  if (visible.length !== 1) return null
  const { vcenterId, moid } = visible[0]
  if (!vcenterId || !moid) return null
  return { vcenterId, moid }
}

/** 帯は出せるが、表示中の系列が複数あるため出ていない状況か（案内文用）。 */
export function needsSingleSeriesForBaseline(input: TargetInput): boolean {
  return isHostBandContext(input) && visibleSeries(input).length > 1
}

export type BaselineRange = { from: string; to: string }

/** 帯の取得期間。期間指定なしのときは読み込んだ点の最小〜最大。取得できないときは null。 */
export function resolveBaselineRange(
  graphRange: MetricsGraphRangeResolve,
  points: readonly MetricPoint[],
): BaselineRange | null {
  let fromMs: number
  let toMs: number
  let range: BaselineRange
  if (graphRange.mode === 'range') {
    fromMs = parseApiUtcInstantMs(graphRange.from)
    toMs = parseApiUtcInstantMs(graphRange.to)
    range = { from: graphRange.from, to: graphRange.to }
  } else if (graphRange.mode === 'none') {
    fromMs = Infinity
    toMs = -Infinity
    for (const p of points) {
      const t = parseApiUtcInstantMs(String(p.sampled_at))
      if (!Number.isFinite(t)) continue
      if (t < fromMs) fromMs = t
      if (t > toMs) toMs = t
    }
    if (!Number.isFinite(fromMs) || !Number.isFinite(toMs)) return null
    range = { from: new Date(fromMs).toISOString(), to: new Date(toMs).toISOString() }
  } else {
    return null
  }
  if (!Number.isFinite(fromMs) || !Number.isFinite(toMs)) return null
  if (fromMs >= toMs || toMs - fromMs > BASELINE_MAX_SPAN_MS) return null
  return range
}

/**
 * 行に平常の帯を重ねる。入力は変更しない。
 * 生データのない時間帯でも帯が出るよう、各帯の開始時刻と最後の帯の終わりに行を足す。
 */
export function mergeBaselineIntoRows(
  rows: readonly MetricChartRowHost[],
  bandPoints: readonly MetricBaselinePoint[],
  range: { fromMs: number; toMs: number },
  nowMs: number = Date.now(),
): MetricChartRowHost[] {
  // 時間帯の始まりは表示のタイムゾーンの正時（30 分ずれた地域もある）なので、UTC の正時に丸めずに探す。
  const bands = bandPoints
    .map((b) => ({ start: parseApiUtcInstantMs(b.hour_start), band: b }))
    .filter((b) => Number.isFinite(b.start))
    .sort((a, b) => a.start - b.start)
  if (bands.length === 0) return rows.map((r) => ({ ...r }))
  const bandAt = (tMs: number): MetricBaselinePoint | undefined => {
    let lo = 0
    let hi = bands.length - 1
    let found = -1
    while (lo <= hi) {
      const mid = (lo + hi) >> 1
      if (bands[mid].start <= tMs) { found = mid; lo = mid + 1 } else hi = mid - 1
    }
    return found >= 0 && tMs < bands[found].start + HOUR_MS ? bands[found].band : undefined
  }
  const withBand = (tMs: number, base: MetricChartRowHost): MetricChartRowHost => {
    const b = bandAt(tMs)
    return b ? { ...base, baselineBand: [b.low, b.high], baselineMedian: b.median } : base
  }
  const out = new Map<number, MetricChartRowHost>()
  for (const r of rows) out.set(r.tMs, withBand(r.tMs, { ...r }))
  // 帯だけの行はイベント件数を持たない（null。件数の線は前後の行をつなぐ）。
  // API は期間の終わりまでの帯を返すので、今より先の帯は描かない。
  const limit = Math.min(range.toMs, nowMs)
  const shown = bands.filter(({ start }) => Math.max(start, range.fromMs) < limit)
  for (const { start } of shown) {
    const t = Math.max(start, range.fromMs)
    if (!out.has(t)) out.set(t, withBand(t, { tMs: t, evCount: null }))
  }
  const lastShown = shown.at(-1)
  if (lastShown) {
    const { start: last, band: lastBand } = lastShown
    const closeT = Math.min(last + HOUR_MS, limit)
    if (!out.has(closeT)) {
      out.set(closeT, { tMs: closeT, evCount: null, baselineBand: [lastBand.low, lastBand.high], baselineMedian: lastBand.median })
    }
  }
  return [...out.values()].sort((a, b) => a.tMs - b.tMs)
}
