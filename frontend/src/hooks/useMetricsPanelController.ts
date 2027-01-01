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
import {
  chartPeak as findChartPeak,
  metricTargetKind,
  moidTargetKind,
  targetCandidatesFromPoints,
  type MetricTarget,
  type MetricTargetChoice,
  type MetricTargetKind,
  type MetricTargetOption,
} from '../metrics/metricTarget'
import { pickDefaultMetricKey } from '../metrics/knownMetricKeys'
import { truncatedPointsNotice } from '../metrics/truncatedPointsNotice'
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
  timelineEntityLabel,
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
  /** 対象の絞り込み（Issue #548 で VM とホストを選べるようにした）。種類の違う指標へ替えたら外す。 */
  const [entityFilter, setEntityFilter] = useState<MetricTarget | null>(null)
  const entityMoid = entityFilter?.moid ?? ''
  const entityKind = entityFilter?.kind ?? null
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
    onGraphRangeFieldsChange: changeGraphRangeFields,
    applyRollingPreset: applyRollingPresetRange,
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
    pointsLoadedFor,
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

  /**
   * グラフで選んだ時刻（Issue #548）。選んだときの vCenter・指標・対象を鍵に持ち、鍵が変わったら外す。
   * 期間は鍵に入れない（直近 N 時間の自動更新で期間が進んでも保つ）。利用者が期間を替えたときと、自動更新で
   * X 軸の範囲の外に出たとき（下の `xDomain`）に外す。
   */
  /** 表示している点が、今の vCenter と指標で読み込んだものか（替えた直後と、替えた先の取得の失敗のあとは偽）。 */
  const loadedForCurrent = pointsLoadedFor?.vcenterId === vcenterId && pointsLoadedFor.metricKey === metricKey
  /** 点の上限で、条件に合う点の一部が欠けているか。 */
  const pointsTruncated = metricTotal !== null && metricTotal > points.length
  /**
   * 点が欠けたことの知らせ（Issue #563）。今の vCenter・指標で読み込んだ点のときだけ出す。再読み込みの間も、点が
   * 残っている間は出したままにする（消して出し直すとグラフの位置が動く）。期間の有無は取得したときのもので決める
   * （期間を替えた先の取得に失敗すると、前の期間の点が残る）。
   */
  const truncationNotice = loadedForCurrent && pointsTruncated
    ? truncatedPointsNotice({ ranged: pointsLoadedFor.ranged, metricKey, vcenterId, entityMoid })
    : null
  const pickKey = JSON.stringify([vcenterId, metricKey, entityMoid])
  const [picked, setPicked] = useState<{ ms: number; key: string } | null>(null)
  const pickTime = useCallback((ms: number | null) => {
    // 前の条件の点が残っているあいだの点は受け付けない（今の条件の鍵で覚えると、読み込みが済んだあとに出てくる）。
    if (ms !== null && !loadedForCurrent) return
    setPicked(ms === null || !Number.isFinite(ms) ? null : { ms, key: pickKey })
  }, [loadedForCurrent, pickKey, setPicked])
  const onGraphRangeFieldsChange: typeof changeGraphRangeFields = (next) => {
    setPicked(null)
    changeGraphRangeFields(next)
  }
  const applyRollingPreset: typeof applyRollingPresetRange = (durationMs) => {
    setPicked(null)
    applyRollingPresetRange(durationMs)
  }

  if (appliedSnapshot.item !== snapshotItem || appliedSnapshot.nonce !== snapshotNonce) {
    setAppliedSnapshot({ item: snapshotItem, nonce: snapshotNonce })
    // 期間が替わるので、前に選んだ時刻は使わない
    setPicked(null)
    // タイムラインから開く対象は VM（負荷の高い VM）。moid の形で見分けられなければ、これまでどおり VM として扱う
    setEntityFilter(replay?.entityMoid
      ? { moid: replay.entityMoid, name: replay.entityName, kind: moidTargetKind(replay.entityMoid) ?? 'vm' }
      : null)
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
    setMetricKey(pickDefaultMetricKey(metricKeys))
  }

  /** 「タイムラインの条件を使う」を押した回数。同じ条件でも系列を読み直すため、系列の取得の effect に混ぜる。 */
  const [timelineApplyNonce, setTimelineApplyNonce] = useState(0)
  /**
   * vCenter を替えて対象を写したときの、まだ決まっていない結果（Issue #548）。系列の取得の effect が指標を選び直したら、
   * 対象を保てたか（`result`）外したか（`dropped`）で `resolve` する。
   */
  const pendingCopyRef = useRef<{
    result: TimelineCopyResult
    dropped: TimelineCopyResult
    resolve: (settled: TimelineCopyResult) => void
  } | null>(null)
  /**
   * タイムラインで読み込んでいる期間・vCenter・対象を写して読み込む（Issue #549）。
   * - 期間: タイムラインの端点で固定する（直近 N 時間の追従はやめる）。欄は分単位なので、始まりは分に切り捨て、
   *   終わりはタイムラインの終わり（含まない）の 1ms 前の分（その分の 59 秒まで）にする。
   * - 対象: 「タイムラインと同じ条件にする」。グラフの対象の絞り込みは同じ種類の指標と組で使う（`changeMetricKey` は
   *   種類の違う指標で対象を外す）ので、VM の moid（`vm-`）で今の指標が VM の指標（`vm.`）のとき、またはホストの moid
   *   （`host-`）で今の指標がホストの指標（`host.`）のときだけ写す（ホストは Issue #548 で広げた）。
   *   それ以外は対象の絞り込みを外して理由を言う。
   * - 指標・イベント種別は変えない。前の縦線（スナップショットなど）は外す。
   */
  const applyTimelineCondition = useCallback((condition: SharedTimelineCondition): TimelineCopyResult => {
    const wasRolling = graphRangeFollowMode === 'rolling'
    const sameVcenter = condition.vcenterId === vcenterId
    const targetKind = moidTargetKind(condition.entityMoid)
    const copyTarget = targetKind !== null && targetKind === metricTargetKind(metricKey)
    applyFixedRange(condition.from, timelineEndInclusive(condition.to))
    setVcenterId(condition.vcenterId)
    setEntityFilter(copyTarget && condition.entityMoid && targetKind
      ? { moid: condition.entityMoid, name: condition.entity || condition.entityMoid, kind: targetKind }
      : null)
    setPicked(null)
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
        reason: targetKind ? '今の指標では絞れない' : undefined,
      })
      if (note) notes.push(note)
    }
    if (condition.anchor) notCopied.push('起点')
    if (wasRolling) notes.push('期間を固定し、直近の自動の追従を止めました')
    // vCenter が替わると、その vCenter の指標の一覧から選び直す（今の指標が無ければ最初の指標）ので、同じときだけ言う
    if (sameVcenter && metricKey) notes.push('指標は今のまま')
    const result: TimelineCopyResult = { copied, notCopied, notes }
    if (sameVcenter || !copyTarget) {
      pendingCopyRef.current = null
      return result
    }
    // vCenter が替わると、指標を選び直してからでないと対象を保てるか分からない。選び直した指標の種類が違えば
    // 系列の取得の effect が対象を外すので、そこで決まった結果を `settled` で返す
    let resolve: (settled: TimelineCopyResult) => void = () => {}
    const settled = new Promise<TimelineCopyResult>((r) => { resolve = r })
    pendingCopyRef.current = {
      result,
      resolve,
      dropped: {
        copied: copied.filter((item) => item !== '対象'),
        notCopied: [...notCopied, '対象'],
        notes: [
          ...notes,
          `vCenter を替えて選び直した指標ではタイムラインの対象（${timelineEntityLabel(condition)}）を絞れないため、対象の絞り込みを外しました`,
        ],
      },
    }
    return { ...result, settled }
  }, [applyFixedRange, entityFilter, graphRangeFollowMode, invalidateSeriesCache, metricKey, vcenterId, setPicked])

  const clearEntityFilter = () => setEntityFilter(null)
  const changeMetricKey = (key: string) => {
    setMetricKey(key)
    if (entityFilter && metricTargetKind(key) !== entityFilter.kind) clearEntityFilter()
  }
  const changeVcenter = (value: string) => {
    setVcenterId(value)
    clearEntityFilter()
  }

  /**
   * 対象の候補（Issue #548）。対象で絞っていないときに、今の vCenter・指標で読み込んだ点から作る（点が 0 件なら
   * 候補も空にする）。絞っている間は前の候補を残す（ほかの対象へ切り替えられるように）。vCenter と対象の種類が
   * 同じ間だけ使う。点が表示の上限で切れていれば（条件一致の件数が点の数より多い）、候補は一部だと示す。
   */
  const targetKind = metricTargetKind(metricKey)
  const freshCandidates = useMemo(
    () => (vcenterId && targetKind && !entityMoid && loadedForCurrent
      ? {
          options: targetCandidatesFromPoints(points, { vcenterId, metricKey }) ?? [],
          partial: pointsTruncated,
        }
      : null),
    [points, pointsTruncated, vcenterId, metricKey, targetKind, entityMoid, loadedForCurrent],
  )
  const [candidates, setCandidates] = useState<{
    vcenterId: string
    kind: MetricTargetKind
    options: MetricTargetOption[]
    partial: boolean
    /** 作った元（`freshCandidates`）。元が替わったときだけ置き換える。 */
    source: object
  } | null>(null)
  if (freshCandidates && targetKind && candidates?.source !== freshCandidates) {
    setCandidates({ vcenterId, kind: targetKind, ...freshCandidates, source: freshCandidates })
  }
  const targetChoice = useMemo((): MetricTargetChoice => {
    if (!vcenterId && !entityFilter) return { status: 'needs-vcenter', options: [] }
    if (!targetKind && !entityFilter) return { status: 'unsupported-metric', options: [] }
    const usable = candidates && candidates.vcenterId === vcenterId && candidates.kind === targetKind ? candidates : null
    const known = usable?.options ?? []
    // タイムラインから写した対象などは、候補に無くても選んでいる対象として出す
    const options = entityFilter && !known.some((o) => o.moid === entityFilter.moid)
      ? [...known, { moid: entityFilter.moid, name: entityFilter.name }]
      : known
    return usable?.partial ? { status: 'ready', options, partial: true } : { status: 'ready', options }
  }, [vcenterId, targetKind, entityFilter, candidates])
  const selectTarget = (moid: string) => {
    const option = moid ? targetChoice.options.find((o) => o.moid === moid) : undefined
    if (!option || !targetKind) {
      clearEntityFilter()
      return
    }
    setEntityFilter({ moid: option.moid, name: option.name, kind: targetKind })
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
        const pendingCopy = pendingCopyRef.current
        pendingCopyRef.current = null
        // 対象の絞り込みは同じ種類の指標と組で使う（`changeMetricKey` と同じ）。選び直した指標の種類が違えば
        // 対象を外し、外したあとの描画でもう一度読む（VM の moid で VM 以外の指標を取ると空のグラフになる）
        if (entityMoid && metricTargetKind(key) !== entityKind) {
          pendingCopy?.resolve(pendingCopy.dropped)
          setEntityFilter(null)
          return
        }
        pendingCopy?.resolve(pendingCopy.result)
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
  }, [vcenterId, entityMoid, entityKind, metricKey, loadSeries, loadMetricKeys, rangeParts, pendingMetricKey, observedMetric, timelineApplyNonce])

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
  /**
   * 選んだ時刻は、X 軸の範囲（表示する行の最初から最後まで）の中にある間だけ使う。直近 N 時間の自動更新で範囲が
   * 進み、選んだ時刻が範囲の外に出たら、選んだ時刻（とタイムラインへのリンク）を外す。外した時刻は戻さない。
   * 行が無い間（読み込み中・0 件）は決めない。
   */
  const xDomain = useMemo(() => {
    if (chartDataWithBaseline.length === 0) return null
    let min = Infinity
    let max = -Infinity
    for (const row of chartDataWithBaseline) {
      if (row.tMs < min) min = row.tMs
      if (row.tMs > max) max = row.tMs
    }
    return { min, max }
  }, [chartDataWithBaseline])
  // 鍵（vCenter・指標・対象）が変わったら、隠すだけでなく選択そのものを外す（元の条件に戻しても戻らない）。
  if (picked && picked.key !== pickKey) setPicked(null)
  const pickedForKey = picked && picked.key === pickKey ? picked.ms : null
  if (pickedForKey !== null && xDomain && (pickedForKey < xDomain.min || pickedForKey > xDomain.max)) {
    setPicked(null)
  }
  // 前の条件の点が残っているあいだに押した点も、今の vCenter の時刻として出さない（最大値と同じ理由）。
  const pickedTimeMs = loadedForCurrent && pickedForKey !== null && (!xDomain || (pickedForKey >= xDomain.min && pickedForKey <= xDomain.max))
    ? pickedForKey
    : null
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

  // vCenter や指標を替えた直後（と、替えた先の取得が失敗したあと）は、前の条件の点がグラフに残る。
  // その最大値を今の vCenter のタイムラインへのリンクにすると、無関係な時間帯を開くので、今の条件で
  // 読み込んだ点のときだけ出す。
  const chartPeak = useMemo(
    () => (loadedForCurrent ? findChartPeak(chart.chartModel, chart.hiddenSeriesDataKeys) : null),
    [chart.chartModel, chart.hiddenSeriesDataKeys, loadedForCurrent],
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
    targetChoice,
    selectTarget,
    pickedTimeMs,
    pickTime,
    chartPeak,
    applyTimelineCondition,
    metricKeys,
    metricKey,
    setMetricKey: changeMetricKey,
    points,
    metricTotal,
    truncationNotice,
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
