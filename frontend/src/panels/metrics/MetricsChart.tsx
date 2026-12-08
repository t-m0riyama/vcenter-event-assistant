import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
  type RefObject,
} from 'react'
import type { LegendPayload, MouseHandlerDataParam, TooltipProps } from 'recharts'
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  usePlotArea,
  XAxis,
  YAxis,
} from 'recharts'
import type { FormatChartAxisTickOptions } from '../../datetime/formatIsoInTimeZone'
import {
  formatMetricChartSeriesLegendName,
  type BuildMetricsChartModelResult,
  type MetricChartRowHost,
  type MetricChartRowSingle,
} from '../../metrics/buildMetricsChartModel'
import { formatChartTooltipNumber } from '../../metrics/export/chartYAxisFormat'
import { pickedMsFromChartClick } from '../../metrics/metricTarget'
import { MetricsChartErrorBoundary } from '../../metrics/MetricsChartErrorBoundary'
import type { useChartThemeColors } from '../../theme/useChartThemeColors'
import {
  xAxisBottomMarginForWidth,
  xAxisMinTickGapForWidth,
  xAxisTickCountForWidth,
} from './chartXAxisLayout'
import { MetricsXAxisTick } from './MetricsXAxisTick'

/** 通常はホバー時のみ、1点しかないときは常時表示する。 */
const LINE_CHART_ACTIVE_DOT = { r: 4, strokeWidth: 0 } as const
const LINE_CHART_SINGLE_DOT = { r: 3, strokeWidth: 0 } as const

type ChartColors = ReturnType<typeof useChartThemeColors>

type PlotArea = { x: number; y: number; width: number; height: number }

/** グラフの描画域（グラフの左上からの座標）を `areaRef` に覚える。何も描かない。 */
function PlotAreaProbe({ areaRef }: { areaRef: RefObject<PlotArea | null> }) {
  const area = usePlotArea()
  useEffect(() => {
    areaRef.current = area ? { x: area.x, y: area.y, width: area.width, height: area.height } : null
  }, [area, areaRef])
  return null
}

type MetricsChartProps = {
  chartResetKey: string
  timeZone: string
  metricKey: string
  chartWrapRef: RefObject<HTMLDivElement | null>
  chartColors: ChartColors
  metricsChartMargin: { top: number; right: number; left: number }
  chartModel: BuildMetricsChartModelResult
  chartData: MetricChartRowSingle[] | MetricChartRowHost[]
  hiddenSeriesDataKeys: Set<string>
  onMetricsLegendClick: (data: LegendPayload) => void
  vcenterLabelForChart: string
  metricsChartTitleLines: { line1: string; line2: string }
  metricsChartLegendName: string
  eventSeriesLegendName: string
  chartAxisTickFormatOptions: FormatChartAxisTickOptions
  formatAxisTimeLabel: (value: unknown) => string
  formatTooltipLabel: (value: unknown) => string
  formatYAxisTickMetric: (value: number) => string
  formatYAxisTickCount: (value: number) => string
  showEventLine: boolean
  leftYAxisLabel: string | undefined
  snapshotChartGuidelineMs: number | null
  /** 縦線の文言（スナップショット由来か、タイムラインの起点か）。 */
  chartGuidelineLabel?: string
  /** 平常の帯があるときの直近週数。無ければ null。 */
  baselineWeeks?: number | null
  /** グラフの点を押して選んだ時刻（Issue #548）。縦線で示す。 */
  pickedTimeMs?: number | null
  /** 点を押したときに、その時刻（ミリ秒）を渡す。 */
  onPickTime?: (ms: number) => void
}

/** メトリクス Recharts グラフ本体。 */
export function MetricsChart({
  chartResetKey,
  timeZone,
  metricKey,
  chartWrapRef,
  chartColors,
  metricsChartMargin,
  chartModel,
  chartData,
  hiddenSeriesDataKeys,
  onMetricsLegendClick,
  vcenterLabelForChart,
  metricsChartTitleLines,
  metricsChartLegendName,
  eventSeriesLegendName,
  chartAxisTickFormatOptions,
  formatAxisTimeLabel,
  formatTooltipLabel,
  formatYAxisTickMetric,
  formatYAxisTickCount,
  showEventLine,
  leftYAxisLabel,
  snapshotChartGuidelineMs,
  chartGuidelineLabel = 'スナップショット',
  baselineWeeks = null,
  pickedTimeMs = null,
  onPickTime,
}: MetricsChartProps) {
  // 帯だけの行は数えない（生データが 1 点なら、帯があっても点を出す）
  const metricDot = chartModel.rows.length === 1 ? LINE_CHART_SINGLE_DOT : false
  const vmMetric = metricKey.trim().startsWith('vm.')
  const vmLineData = useMemo(() => {
    if (!vmMetric || chartModel.mode !== 'host') return null
    // 各線には自分の観測点と欠けの目印だけを渡す。
    const rowsBySeries = new Map<string, MetricChartRowHost[]>(
      chartModel.metricSeries.map(({ dataKey }) => [dataKey, []]),
    )
    for (const row of chartModel.rows) {
      for (const dataKey of Object.keys(row)) rowsBySeries.get(dataKey)?.push(row)
    }
    return rowsBySeries
  }, [vmMetric, chartModel])
  const [chartWrapWidthPx, setChartWrapWidthPx] = useState(0)
  useLayoutEffect(() => {
    const el = chartWrapRef.current
    if (!el) return
    const ro = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width
      if (w != null && Number.isFinite(w)) setChartWrapWidthPx(w)
    })
    ro.observe(el)
    setChartWrapWidthPx(el.getBoundingClientRect().width)
    return () => ro.disconnect()
  }, [chartWrapRef])

  const xAxisMinTickGap = xAxisMinTickGapForWidth(chartWrapWidthPx)
  const xAxisTickCount = xAxisTickCountForWidth(chartWrapWidthPx)

  const lineChartMargin = useMemo(
    () => ({
      ...metricsChartMargin,
      bottom: xAxisBottomMarginForWidth(chartWrapWidthPx),
    }),
    [metricsChartMargin, chartWrapWidthPx],
  )

  const metricsTooltipContentStyle = useMemo(
    () =>
      ({
        backgroundColor: 'var(--color-background-elevated)',
        border: '1px solid var(--color-border)',
        borderRadius: 'var(--radius-button)',
        boxShadow: 'var(--shadow-panel)',
        padding: 'var(--spacing-2) var(--spacing-3)',
      }) as const,
    [],
  )

  const metricsTooltipLabelStyle = useMemo(
    () =>
      ({
        color: 'var(--color-text-primary)',
        fontWeight: 'var(--font-weight-semibold)',
      }) as const,
    [],
  )

  const metricsXAxisTick = useCallback(
    (props: Record<string, unknown>) => (
      <MetricsXAxisTick
        {...props}
        tickFill={chartColors.axisTick}
        tickFormatOptions={chartAxisTickFormatOptions}
      />
    ),
    [chartAxisTickFormatOptions, chartColors.axisTick],
  )

  const tooltipFormatter: NonNullable<TooltipProps['formatter']> = useCallback(
    (value, name, item) => {
      const dataKey =
        item && typeof item === 'object' && item !== null && 'dataKey' in item
          ? String((item as { dataKey?: unknown }).dataKey ?? '')
          : ''
      if (
        Array.isArray(value) &&
        value.length === 2 &&
        value.every((v) => typeof v === 'number' && Number.isFinite(v))
      ) {
        const [low, high] = value as [number, number]
        return [
          `${formatChartTooltipNumber(low, { metricKey, dataKey })}〜${formatChartTooltipNumber(high, { metricKey, dataKey })}`,
          name ?? '',
        ]
      }
      if (typeof value === 'number' && Number.isFinite(value)) {
        return [
          formatChartTooltipNumber(value, { metricKey, dataKey }),
          name ?? '',
        ]
      }
      return [value as ReactNode, (name ?? '') as ReactNode]
    },
    [metricKey],
  )

  // 押した点の時刻（`pickedMsFromChartClick`）。描画域の外（凡例・余白・軸の文字）を押したときと、平常の帯だけの
  // 行は選ばない。描画域はグラフの中の `PlotAreaProbe` が覚え、押した位置はグラフ（`.recharts-wrapper`）の左上から測る。
  const plotAreaRef = useRef<PlotArea | null>(null)
  const handleChartClick = useCallback((state: MouseHandlerDataParam, event?: ReactMouseEvent<SVGGraphicsElement>) => {
    if (!onPickTime) return
    const valueKeys = chartModel.metricSeries.map((s) => s.dataKey).filter((key) => !hiddenSeriesDataKeys.has(key))
    const wrapper = event?.target instanceof Element ? event.target.closest('.recharts-wrapper') : null
    const plotArea = plotAreaRef.current
    const rect = wrapper?.getBoundingClientRect()
    const where = rect && plotArea && event
      ? { pointer: { x: event.clientX - rect.left, y: event.clientY - rect.top }, plotArea }
      : undefined
    const ms = pickedMsFromChartClick(state, chartData, valueKeys, where)
    if (ms !== null) onPickTime(ms)
  }, [onPickTime, chartData, chartModel, hiddenSeriesDataKeys])

  const eventLine = showEventLine && (
    <Line
      yAxisId="right"
      type="monotone"
      dataKey="evCount"
      data={vmMetric ? chartData : undefined}
      name={eventSeriesLegendName}
      stroke={chartColors.secondary}
      strokeWidth={2}
      dot={false}
      activeDot={LINE_CHART_ACTIVE_DOT}
      connectNulls
      isAnimationActive={false}
      hide={hiddenSeriesDataKeys.has('evCount')}
    />
  )

  return (
    <MetricsChartErrorBoundary key={chartResetKey}>
      <h2 className="metrics-chart__title">
        <span className="metrics-chart__title-line">{metricsChartTitleLines.line1}</span>
        <span className="metrics-chart__title-line">{metricsChartTitleLines.line2}</span>
      </h2>
      <div className="chart-wrap" ref={chartWrapRef}>
        <ResponsiveContainer width="100%" height={380}>
          <ComposedChart
            key={timeZone}
            data={chartData as MetricChartRowSingle[]}
            margin={lineChartMargin}
            onClick={handleChartClick}
            className={onPickTime ? 'metrics-chart--pickable' : undefined}
          >
            <defs>
              <linearGradient id="metricAreaFill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={chartColors.primary} stopOpacity={0.22} />
                <stop offset="100%" stopColor={chartColors.primary} stopOpacity={0} />
              </linearGradient>
            </defs>
            <PlotAreaProbe areaRef={plotAreaRef} />
            <CartesianGrid stroke={chartColors.grid} strokeDasharray="3 3" vertical={false} />
            <XAxis
              dataKey="tMs"
              type="number"
              scale="time"
              domain={['dataMin', 'dataMax']}
              allowDuplicatedCategory={!(vmMetric && showEventLine)}
              tickFormatter={formatAxisTimeLabel}
              tick={metricsXAxisTick}
              minTickGap={xAxisMinTickGap}
              tickCount={xAxisTickCount}
              label={{
                value: '時刻',
                position: 'bottom',
                offset: 10,
                style: { fill: chartColors.axisTick, fontSize: 11 },
              }}
            />
            <YAxis
              yAxisId="left"
              width={68}
              domain={[0, 'auto']}
              tick={{ fill: chartColors.axisTick }}
              tickFormatter={formatYAxisTickMetric}
              label={
                leftYAxisLabel
                  ? {
                      value: leftYAxisLabel,
                      angle: -90,
                      position: 'insideLeft',
                      style: { fill: chartColors.axisTick, fontSize: 11 },
                    }
                  : undefined
              }
            />
            <YAxis
              yAxisId="right"
              width={56}
              orientation="right"
              domain={[0, 'auto']}
              allowDecimals={false}
              tick={{ fill: chartColors.axisTick }}
              tickFormatter={formatYAxisTickCount}
              label={
                showEventLine
                  ? {
                      value: 'イベント件数',
                      angle: 90,
                      position: 'insideRight',
                      style: { fill: chartColors.axisTick, fontSize: 11 },
                    }
                  : undefined
              }
            />
            <Tooltip
              labelFormatter={formatTooltipLabel}
              formatter={tooltipFormatter}
              contentStyle={metricsTooltipContentStyle}
              labelStyle={metricsTooltipLabelStyle}
            />
            <Legend
              verticalAlign="top"
              align="right"
              wrapperStyle={{ paddingBottom: 6 }}
              onClick={onMetricsLegendClick}
            />
            {baselineWeeks != null && chartModel.mode === 'host' ? (
              <>
                <Area
                  yAxisId="left"
                  type="stepAfter"
                  dataKey="baselineBand"
                  name={`平常の範囲（直近 ${baselineWeeks} 週）`}
                  stroke="none"
                  fill={chartColors.axisTick}
                  fillOpacity={0.25}
                  connectNulls={false}
                  activeDot={false}
                  isAnimationActive={false}
                  hide={hiddenSeriesDataKeys.has('baselineBand')}
                />
                <Line
                  yAxisId="left"
                  type="stepAfter"
                  dataKey="baselineMedian"
                  name="平常の中央値"
                  stroke={chartColors.axisTick}
                  strokeWidth={1}
                  strokeDasharray="4 3"
                  dot={false}
                  activeDot={false}
                  connectNulls={false}
                  isAnimationActive={false}
                  hide={hiddenSeriesDataKeys.has('baselineMedian')}
                />
              </>
            ) : null}
            {/* 最初の系列に全時刻を渡すと、ツールチップの時刻が各 VM の観測順に左右されない。 */}
            {vmMetric && eventLine}
            {chartModel.mode === 'single' ? (
              <Area
                yAxisId="left"
                type="monotone"
                dataKey="v"
                name={metricsChartLegendName}
                stroke={chartColors.primary}
                strokeWidth={2}
                fill="url(#metricAreaFill)"
                dot={metricDot}
                activeDot={LINE_CHART_ACTIVE_DOT}
                isAnimationActive={false}
                hide={hiddenSeriesDataKeys.has('v')}
              />
            ) : (
              chartModel.metricSeries.map((s, i) => {
                const vmRows = vmLineData?.get(s.dataKey)
                const color = chartColors.series[i % chartColors.series.length]
                return (
                  <Line
                    key={s.dataKey}
                    yAxisId="left"
                    type="monotone"
                    dataKey={s.dataKey}
                    name={formatMetricChartSeriesLegendName(s, vcenterLabelForChart)}
                    stroke={color}
                    strokeWidth={2}
                    data={vmRows}
                    connectNulls={!vmMetric}
                    dot={vmRows ? ({ cx, cy, index }) => {
                      if (cx == null || cy == null || index == null) return null
                      if (vmRows[index - 1]?.[s.dataKey] != null || vmRows[index + 1]?.[s.dataKey] != null) return null
                      return <circle cx={cx} cy={cy} r={LINE_CHART_SINGLE_DOT.r} fill={color} />
                    } : metricDot}
                    activeDot={LINE_CHART_ACTIVE_DOT}
                    isAnimationActive={false}
                    hide={hiddenSeriesDataKeys.has(s.dataKey)}
                  />
                )
              })
            )}
            {!vmMetric && eventLine}
            {snapshotChartGuidelineMs != null && chartData.length > 0 ? (
              <ReferenceLine
                yAxisId="left"
                x={snapshotChartGuidelineMs}
                stroke="#c0392b"
                strokeDasharray="4 3"
                label={{
                  value: chartGuidelineLabel,
                  position: 'top',
                  fill: chartColors.axisTick,
                  fontSize: 10,
                }}
              />
            ) : null}
            {pickedTimeMs != null && chartData.length > 0 ? (
              <ReferenceLine
                yAxisId="left"
                x={pickedTimeMs}
                stroke={chartColors.axisTick}
                strokeWidth={1.5}
                label={{ value: '選んだ時刻', position: 'top', fill: chartColors.axisTick, fontSize: 10 }}
              />
            ) : null}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </MetricsChartErrorBoundary>
  )
}
