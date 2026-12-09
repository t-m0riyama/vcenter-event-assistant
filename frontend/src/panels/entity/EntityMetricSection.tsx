import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Area, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'

import { getEntityMetricSeries, getMetricBaseline, getMetricCatalog } from '../../api/entities'
import type { MetricBaselineResponse, MetricCatalogResponse } from '../../api/schemas/metrics'
import { ListState } from '../../components/ListState'
import { formatChartAxisTick, formatChartTooltipLabel, formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useListLoad } from '../../hooks/useListLoad'
import type { MetricChartRowHost } from '../../metrics/buildMetricsChartModel'
import { formatChartTooltipNumber, formatChartYAxisTick } from '../../metrics/export/chartYAxisFormat'
import { MetricsChartErrorBoundary } from '../../metrics/MetricsChartErrorBoundary'
import { mergeBaselineIntoRows } from '../../metrics/metricBaselineBand'
import type { MetricSeriesResponse } from '../../metrics/normalizeMetricSeriesResponse'
import { useChartThemeColors } from '../../theme/useChartThemeColors'
import {
  CATALOG_ENTITY_TYPES,
  ENTITY_METRIC_DEFAULTS,
  metricSeriesLimit,
  NO_METRICS_IN_CATALOG,
  rememberedNotAggregated,
  SHORTEST_SAMPLE_INTERVAL_SECONDS,
  VM_METRICS_NOTE,
  type MetricDefault,
} from './entityMetrics'
import type { EntitySectionProps } from './entitySections'

type BandResult =
  | { kind: 'band'; data: MetricBaselineResponse }
  | { kind: 'not_aggregated' }
  | { kind: 'failed' }
  | { kind: 'none' }

type ChartResult = { series: MetricSeriesResponse; band: BandResult }

function bandNote(band: BandResult): string | null {
  switch (band.kind) {
    case 'none':
      return null
    case 'failed':
      return '平常の帯を読み込めませんでした。'
    case 'not_aggregated':
      return 'この指標は、平常の帯を集計していません。'
    case 'band':
      if (!band.data.enabled) return '平常の帯は、設定で無効になっています。'
      if (!band.data.aggregated && band.data.points.length === 0) return 'この指標は、平常の帯を集計していません。'
      if (band.data.points.length === 0) return '平常の帯は、記録が数週たまってから出ます。'
      return `灰色の帯は平常の範囲（直近 ${band.data.weeks} 週）です。`
  }
}

/**
 * 値の行。間隔の 2.5 倍より開いたところに値の無い行を置き、線を切る（値が無いことを 0 や直線で描かない）。
 */
function seriesRows(series: MetricSeriesResponse, intervalSeconds: number): MetricChartRowHost[] {
  const gapMs = intervalSeconds * 1000 * 2.5
  const points = series.points
    .map((p) => ({ tMs: parseApiUtcInstantMs(p.sampled_at), v: p.value }))
    .filter((p) => Number.isFinite(p.tMs))
    .sort((a, b) => a.tMs - b.tMs)
  const rows: MetricChartRowHost[] = []
  points.forEach((p, i) => {
    const prev = points[i - 1]
    if (prev && p.tMs - prev.tMs > gapMs) rows.push({ tMs: prev.tMs + intervalSeconds * 1000, evCount: null, v: null })
    rows.push({ tMs: p.tMs, evCount: null, v: p.v })
  })
  return rows
}

function latestSummary(series: MetricSeriesResponse, metricKey: string, unit: string, timeZone: string): string | null {
  if (series.points.length === 0) return null
  let latest = series.points[0]
  let max = series.points[0].value
  for (const p of series.points) {
    if (parseApiUtcInstantMs(p.sampled_at) >= parseApiUtcInstantMs(latest.sampled_at)) latest = p
    if (p.value > max) max = p.value
  }
  const value = (v: number) => `${formatChartTooltipNumber(v, { metricKey })}${unit === 'バイト' ? '' : ` ${unit}`}`
  return `最新 ${value(latest.value)}（${formatIsoInTimeZone(latest.sampled_at, timeZone, { omitSeconds: true })}）・期間の最大 ${value(max)}`
}

const UNIT_PATTERN = /（([^）]+)）$/

type ChartProps = Pick<EntitySectionProps, 'vcenterId' | 'moid' | 'active' | 'period' | 'refreshRevision'> & {
  readonly metric: MetricDefault
  readonly intervalSeconds: number | null
}

function EntityMetricChart({ vcenterId, moid, active, period, refreshRevision, metric, intervalSeconds }: ChartProps) {
  const { timeZone } = useTimeZone()
  const colors = useChartThemeColors()
  const titleId = useId()
  const noteId = useId()
  const unit = UNIT_PATTERN.exec(metric.title)?.[1] ?? ''
  // 条件の鍵は対象と指標だけにする。期間はパネルが進めるので、進んだら表示を残したまま取り直す（下の effect）
  const key = JSON.stringify([vcenterId, moid, metric.key])
  const [state, setState] = useState<{ key: string; data: ChartResult; period: { from: string; to: string } } | null>(null)
  const list = useListLoad<ChartResult>(
    active
      ? {
          key,
          fetch: async (signal) => {
            const query = { vcenter_id: vcenterId, entity_moid: moid, metric_key: metric.key, from: period.from, to: period.to }
            const readBand = metric.band && !rememberedNotAggregated.has(metric.key)
            const [series, band] = await Promise.all([
              getEntityMetricSeries({ ...query, limit: metricSeriesLimit(period, intervalSeconds) }, signal),
              // 帯は任意の情報なので、失敗してもグラフは出す（区画の中に読めなかったと書く）。値が空でも帯は読む（6.4）
              readBand
                ? getMetricBaseline(query, signal).then(
                  (data): BandResult => {
                    if (!data.aggregated) rememberedNotAggregated.add(metric.key)
                    return { kind: 'band', data }
                  },
                  (error: unknown): BandResult => {
                    if (signal.aborted) throw error
                    return { kind: 'failed' }
                  },
                )
                : Promise.resolve<BandResult>(metric.band ? { kind: 'not_aggregated' } : { kind: 'none' }),
            ])
            return { series, band }
          },
        }
      : null,
    // 応答の期間を一緒に覚える（帯を今の期間に収め、軸を応答の期間で引く）
    { onData: (data) => setState({ key, data, period }), onClear: () => setState(null) },
  )
  const listRef = useRef(list)
  useLayoutEffect(() => {
    listRef.current = list
  })
  // パネルが期間を進めたら、前のグラフを残したまま取り直す（前の期間の取得が進行中でも合流しない）
  const seenRevision = useRef(refreshRevision)
  useEffect(() => {
    if (seenRevision.current === refreshRevision) return
    seenRevision.current = refreshRevision
    if (active) void listRef.current.load({ background: true, force: true })
  }, [refreshRevision, active])

  const shown = state?.key === key ? state : null
  const interval = intervalSeconds && intervalSeconds > 0 ? intervalSeconds : SHORTEST_SAMPLE_INTERVAL_SECONDS
  const rows = useMemo(() => {
    if (!shown) return []
    const base = seriesRows(shown.data.series, interval)
    const band = shown.data.band
    if (band.kind !== 'band' || !band.data.enabled) return base
    const range = { fromMs: Date.parse(shown.period.from), toMs: Date.parse(shown.period.to) }
    return mergeBaselineIntoRows(base, band.data.points, range)
  }, [shown, interval])
  const hasValues = shown !== null && shown.data.series.points.length > 0
  const summary = shown ? latestSummary(shown.data.series, metric.key, unit, timeZone) : null
  const note = shown ? bandNote(shown.data.band) : null
  const partial = shown !== null && shown.data.series.total > shown.data.series.points.length
  const domain = shown ? [Date.parse(shown.period.from), Date.parse(shown.period.to)] : [0, 1]
  // 点を出すかは、元の系列の行で決める（帯だけの行で変えない）。前後に値の無い点だけ点で描く
  const valueRows = rows.filter((r) => r.v !== undefined)
  const lone = new Set(valueRows.filter((r, i) => r.v != null && valueRows[i - 1]?.v == null && valueRows[i + 1]?.v == null).map((r) => r.tMs))
  const showsBand = shown?.data.band.kind === 'band' && shown.data.band.data.enabled && shown.data.band.data.points.length > 0

  return (
    <figure className="entity-metric" aria-labelledby={titleId}>
      <figcaption id={titleId} className="entity-metric__title">{metric.title}</figcaption>
      <ListState
        list={list}
        noun={metric.name}
        hasRows={hasValues || (shown !== null && showsBand)}
        timeZone={timeZone}
        retryLabel={`${metric.name}を再試行`}
        empty={metric.empty}
      >
        {summary && <p className="entity-metric__summary">{summary}</p>}
        <div className="entity-metric__chart" aria-hidden="true">
          <MetricsChartErrorBoundary key={timeZone}>
            <ResponsiveContainer width="100%" height={140}>
              <ComposedChart data={rows} margin={{ top: 6, right: 8, bottom: 0, left: 0 }}>
                <CartesianGrid stroke={colors.grid} strokeDasharray="3 3" vertical={false} />
                <XAxis
                  dataKey="tMs"
                  type="number"
                  scale="time"
                  domain={domain}
                  tickFormatter={(v: number) => formatChartAxisTick(v, timeZone, { omitMonthDay: true })}
                  tick={{ fill: colors.axisTick, fontSize: 11 }}
                  minTickGap={40}
                />
                <YAxis
                  width={52}
                  domain={[0, 'auto']}
                  tick={{ fill: colors.axisTick, fontSize: 11 }}
                  tickFormatter={(v: number) => formatChartYAxisTick(v, 'metric', metric.key)}
                />
                <Tooltip
                  labelFormatter={(v) => formatChartTooltipLabel(v, timeZone)}
                  formatter={(value, name) => {
                    if (Array.isArray(value) && value.length === 2) {
                      const [low, high] = value as [number, number]
                      return [`${formatChartTooltipNumber(low, { metricKey: metric.key })}〜${formatChartTooltipNumber(high, { metricKey: metric.key })}`, name]
                    }
                    return [typeof value === 'number' ? formatChartTooltipNumber(value, { metricKey: metric.key }) : value, name]
                  }}
                  contentStyle={{
                    backgroundColor: 'var(--color-background-elevated)',
                    border: '1px solid var(--color-border)',
                    borderRadius: 'var(--radius-button)',
                  }}
                />
                {showsBand && (
                  <>
                    <Area
                      type="stepAfter"
                      dataKey="baselineBand"
                      name="平常の範囲"
                      stroke="none"
                      fill={colors.axisTick}
                      fillOpacity={0.25}
                      connectNulls={false}
                      activeDot={false}
                      isAnimationActive={false}
                    />
                    <Line
                      type="stepAfter"
                      dataKey="baselineMedian"
                      name="平常の中央値"
                      stroke={colors.axisTick}
                      strokeWidth={1}
                      strokeDasharray="4 3"
                      dot={false}
                      activeDot={false}
                      connectNulls={false}
                      isAnimationActive={false}
                    />
                  </>
                )}
                <Line
                  type="linear"
                  dataKey="v"
                  name={metric.name}
                  stroke={colors.primary}
                  strokeWidth={2}
                  connectNulls={false}
                  dot={({ cx, cy, payload }: { cx?: number; cy?: number; payload?: MetricChartRowHost }) =>
                    cx != null && cy != null && payload && lone.has(payload.tMs)
                      ? <circle key={payload.tMs} cx={cx} cy={cy} r={3} fill={colors.primary} />
                      : <g key={payload?.tMs ?? `${cx}-${cy}`} />}
                  activeDot={{ r: 4, strokeWidth: 0 }}
                  isAnimationActive={false}
                />
              </ComposedChart>
            </ResponsiveContainer>
          </MetricsChartErrorBoundary>
        </div>
        {!hasValues && <p className="hint">{metric.empty}</p>}
        {partial && shown && (
          <p className="hint">{`期間の ${shown.data.series.total} 点のうち、古い ${shown.data.series.points.length} 点だけを描いています。`}</p>
        )}
      </ListState>
      {metric.note && <p className="hint" id={noteId}>{metric.note}</p>}
      {note && <p className="hint entity-metric__band">{note}</p>}
    </figure>
  )
}

/**
 * 対象の詳細画面の「主なメトリクス」の区画（計画書 6.4、Issue #553 の PR E）。
 *
 * - 指標は、種類ごとの既定（``ENTITY_METRIC_DEFAULTS``）のうち、カタログ（``GET /api/metrics/catalog``）にあり、
 *   ``entity_type`` が種類に合うものだけを読む。
 * - 平常の帯はホストの指標だけ読む（決定 14）。帯の応答の ``aggregated`` で、集計の対象外と記録不足を見分ける。
 * - 自分では自動更新しない（計画書 9 章の 17）。パネルが期間を進めたら、前のグラフを残したまま読み直す。
 */
export function EntityMetricSection({ vcenterId, moid, kind, period, refreshRevision, active, perfSampleIntervalSeconds }: EntitySectionProps) {
  const { timeZone } = useTimeZone()
  const metricKind = kind === 'host' || kind === 'vm' || kind === 'datastore' ? kind : null
  const [catalog, setCatalog] = useState<MetricCatalogResponse | null>(null)
  const catalogList = useListLoad<MetricCatalogResponse>(
    active && metricKind ? { key: 'catalog', fetch: (signal) => getMetricCatalog(signal) } : null,
    { onData: setCatalog, onClear: () => setCatalog(null) },
  )
  const metrics = useMemo(() => {
    if (!catalog || !metricKind) return []
    const entityType = CATALOG_ENTITY_TYPES[metricKind]
    const defined = new Set(catalog.metrics.filter((m) => m.entity_type === entityType).map((m) => m.key))
    return ENTITY_METRIC_DEFAULTS[metricKind].filter((m) => defined.has(m.key))
  }, [catalog, metricKind])
  if (!metricKind) return null

  return (
    <div className="entity-metrics">
      {metricKind === 'vm' && <p className="hint">{VM_METRICS_NOTE}</p>}
      <ListState
        list={catalogList}
        noun="指標の一覧"
        hasRows={metrics.length > 0}
        timeZone={timeZone}
        retryLabel="指標の一覧を再試行"
        empty={NO_METRICS_IN_CATALOG}
      >
        <div className="entity-metrics__grid">
          {metrics.map((metric) => (
            <EntityMetricChart
              key={metric.key}
              vcenterId={vcenterId}
              moid={moid}
              active={active}
              period={period}
              refreshRevision={refreshRevision}
              metric={metric}
              intervalSeconds={perfSampleIntervalSeconds ?? null}
            />
          ))}
        </div>
      </ListState>
    </div>
  )
}
