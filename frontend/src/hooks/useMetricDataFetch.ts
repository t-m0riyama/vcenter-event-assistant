import { useCallback, useEffect, useRef, useState } from 'react'
import { apiGet } from '../api'
import type { VCenter } from '../api/schemas'
import { asArray } from '../utils/asArray'
import { toErrorMessage } from '../utils/errors'
import { resolveMetricsGraphRange } from '../datetime/graphRange'
import { computeEventRateOverlayRange } from '../metrics/computeEventRateOverlayRange'
import {
  fetchMetricKeysForVcenter,
  pickMetricKeyAfterFetch,
} from '../metrics/fetchMetricKeys'
import {
  isSeriesResponseTruncated,
  normalizeMetricSeriesResponse,
  type MetricPoint,
} from '../metrics/normalizeMetricSeriesResponse'
import { mergeMetricKeyOptions } from '../metrics/knownMetricKeys'

const EMPTY_POINTS: MetricPoint[] = []

export interface UseMetricDataFetchOptions {
  vcenterId: string
  entityMoid?: string
  metricKey: string
  rangeFromInput: string
  rangeToInput: string
  timeZone: string
  perfBucketSeconds: number
  chartEventType: string
  onError: (e: string | null) => void
}

/** vCenter・メトリクス系列・イベントレート overlay を API から取得する。 */
export function useMetricDataFetch(options: UseMetricDataFetchOptions) {
  const {
    vcenterId,
    entityMoid,
    metricKey,
    rangeFromInput,
    rangeToInput,
    timeZone,
    perfBucketSeconds,
    chartEventType,
    onError,
  } = options

  const [vcenters, setVcenters] = useState<VCenter[]>([])
  const [metricKeys, setMetricKeys] = useState<string[]>(() => mergeMetricKeyOptions([]))
  const entityScope = entityMoid ? JSON.stringify([vcenterId, entityMoid]) : ''
  const [series, setSeries] = useState<{
    entityScope: string
    /** 取得したときの vCenter と指標（応答が空でも、どの条件の結果か分かるように持つ）。 */
    vcenterId: string
    metricKey: string
    /** 期間を指定して取得したか（点の上限が変わる）。 */
    ranged: boolean
    points: MetricPoint[]
    total: number | null
    /** 点の上限で一部の点が欠けているか。 */
    truncated: boolean
  } | null>(null)
  const currentSeries = series?.entityScope === entityScope ? series : null
  const points = currentSeries?.points ?? EMPTY_POINTS
  const metricTotal = currentSeries?.total ?? null
  const pointsTruncated = currentSeries?.truncated ?? false
  const pointsLoadedFor = currentSeries
    ? { vcenterId: currentSeries.vcenterId, metricKey: currentSeries.metricKey, ranged: currentSeries.ranged }
    : null
  const [loading, setLoading] = useState(false)
  const [eventRateBuckets, setEventRateBuckets] = useState<
    Array<{ bucket_start: string; count: number }> | null
  >(null)
  const [eventSeriesLoading, setEventSeriesLoading] = useState(false)

  const metricKeyRef = useRef(metricKey)
  metricKeyRef.current = metricKey
  const loadSeriesGenerationRef = useRef(0)
  const eventRateGenerationRef = useRef(0)

  useEffect(() => {
    void apiGet<unknown>('/api/vcenters')
      .then((v) => {
        setVcenters(asArray<VCenter>(v))
      })
      .catch((e) => onError(toErrorMessage(e)))
  }, [onError])

  const loadMetricKeys = useCallback(async (preferred?: string, observed = false): Promise<string> => {
    let keys: string[]
    let requestedKey = preferred
    try {
      keys = await fetchMetricKeysForVcenter(vcenterId)
    } catch (e) {
      onError(toErrorMessage(e))
      keys = mergeMetricKeyOptions([])
      if (!observed) requestedKey = undefined
    }
    // 上位 VM の応答に実測値がある指標は、一覧に無くても選べる。
    if (observed && requestedKey && !keys.includes(requestedKey)) {
      keys = [...keys, requestedKey].sort((a, b) => a.localeCompare(b))
    }
    const nextKey = requestedKey && keys.includes(requestedKey)
      ? requestedKey
      : pickMetricKeyAfterFetch(metricKeyRef.current, keys)
    setMetricKeys(keys)
    return nextKey
  }, [vcenterId, onError])

  const loadSeries = useCallback(
    async (overrideKey?: string, fetchOptions?: { silent?: boolean }): Promise<boolean> => {
      const generation = ++loadSeriesGenerationRef.current
      const silent = fetchOptions?.silent === true
      const graphRange = resolveMetricsGraphRange(rangeFromInput, rangeToInput, timeZone)
      if (graphRange.mode === 'invalid') {
        if (generation !== loadSeriesGenerationRef.current) return false
        onError(graphRange.message)
        setSeries(null)
        setLoading(false)
        return false
      }
      const key = (overrideKey ?? metricKey).trim()
      if (!key) {
        if (generation !== loadSeriesGenerationRef.current) return false
        onError(null)
        setSeries(null)
        setLoading(false)
        return false
      }
      if (!silent) setLoading(true)
      onError(null)
      try {
        const limit = graphRange.mode === 'range' ? '10000' : '500'
        const q = new URLSearchParams({ metric_key: key, limit })
        if (vcenterId) q.set('vcenter_id', vcenterId)
        if (entityMoid) q.set('entity_moid', entityMoid)
        if (graphRange.mode === 'range') {
          q.set('from', graphRange.from)
          q.set('to', graphRange.to)
        }
        const data = await apiGet<unknown>(`/api/metrics?${q.toString()}`)
        if (generation !== loadSeriesGenerationRef.current) return false
        const normalized = normalizeMetricSeriesResponse(data)
        setSeries({
          entityScope, vcenterId, metricKey: key, ranged: graphRange.mode === 'range',
          points: normalized.points, total: normalized.total, truncated: isSeriesResponseTruncated(data, normalized.total),
        })
        return true
      } catch (e) {
        if (generation !== loadSeriesGenerationRef.current) return false
        onError(toErrorMessage(e))
        return false
      } finally {
        if (generation === loadSeriesGenerationRef.current) {
          setLoading(false)
        }
      }
    },
    [vcenterId, entityMoid, entityScope, metricKey, onError, rangeFromInput, rangeToInput, timeZone],
  )

  useEffect(() => {
    const et = chartEventType.trim()
    if (!et || points.length === 0) {
      setEventRateBuckets(null)
      setEventSeriesLoading(false)
      return
    }
    const graphRange = resolveMetricsGraphRange(rangeFromInput, rangeToInput, timeZone)
    if (graphRange.mode === 'invalid') {
      setEventRateBuckets(null)
      setEventSeriesLoading(false)
      return
    }
    const generation = ++eventRateGenerationRef.current
    setEventSeriesLoading(true)
    void (async () => {
      const bounds = computeEventRateOverlayRange(graphRange, points, perfBucketSeconds)
      if (!bounds) {
        if (generation === eventRateGenerationRef.current) {
          setEventRateBuckets(null)
          setEventSeriesLoading(false)
        }
        return
      }
      const { from, to } = bounds
      try {
        const q = new URLSearchParams({
          event_type: et,
          from,
          to,
          bucket_seconds: String(perfBucketSeconds),
        })
        if (vcenterId) q.set('vcenter_id', vcenterId)
        const data = await apiGet<{
          buckets?: Array<{ bucket_start: string; count: number }>
        }>(`/api/events/rate-series?${q.toString()}`)
        if (generation !== eventRateGenerationRef.current) return
        setEventRateBuckets(Array.isArray(data.buckets) ? data.buckets : [])
        onError(null)
      } catch (e) {
        if (generation !== eventRateGenerationRef.current) return
        setEventRateBuckets(null)
        onError(toErrorMessage(e))
      } finally {
        if (generation === eventRateGenerationRef.current) {
          setEventSeriesLoading(false)
        }
      }
    })()
  }, [points, chartEventType, vcenterId, perfBucketSeconds, onError, rangeFromInput, rangeToInput, timeZone])

  return {
    vcenters,
    metricKeys,
    points,
    metricTotal,
    pointsTruncated,
    pointsLoadedFor,
    loading,
    eventRateBuckets,
    eventSeriesLoading,
    loadMetricKeys,
    loadSeries,
  }
}
