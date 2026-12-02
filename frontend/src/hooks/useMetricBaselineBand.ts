import { useEffect, useState } from 'react'
import { apiGet } from '../api'
import {
  metricBaselineResponseSchema,
  type MetricBaselineResponse,
} from '../api/schemas/metrics'
import type { BaselineRange, BaselineTarget } from '../metrics/metricBaselineBand'

type Loaded = { key: string; data: MetricBaselineResponse }

/**
 * 平常の帯（`GET /api/metrics/baseline`）を取得する。帯は任意の情報なので、失敗は黙って「帯なし」にする。
 * `refreshRevision` が変わると再取得する。
 */
export function useMetricBaselineBand(
  target: BaselineTarget | null,
  metricKey: string,
  range: BaselineRange | null,
  refreshRevision = 0,
): MetricBaselineResponse | null {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const matchKey =
    target && range
      ? `${target.vcenterId}|${target.moid}|${metricKey}|${range.from}|${range.to}`
      : null
  const requestKey = matchKey ? `${matchKey}|${refreshRevision}` : null
  const query =
    target && range
      ? new URLSearchParams({
          vcenter_id: target.vcenterId,
          entity_moid: target.moid,
          metric_key: metricKey,
          from: range.from,
          to: range.to,
        }).toString()
      : null

  useEffect(() => {
    if (!matchKey || !query) return
    let cancelled = false
    void apiGet<unknown>(`/api/metrics/baseline?${query}`)
      .then((raw) => {
        if (cancelled) return
        const parsed = metricBaselineResponseSchema.safeParse(raw)
        if (parsed.success) setLoaded({ key: matchKey, data: parsed.data })
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [matchKey, query, requestKey])

  if (!matchKey || !loaded || loaded.key !== matchKey) return null
  const { data } = loaded
  return data.enabled && data.points.length > 0 ? data : null
}
