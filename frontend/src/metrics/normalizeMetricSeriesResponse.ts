import { parseApiUtcInstantMs } from '../datetime/formatIsoInTimeZone'

export type MetricPoint = {
  sampled_at: string
  value: number
  entity_name: string
  entity_moid: string
  metric_key: string
  vcenter_id: string
}

export type MetricSeriesResponse = {
  points: MetricPoint[]
  total: number
}

function isNonEmptyString(v: unknown): v is string {
  return typeof v === 'string' && v.trim() !== ''
}

function isValidMetricPoint(x: unknown): x is MetricPoint {
  if (!x || typeof x !== 'object') return false
  const p = x as Record<string, unknown>
  const value = p.value
  if (typeof value !== 'number' || !Number.isFinite(value)) return false
  const sampledAt = p.sampled_at
  if (!isNonEmptyString(sampledAt)) return false
  if (Number.isNaN(parseApiUtcInstantMs(sampledAt))) return false
  if (typeof p.entity_name !== 'string') return false
  if (typeof p.entity_moid !== 'string') return false
  if (typeof p.metric_key !== 'string') return false
  if (typeof p.vcenter_id !== 'string') return false
  return true
}

/** API 応答を ``MetricSeriesResponse`` に正規化する（不正ポイントは除外）。 */
export function normalizeMetricSeriesResponse(data: unknown): MetricSeriesResponse {
  if (!data || typeof data !== 'object') {
    return { points: [], total: 0 }
  }
  const o = data as Record<string, unknown>
  const rawPoints = o.points
  const points = Array.isArray(rawPoints)
    ? rawPoints.filter(isValidMetricPoint).map((p) => ({
        sampled_at: p.sampled_at,
        value: p.value,
        entity_name: p.entity_name,
        entity_moid: p.entity_moid,
        metric_key: p.metric_key,
        vcenter_id: p.vcenter_id,
      }))
    : []
  const totalRaw = o.total
  const total = typeof totalRaw === 'number' && Number.isFinite(totalRaw) ? totalRaw : 0
  return { points, total }
}

/**
 * 点の上限で、条件に合う点の一部が応答に入っていないか。正規化で除いた不正な点は、届いているので欠けに数えない
 * （除いた後の点の数と件数を比べると、上限に達していなくても欠けたことになる）。
 */
export function isSeriesResponseTruncated(data: unknown, total: number): boolean {
  const raw = data && typeof data === 'object' ? (data as Record<string, unknown>).points : null
  return total > (Array.isArray(raw) ? raw.length : 0)
}
