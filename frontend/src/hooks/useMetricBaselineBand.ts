import { useEffect, useState } from 'react'
import { apiGet } from '../api'
import {
  metricBaselineResponseSchema,
  type MetricBaselineResponse,
} from '../api/schemas/metrics'
import type { BaselineRange, BaselineTarget } from '../metrics/metricBaselineBand'

type Loaded = { key: string; targetKey: string; data: MetricBaselineResponse }

/**
 * 平常の帯（`GET /api/metrics/baseline`）を取得する。帯は任意の情報なので、失敗は黙って「帯なし」にする。
 * `refreshRevision` が変わると再取得する。期間だけが変わったときは、届くまで前の帯を返す。
 */
export function useMetricBaselineBand(
  target: BaselineTarget | null,
  metricKey: string,
  range: BaselineRange | null,
  refreshRevision = 0,
): MetricBaselineResponse | null {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const targetKey = target ? `${target.vcenterId}|${target.moid}|${metricKey}` : null
  const matchKey = targetKey && range ? `${targetKey}|${range.from}|${range.to}` : null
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
        if (parsed.success && targetKey) setLoaded({ key: matchKey, targetKey, data: parsed.data })
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [matchKey, targetKey, query, requestKey])

  // 期間だけが動いたとき（自動更新・直近の点に追従）は、新しい応答が届くまで前の帯を残し、表示を揺らさない。
  // 系列・vCenter・指標が変わったときは前の帯を出さない。
  if (!matchKey || !loaded || loaded.targetKey !== targetKey) return null
  const { data } = loaded
  return data.enabled && data.points.length > 0 ? data : null
}
