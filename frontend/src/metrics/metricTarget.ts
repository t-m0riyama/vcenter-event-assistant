import type { BuildMetricsChartModelResult } from './buildMetricsChartModel'
import type { MetricPoint } from './normalizeMetricSeriesResponse'

/**
 * グラフで対象を 1 つに絞れる種類（Issue #548）。
 *
 * `GET /api/metrics` の `entity_moid` はどの指標でも効くが、画面で選べるのは受け入れ条件の VM とホストだけにする。
 * データストアなどは、タイムラインの条件を写す規則（Issue #549）と一緒に広げる必要があるため、まだ選べない。
 * 種類は指標のキーの頭（`vm.`・`host.`）で決め、対象は同じ種類の指標と組で使う（種類の違う指標へ替えたら外す）。
 */
export type MetricTargetKind = 'vm' | 'host'

/** 選んでいる対象。`kind` は選んだときの指標の種類（同じ種類の指標の間でだけ保つ）。 */
export type MetricTarget = { readonly moid: string; readonly name: string; readonly kind: MetricTargetKind }

/** 対象の欄の候補。`name` が同じ候補は moid で見分ける。 */
export type MetricTargetOption = { readonly moid: string; readonly name: string }

/**
 * 対象の欄の状態。
 * - `needs-vcenter`: vCenter が「すべて」（moid は vCenter の中でだけ一意なので選ばせない）。
 * - `unsupported-metric`: 今の指標が VM・ホストの指標ではない。
 * - `ready`: 選べる。
 */
export type MetricTargetChoice = {
  readonly status: 'needs-vcenter' | 'unsupported-metric' | 'ready'
  readonly options: readonly MetricTargetOption[]
  /** 候補を作った点が表示の上限で切れていた（候補は一部だけ）。 */
  readonly partial?: boolean
}

/** 指標のキーから、絞れる対象の種類。絞れない指標は null。 */
export function metricTargetKind(metricKey: string): MetricTargetKind | null {
  const key = metricKey.trim()
  if (key.startsWith('vm.')) return 'vm'
  if (key.startsWith('host.')) return 'host'
  return null
}

/**
 * moid から対象の種類を推す（タイムラインの対象を写すとき）。フロントエンドに種類の情報が無いので、
 * vSphere の moid の形（`vm-`・`host-`）で見る。
 */
export function moidTargetKind(moid: string | null | undefined): MetricTargetKind | null {
  if (!moid) return null
  if (moid.startsWith('vm-')) return 'vm'
  if (moid.startsWith('host-')) return 'host'
  return null
}

/**
 * 読み込んだ点から、対象の候補を名前の順（同じ名前は moid の順）に重ねずに作る。今の vCenter・指標の点だけを数える
 * （取り直しの途中に残った前の応答を混ぜない）。当てはまる点が無ければ null（呼び出し側は前の候補を残す）。
 * 点は件数の上限（期間を指定すると 10000、指定しないと 500）で切れることがあり、そのときは候補も欠けうる。
 */
export function targetCandidatesFromPoints(
  points: readonly MetricPoint[],
  { vcenterId, metricKey }: { vcenterId: string; metricKey: string },
): MetricTargetOption[] | null {
  const byMoid = new Map<string, string>()
  for (const p of points) {
    if (p.metric_key !== metricKey || p.vcenter_id !== vcenterId || !p.entity_moid) continue
    if (!byMoid.has(p.entity_moid)) byMoid.set(p.entity_moid, p.entity_name.trim() || p.entity_moid)
  }
  if (byMoid.size === 0) return null
  return [...byMoid].map(([moid, name]) => ({ moid, name }))
    .sort((a, b) => a.name.localeCompare(b.name) || a.moid.localeCompare(b.moid))
}

/** 表示している系列の最大の点。`seriesName` は凡例の対象名（1 系列の指標では空）。 */
export type ChartPeak = { readonly tMs: number; readonly value: number; readonly seriesName: string }

/** グラフを押したときの状態のうち、時刻を出すのに使う項目（Recharts の `MouseHandlerDataParam` の一部）。 */
export type ChartClickState = {
  readonly activeLabel?: unknown
  readonly activeTooltipIndex?: unknown
  readonly isTooltipActive?: boolean
}

type Point = { readonly x: number; readonly y: number }
type Rect = Point & { readonly width: number; readonly height: number }

/**
 * グラフを押した位置から、選ぶ時刻（ミリ秒）を出す（Issue #548）。選ばないときは null。
 * - 押した位置 `pointer` が描画域 `plotArea`（どちらもグラフの左上からの座標）の外なら選ばない。Recharts 3.8 は、
 *   描画域の左（Y 軸の文字・左の余白）にいるときも最初の点を有効（`isTooltipActive: true`・番号 0）と返すため
 *   （Chromium で確かめた）。
 * - 凡例・上下の余白などで Recharts が何も指していないとき（`isTooltipActive` が false、`activeTooltipIndex` が
 *   null）は選ばない。`Number(null)` は 0 なので、そのまま使うと最初の行を選んでしまう。
 * - 平常の帯だけの行（表示している系列 `valueKeys` の値が無い行）は選ばない。
 */
export function pickedMsFromChartClick(
  state: ChartClickState,
  rows: readonly { readonly tMs: number }[],
  valueKeys: readonly string[],
  where?: { readonly pointer: Point; readonly plotArea: Rect },
): number | null {
  if (state.isTooltipActive === false) return null
  if (where) {
    const { pointer: p, plotArea: a } = where
    if (p.x < a.x || p.x > a.x + a.width || p.y < a.y || p.y > a.y + a.height) return null
  }
  const hasValue = (row: { readonly tMs: number }) =>
    valueKeys.some((key) => {
      const value = (row as Record<string, unknown>)[key]
      return typeof value === 'number' && Number.isFinite(value)
    })
  const label = state.activeLabel
  const labelMs = typeof label === 'number' || (typeof label === 'string' && label.trim() !== '') ? Number(label) : NaN
  if (Number.isFinite(labelMs)) {
    const row = rows.find((r) => r.tMs === labelMs)
    if (row) return hasValue(row) ? labelMs : null
    if (valueKeys.length === 0) return null
    return labelMs
  }
  const rawIndex = state.activeTooltipIndex
  if (rawIndex === null || rawIndex === undefined || rawIndex === '') return null
  const index = Number(rawIndex)
  if (!Number.isInteger(index)) return null
  const row = rows[index]
  return row && hasValue(row) ? row.tMs : null
}

/** 凡例で隠していない系列の中で最大の値の点（同じ値なら早い時刻）。点が無ければ null。 */
export function chartPeak(model: BuildMetricsChartModelResult, hidden: ReadonlySet<string>): ChartPeak | null {
  let best: ChartPeak | null = null
  const visible = model.metricSeries.filter((s) => !hidden.has(s.dataKey))
  for (const row of model.rows) {
    for (const series of visible) {
      const value = (row as Record<string, unknown>)[series.dataKey]
      if (typeof value !== 'number' || !Number.isFinite(value)) continue
      if (best === null || value > best.value || (value === best.value && row.tMs < best.tMs)) {
        best = { tMs: row.tMs, value, seriesName: series.legendName }
      }
    }
  }
  return best
}
