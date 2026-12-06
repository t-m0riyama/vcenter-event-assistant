import { useCallback, useMemo, useRef, useState } from 'react'
import type { LegendPayload } from 'recharts'
import type { VCenter } from '../api/schemas'
import type { MetricPoint } from '../metrics/normalizeMetricSeriesResponse'
import {
  parseApiUtcInstantMs,
  formatChartAxisTick,
  formatChartTooltipLabel,
  type FormatChartAxisTickOptions,
} from '../datetime/formatIsoInTimeZone'
import {
  buildMetricsChartModel,
  formatMetricChartSeriesLegendName,
} from '../metrics/buildMetricsChartModel'
import { formatChartYAxisTick } from '../metrics/export/chartYAxisFormat'
import {
  buildMetricsChartSeriesIdentityKey,
  legendDataKeyToString,
  toggleHiddenSeriesDataKey,
} from '../metrics/metricsChartSeriesVisibility'
import { useChartThemeColors } from '../theme/useChartThemeColors'

/** 系列 `tMs` の幅がこれ以下なら X 軸は月日を省略し時刻のみ */
const CHART_TIME_SPAN_OMIT_MONTH_DAY_MS = 2 * 86400000

/** 行の時刻の幅から、X 軸の書式（月日を省くか）を決める。平常の帯を重ねた行にも使う。 */
export function chartAxisTickFormatOptionsForRows(rows: readonly { tMs: number }[]): FormatChartAxisTickOptions {
  if (rows.length === 0) {
    return { omitMonthDay: false }
  }
  let minT = rows[0].tMs
  let maxT = rows[0].tMs
  for (let i = 1; i < rows.length; i++) {
    const t = rows[i].tMs
    if (t < minT) minT = t
    if (t > maxT) maxT = t
  }
  return {
    omitMonthDay: maxT - minT <= CHART_TIME_SPAN_OMIT_MONTH_DAY_MS,
    nowMs: maxT,
  }
}

type UseMetricsChartSeriesParams = {
  timeZone: string
  metricKey: string
  vcenterId: string
  vcenters: VCenter[]
  points: MetricPoint[]
  perfBucketSeconds: number
  chartEventType: string
  eventRateBuckets: { bucket_start: string; count: number }[] | null
  eventSeriesLoading: boolean
  graphRangeDisplayLabel: string
}

/** メトリクスチャートの系列モデル・凡例・軸フォーマットを組み立てる。 */
export function useMetricsChartSeries({
  timeZone,
  metricKey,
  vcenterId,
  vcenters,
  points,
  perfBucketSeconds,
  chartEventType,
  eventRateBuckets,
  eventSeriesLoading,
  graphRangeDisplayLabel,
}: UseMetricsChartSeriesParams) {
  const chartWrapRef = useRef<HTMLDivElement>(null)
  const chartColors = useChartThemeColors()

  const countByEpochSec = useMemo(() => {
    const m = new Map<number, number>()
    if (!eventRateBuckets) return m
    for (const b of eventRateBuckets) {
      const sec = Math.floor(parseApiUtcInstantMs(String(b.bucket_start)) / 1000)
      m.set(sec, b.count)
    }
    return m
  }, [eventRateBuckets])

  const showEventLine =
    chartEventType.trim().length > 0 && eventRateBuckets != null && !eventSeriesLoading

  const leftYAxisLabel = useMemo(() => {
    const k = metricKey.trim()
    return k.endsWith('_pct') ? '％' : undefined
  }, [metricKey])

  const metricsChartMargin = useMemo(
    () => ({
      top: 44,
      right: showEventLine ? 56 : 48,
      left: leftYAxisLabel ? 58 : 52,
    }),
    [showEventLine, leftYAxisLabel],
  )

  const vcenterNameById = useMemo(() => {
    const m = new Map<string, string>()
    for (const v of vcenters) {
      m.set(v.id, v.name)
    }
    return m
  }, [vcenters])

  const chartModel = useMemo(
    () =>
      buildMetricsChartModel(
        metricKey,
        points ?? [],
        perfBucketSeconds,
        showEventLine,
        countByEpochSec,
        vcenterNameById,
        !vcenterId,
      ),
    [
      metricKey,
      points,
      perfBucketSeconds,
      showEventLine,
      countByEpochSec,
      vcenterNameById,
      vcenterId,
    ],
  )

  const seriesIdentityKey = useMemo(
    () =>
      buildMetricsChartSeriesIdentityKey({
        metricKey,
        chartMode: chartModel.mode === 'single' ? 'single' : 'host',
        metricSeriesDataKeys: chartModel.metricSeries.map((s) => s.dataKey),
        showEventLine,
      }),
    [metricKey, chartModel, showEventLine],
  )

  const [visibility, setVisibility] = useState(() => ({
    identity: seriesIdentityKey,
    hidden: new Set<string>(),
  }))
  if (visibility.identity !== seriesIdentityKey) {
    setVisibility({ identity: seriesIdentityKey, hidden: new Set<string>() })
  }
  const hiddenSeriesDataKeys = visibility.hidden

  const onMetricsLegendClick = useCallback((data: LegendPayload) => {
    const key = legendDataKeyToString(data.dataKey)
    if (key === null) return
    setVisibility((prev) => ({ ...prev, hidden: toggleHiddenSeriesDataKey(prev.hidden, key) }))
  }, [])

  const chartData = chartModel.rows

  const chartAxisTickFormatOptions = useMemo(() => chartAxisTickFormatOptionsForRows(chartData), [chartData])

  const vcenterLabelForChart = useMemo(() => {
    if (!vcenterId) return 'すべて'
    const v = vcenters.find((c) => c.id === vcenterId)
    return v?.name ?? vcenterId
  }, [vcenterId, vcenters])

  const metricsChartTitleLines = useMemo(() => {
    const mk = metricKey.trim() || '—'
    const line1 = `${vcenterLabelForChart} / ${mk}`
    const et = chartEventType.trim()
    const line2Parts: string[] = []
    if (et) line2Parts.push(`イベント種別: ${et}`)
    line2Parts.push(`期間: ${graphRangeDisplayLabel}`)
    const line2 = line2Parts.join(' · ')
    return { line1, line2 }
  }, [vcenterLabelForChart, metricKey, chartEventType, graphRangeDisplayLabel])

  const metricsChartLegendName = useMemo(() => {
    const keyPart = metricKey || '—'
    if (!vcenterId) {
      return `すべて / ${keyPart}`
    }
    const v = vcenters.find((c) => c.id === vcenterId)
    const vcLabel = v?.name ?? vcenterId
    return `${vcLabel} / ${keyPart}`
  }, [vcenterId, vcenters, metricKey])

  const eventSeriesLegendName = useMemo(() => {
    const et = chartEventType.trim()
    if (!et) return 'イベント件数'
    return `イベント（${et}）`
  }, [chartEventType])

  const formatAxisTimeLabel = useCallback(
    (value: unknown) => formatChartAxisTick(value, timeZone, chartAxisTickFormatOptions),
    [timeZone, chartAxisTickFormatOptions],
  )

  const formatTooltipLabel = useCallback(
    (value: unknown) => formatChartTooltipLabel(value, timeZone, chartAxisTickFormatOptions),
    [timeZone, chartAxisTickFormatOptions],
  )

  const formatYAxisTickMetric = useCallback(
    (value: number) => formatChartYAxisTick(value, 'metric', metricKey),
    [metricKey],
  )

  const formatYAxisTickCount = useCallback(
    (value: number) => formatChartYAxisTick(value, 'count'),
    [],
  )

  return {
    chartWrapRef,
    chartColors,
    countByEpochSec,
    showEventLine,
    leftYAxisLabel,
    metricsChartMargin,
    chartModel,
    chartData,
    hiddenSeriesDataKeys,
    onMetricsLegendClick,
    vcenterLabelForChart,
    formatMetricChartSeriesLegendName,
    metricsChartTitleLines,
    metricsChartLegendName,
    eventSeriesLegendName,
    chartAxisTickFormatOptions,
    formatAxisTimeLabel,
    formatTooltipLabel,
    formatYAxisTickMetric,
    formatYAxisTickCount,
  }
}
