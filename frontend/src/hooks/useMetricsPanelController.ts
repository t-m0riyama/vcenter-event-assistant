import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { apiGet } from '../api'
import { formatChartAxisTick, formatChartTooltipLabel, parseApiUtcInstantMs } from '../datetime/formatIsoInTimeZone'
import { resolveMetricsGraphRange } from '../datetime/graphRange'
import { useTimeZone } from '../datetime/useTimeZone'
import {
  fallbackBaselineTarget,
  mergeBaselineIntoRows,
  needsSingleSeriesForBaseline,
  nextRememberedBaselineTarget,
  pickBaselineTarget,
  resolveBaselineRange,
  type RememberedBaselineTarget,
} from '../metrics/metricBaselineBand'
import { asArray } from '../utils/asArray'
import { useGraphRangeState } from './useGraphRangeState'
import { resolveMetricsReplay, type MetricsReplayInput } from './metricsReplay'
import { useMetricDataFetch } from './useMetricDataFetch'
import { useMetricBaselineBand } from './useMetricBaselineBand'
import { chartAxisTickFormatOptionsForRows, useMetricsChartSeries } from './useMetricsChartSeries'
import { useMetricsExport } from './useMetricsExport'
import {
  clearedTargetNote,
  timelineEndInclusive,
  type SharedTimelineCondition,
  type TimelineCopyResult,
} from './timelineConditionShare'

export type {
  GraphRangeFollowMode,
  MetricsSnapshotReplayInput,
  MetricsReplayInput,
} from './useGraphRangeState'

/** メトリクスパネルの状態・取得・チャート表示を統合するコントローラ。 */
export function useMetricsPanelController(
  onError: (e: string | null) => void,
  perfBucketSeconds: number,
  snapshotReplay?: MetricsReplayInput | null,
) {
  const { timeZone } = useTimeZone()
  const [vcenterId, setVcenterId] = useState('')
  const [entityFilter, setEntityFilter] = useState<{ moid: string; name: string } | null>(null)
  const entityMoid = entityFilter?.moid ?? ''
  const [metricKey, setMetricKey] = useState('')
  const [chartResetKey, setChartResetKey] = useState(0)
  const [chartEventType, setChartEventType] = useState('')
  const [eventTypeOptions, setEventTypeOptions] = useState<string[]>([])
  const lastSeriesFetchRef = useRef<{
    vcenterId: string
    metricKey: string
    rangeKey: string
    entityMoid: string
  } | null>(null)
  const seriesFetchEffectGenerationRef = useRef(0)
  const [snapshotChartGuidelineMs, setSnapshotChartGuidelineMs] = useState<number | null>(null)
  const [pendingMetricKey, setPendingMetricKey] = useState<{ key: string; nonce: number } | null>(null)
  const consumedPendingNonceRef = useRef(0)
  const [chartGuidelineLabel, setChartGuidelineLabel] = useState('スナップショット')
  const replay = resolveMetricsReplay(snapshotReplay)
  const observedMetric = replay?.entityMoid && replay.vcenterId === vcenterId ? replay.metricKey : ''
  const snapshotItem = replay?.source
  const snapshotNonce = replay?.nonce
  const [appliedSnapshot, setAppliedSnapshot] = useState<{
    item: object | undefined
    nonce: number | undefined
  }>({ item: undefined, nonce: undefined })

  const invalidateSeriesCache = useCallback(() => {
    lastSeriesFetchRef.current = null
  }, [])

  const {
    graphRangeFollowMode,
    rangeParts,
    rangeFromInput,
    rangeToInput,
    onGraphRangeFieldsChange,
    applyRollingPreset,
    applyFixedRange,
    graphRangeForOverlay,
    graphRangeDisplayLabel,
    refreshRollingRange,
  } = useGraphRangeState(timeZone, snapshotReplay, {
    onRollingRangeInvalidated: invalidateSeriesCache,
  })

  const {
    vcenters,
    metricKeys,
    points,
    metricTotal,
    loading,
    eventRateBuckets,
    eventSeriesLoading,
    loadMetricKeys,
    loadSeries,
  } = useMetricDataFetch({
    vcenterId,
    entityMoid,
    metricKey,
    rangeFromInput,
    rangeToInput,
    timeZone,
    perfBucketSeconds,
    chartEventType,
    onError,
  })

  if (appliedSnapshot.item !== snapshotItem || appliedSnapshot.nonce !== snapshotNonce) {
    setAppliedSnapshot({ item: snapshotItem, nonce: snapshotNonce })
    setEntityFilter(replay?.entityMoid ? { moid: replay.entityMoid, name: replay.entityName } : null)
    if (!replay) {
      setSnapshotChartGuidelineMs(null)
    } else {
      setVcenterId(replay.vcenterId)
      if (replay.kind === 'snapshot') {
        setMetricKey(replay.metricKey)
        setPendingMetricKey(null)
      } else {
        // focus: 指定があれば、系列の一覧を読んでから選べるときだけ選ぶ。無ければ今の指標を保つ
        setPendingMetricKey(replay.metricKey ? { key: replay.metricKey, nonce: replay.nonce } : null)
      }
      setChartEventType(replay.chartEventType)
      const markerMs = replay.markerUtc ? parseApiUtcInstantMs(replay.markerUtc) : NaN
      setSnapshotChartGuidelineMs(Number.isFinite(markerMs) ? markerMs : null)
      setChartGuidelineLabel(replay.markerLabel)
      setChartResetKey((k) => k + 1)
    }
  } else if (!metricKey && metricKeys.length > 0) {
    setMetricKey(metricKeys[0])
  }

  /** 「タイムラインの条件を使う」を押した回数。同じ条件でも系列を読み直すため、系列の取得の effect に混ぜる。 */
  const [timelineApplyNonce, setTimelineApplyNonce] = useState(0)
  /**
   * タイムラインで読み込んでいる期間・vCenter・対象を写して読み込む（Issue #549）。
   * - 期間: タイムラインの端点で固定する（直近 N 時間の追従はやめる）。欄は分単位なので、始まりは分に切り捨て、
   *   終わりはタイムラインの終わり（含まない）の 1ms 前の分（その分の 59 秒まで）にする。
   * - 対象: 「タイムラインと同じ条件にする」。グラフの対象の絞り込みは VM の指標と組で使う（`changeMetricKey` は
   *   VM 以外の指標で対象を外す）ので、VM の moid（`vm-`）で、かつ今の指標が VM の指標（`vm.`）のときだけ写す。
   *   それ以外は対象の絞り込みを外して理由を言う。
   * - 指標・イベント種別は変えない。前の縦線（スナップショットなど）は外す。
   */
  const applyTimelineCondition = useCallback((condition: SharedTimelineCondition): TimelineCopyResult => {
    const wasRolling = graphRangeFollowMode === 'rolling'
    const sameVcenter = condition.vcenterId === vcenterId
    const vmMetric = metricKey.startsWith('vm.')
    const vmTarget = condition.entityMoid?.startsWith('vm-') === true
    const copyTarget = vmTarget && vmMetric
    applyFixedRange(condition.from, timelineEndInclusive(condition.to))
    setVcenterId(condition.vcenterId)
    setEntityFilter(copyTarget && condition.entityMoid
      ? { moid: condition.entityMoid, name: condition.entity || condition.entityMoid }
      : null)
    setSnapshotChartGuidelineMs(null)
    setPendingMetricKey(null)
    invalidateSeriesCache()
    setChartResetKey((k) => k + 1)
    setTimelineApplyNonce((n) => n + 1)
    const copied = ['期間', 'vCenter']
    const notCopied: string[] = []
    const notes: string[] = []
    if (copyTarget) {
      copied.push('対象')
    } else {
      const note = clearedTargetNote(condition, {
        hadTarget: entityFilter !== null,
        reason: vmTarget ? '今の指標では絞れない' : undefined,
      })
      if (note) notes.push(note)
    }
    if (condition.anchor) notCopied.push('起点')
    if (wasRolling) notes.push('期間を固定し、直近の自動の追従を止めました')
    // vCenter が替わると、その vCenter の指標の一覧から選び直す（今の指標が無ければ先頭）ので、同じときだけ言う
    if (sameVcenter && metricKey) notes.push('指標は今のまま')
    return { copied, notCopied, notes }
  }, [applyFixedRange, entityFilter, graphRangeFollowMode, invalidateSeriesCache, metricKey, vcenterId])

  const clearEntityFilter = () => setEntityFilter(null)
  const changeMetricKey = (key: string) => {
    setMetricKey(key)
    if (!key.startsWith('vm.')) clearEntityFilter()
  }
  const changeVcenter = (value: string) => {
    setVcenterId(value)
    clearEntityFilter()
  }

  useEffect(() => {
    if (snapshotItem && snapshotNonce !== undefined && snapshotNonce > 0) {
      invalidateSeriesCache()
    }
  }, [snapshotItem, snapshotNonce, invalidateSeriesCache])

  useEffect(() => {
    const q = vcenterId ? `?vcenter_id=${encodeURIComponent(vcenterId)}` : ''
    void apiGet<{ event_types?: unknown }>(`/api/events/event-types${q}`)
      .then((d) => setEventTypeOptions(asArray<string>(d.event_types)))
      .catch(() => setEventTypeOptions([]))
  }, [vcenterId])

  useEffect(() => {
    const generation = ++seriesFetchEffectGenerationRef.current
    void (async () => {
      let key = metricKey
      if (lastSeriesFetchRef.current?.vcenterId !== vcenterId) {
        const want =
          pendingMetricKey && pendingMetricKey.nonce > consumedPendingNonceRef.current ? pendingMetricKey : null
        // 絞り込みを解除しても、その VM で観測した指標を引き続き表示する。
        const preferred = want?.key ?? (key === observedMetric ? observedMetric : undefined)
        key = await loadMetricKeys(preferred, Boolean(preferred && preferred === observedMetric))
        if (generation !== seriesFetchEffectGenerationRef.current) return
        if (want) consumedPendingNonceRef.current = want.nonce
        setMetricKey(key)
        // 対象の絞り込みは VM の指標と組で使う（`changeMetricKey` と同じ）。選び直した指標が VM の指標でなければ
        // 対象を外し、外したあとの描画でもう一度読む（VM の moid で VM 以外の指標を取ると空のグラフになる）
        if (entityMoid && !key.startsWith('vm.')) {
          setEntityFilter(null)
          return
        }
      }
      const rangeKey = `${rangeParts.fromDate}|${rangeParts.fromTime}|${rangeParts.toDate}|${rangeParts.toTime}`
      const sig = { vcenterId, metricKey: key, rangeKey, entityMoid }
      const prev = lastSeriesFetchRef.current
      if (
        prev &&
        prev.vcenterId === sig.vcenterId &&
        prev.metricKey === sig.metricKey &&
        prev.entityMoid === sig.entityMoid &&
        prev.rangeKey === sig.rangeKey
      ) {
        return
      }
      const ok = await loadSeries(key)
      if (generation !== seriesFetchEffectGenerationRef.current) return
      if (ok) lastSeriesFetchRef.current = sig
    })()
  }, [vcenterId, entityMoid, metricKey, loadSeries, loadMetricKeys, rangeParts, pendingMetricKey, observedMetric, timelineApplyNonce])

  const chart = useMetricsChartSeries({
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
  })

  const [baselineRevision, setBaselineRevision] = useState(0)
  const baselineInput = useMemo(
    () => ({
      chartModel: chart.chartModel,
      metricKey,
      vcenterId,
      hiddenSeriesDataKeys: chart.hiddenSeriesDataKeys,
    }),
    [chart.chartModel, metricKey, vcenterId, chart.hiddenSeriesDataKeys],
  )
  const pickedBaselineTarget = useMemo(() => pickBaselineTarget(baselineInput), [baselineInput])
  const [rememberedBaselineTarget, setRememberedBaselineTarget] = useState<RememberedBaselineTarget | null>(null)
  const nextRemembered = nextRememberedBaselineTarget(
    rememberedBaselineTarget, pickedBaselineTarget, metricKey, chart.chartModel.metricSeries.length > 0,
  )
  if (nextRemembered !== rememberedBaselineTarget) setRememberedBaselineTarget(nextRemembered)
  const fallbackTarget = useMemo(
    () => fallbackBaselineTarget(baselineInput, rememberedBaselineTarget),
    [baselineInput, rememberedBaselineTarget],
  )
  const baselineTarget = pickedBaselineTarget ?? fallbackTarget
  const baselineSingleSeriesHint = useMemo(
    () => needsSingleSeriesForBaseline(baselineInput),
    [baselineInput],
  )
  const baselineRange = useMemo(
    () =>
      resolveBaselineRange(resolveMetricsGraphRange(rangeFromInput, rangeToInput, timeZone), points),
    [rangeFromInput, rangeToInput, timeZone, points],
  )
  const baselineBand = useMetricBaselineBand(
    baselineTarget,
    metricKey,
    baselineRange,
    baselineRevision,
  )
  const chartDataWithBaseline = useMemo(() => {
    if (!baselineBand || !baselineRange || chart.chartModel.mode !== 'host') return chart.chartData
    return mergeBaselineIntoRows(chart.chartModel.rows, baselineBand.points, {
      fromMs: Date.parse(baselineRange.from),
      toMs: Date.parse(baselineRange.to),
    })
  }, [baselineBand, baselineRange, chart.chartModel, chart.chartData])
  // 帯だけの行で X 軸が広がるので、軸の書式は帯を重ねた行から決め直す。
  const axisFormatOptions = useMemo(
    () => (chartDataWithBaseline === chart.chartData
      ? chart.chartAxisTickFormatOptions
      : chartAxisTickFormatOptionsForRows(chartDataWithBaseline)),
    [chartDataWithBaseline, chart.chartData, chart.chartAxisTickFormatOptions],
  )
  const formatAxisTimeLabel = useCallback(
    (value: unknown) => formatChartAxisTick(value, timeZone, axisFormatOptions),
    [timeZone, axisFormatOptions],
  )
  const formatTooltipLabel = useCallback(
    (value: unknown) => formatChartTooltipLabel(value, timeZone, axisFormatOptions),
    [timeZone, axisFormatOptions],
  )

  const metricsExport = useMetricsExport({
    vcenterId,
    vcenters,
    metricKey,
    points,
    loading,
    eventSeriesLoading,
    chartEventType,
    eventRateBuckets,
    perfBucketSeconds,
    countByEpochSec: chart.countByEpochSec,
  })

  const runMetricsAutoRefresh = useCallback(() => {
    setBaselineRevision((r) => r + 1)
    invalidateSeriesCache()
    if (graphRangeFollowMode === 'rolling') {
      refreshRollingRange()
      return
    }
    void loadSeries(metricKey, { silent: true })
  }, [
    graphRangeFollowMode,
    invalidateSeriesCache,
    loadSeries,
    metricKey,
    refreshRollingRange,
  ])

  const reloadMetricsSeries = useCallback(() => {
    setBaselineRevision((r) => r + 1)
    invalidateSeriesCache()
    if (graphRangeFollowMode === 'rolling') {
      refreshRollingRange()
      return
    }
    void loadSeries(metricKey)
  }, [graphRangeFollowMode, invalidateSeriesCache, loadSeries, metricKey, refreshRollingRange])

  return {
    timeZone,
    vcenters,
    vcenterId,
    setVcenterId: changeVcenter,
    entityFilter,
    clearEntityFilter,
    applyTimelineCondition,
    metricKeys,
    metricKey,
    setMetricKey: changeMetricKey,
    points,
    metricTotal,
    loading,
    chartResetKey,
    setChartResetKey,
    chartEventType,
    setChartEventType,
    eventTypeOptions,
    rangeParts,
    onGraphRangeFieldsChange,
    applyRollingPreset,
    invalidateSeriesCache,
    loadSeries,
    runMetricsAutoRefresh,
    reloadMetricsSeries,
    loadMetricKeys,
    graphRangeForOverlay,
    eventSeriesLoading,
    snapshotChartGuidelineMs,
    chartGuidelineLabel,
    graphRangeDisplayLabel,
    ...chart,
    chartData: chartDataWithBaseline,
    chartAxisTickFormatOptions: axisFormatOptions,
    formatAxisTimeLabel,
    formatTooltipLabel,
    baselineBand,
    baselineSingleSeriesHint,
    /** 生データが無く、最後に表示した対象の帯だけを出しているときの対象名。 */
    baselineFallbackName: baselineBand && !pickedBaselineTarget && fallbackTarget ? (fallbackTarget.name ?? fallbackTarget.moid) : null,
    ...metricsExport,
  }
}
