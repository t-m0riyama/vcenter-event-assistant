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

export type BaselineTarget = { vcenterId: string; moid: string; /** 凡例の対象名 */ name?: string }

/** 最後に 1 系列だけ表示した対象（vCenter と指標ごと）。生データの無い期間で帯を出すのに使う。 */
export type RememberedBaselineTarget = { metricKey: string; target: BaselineTarget }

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
  const { vcenterId, moid, legendName } = visible[0]
  if (!vcenterId || !moid) return null
  return { vcenterId, moid, name: legendName }
}

/**
 * 覚えておく対象を更新する。1 系列だけ表示していればそれを覚え、系列があるのに選ばれていなければ忘れる
 * （複数の系列を見たあとで古い期間へ移ったときに、前に選んだ別の対象の帯を出さない）。系列が無ければそのまま。
 * 変わらないときは同じオブジェクトを返す。
 */
export function nextRememberedBaselineTarget(
  remembered: RememberedBaselineTarget | null,
  picked: BaselineTarget | null,
  metricKey: string,
  hasSeries: boolean,
): RememberedBaselineTarget | null {
  if (picked) {
    const same = remembered?.metricKey === metricKey && remembered.target.vcenterId === picked.vcenterId &&
      remembered.target.moid === picked.moid && remembered.target.name === picked.name
    return same ? remembered : { metricKey, target: picked }
  }
  return hasSeries ? null : remembered
}

/**
 * 期間が生データの保持より古く系列が 1 つも無いときは、同じ vCenter・指標で最後に 1 系列だけ表示した対象の帯を出す。
 * 系列があるとき（どれを表示するかは利用者が選べる）は使わない。
 */
export function fallbackBaselineTarget(
  input: TargetInput,
  remembered: RememberedBaselineTarget | null,
): BaselineTarget | null {
  if (!isHostBandContext(input) || input.chartModel.metricSeries.length > 0 || !remembered) return null
  if (remembered.metricKey !== input.metricKey || remembered.target.vcenterId !== input.vcenterId) return null
  return remembered.target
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
  // 期間が進んだ直後は前の応答の帯が残っているので、今の期間と重なる時間帯だけを使う（軸を前の期間へ広げない）。
  const shown = bands.filter(({ start }) => start + HOUR_MS > range.fromMs && Math.max(start, range.fromMs) < limit)
  for (const { start } of shown) {
    const t = Math.max(start, range.fromMs)
    if (!out.has(t)) out.set(t, withBand(t, { tMs: t, evCount: null }))
  }
  // 帯の続く区間の終わりごとに、その時間帯の終わりの行を足す。次の帯が離れていれば（使える週が足りない
  // 時間帯を挟むとき）、直後に帯の無い行を置いて、前の帯が空いた時間帯へ延びないようにする。
  shown.forEach(({ start, band }, i) => {
    const next = shown[i + 1]
    if (next && next.start === start + HOUR_MS) return
    const closeT = Math.min(start + HOUR_MS, limit)
    // ちょうど次の正時に生データの行があれば、その行（次の時間帯）には帯を付けず、1 ms 前に終わりの行を置く。
    const endT = out.has(closeT) && closeT > start ? closeT - 1 : closeT
    out.set(endT, { ...(out.get(endT) ?? { tMs: endT, evCount: null }), baselineBand: [band.low, band.high], baselineMedian: band.median })
    if (next && !out.has(closeT + 1)) out.set(closeT + 1, { tMs: closeT + 1, evCount: null, baselineBand: null, baselineMedian: null })
  })
  return [...out.values()].sort((a, b) => a.tMs - b.tMs)
}
