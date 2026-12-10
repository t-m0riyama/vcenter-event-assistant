import { apiGet } from '../api'
import {
  metricBaselineResponseSchema,
  metricCatalogResponseSchema,
  type MetricBaselineResponse,
  type MetricCatalogResponse,
} from './schemas/metrics'
import { entityIncidentsSchema, type EntityIncidents } from './schemas/incidents'
import {
  normalizeMetricSeriesResponse,
  type MetricSeriesResponse,
} from '../metrics/normalizeMetricSeriesResponse'
import {
  entityAlertsResponseSchema,
  entitySummaryResponseSchema,
  normalizeEventListPayload,
  type EventRow,
  type EntityAlertsResponse,
  type EntitySummaryResponse,
} from './schemas'

/** 対象を写したイベントか通知を紐付けたインシデント（解決済みを含む、更新の新しい順）。登録されていない vCenter は 404。 */
export async function getEntityIncidents(
  query: { vcenter_id: string; entity_moid: string; limit: number; offset: number },
  signal?: AbortSignal,
): Promise<EntityIncidents> {
  const params = new URLSearchParams({ ...query, limit: String(query.limit), offset: String(query.offset) })
  const raw = await apiGet<unknown>(`/api/entities/incidents?${params}`, signal)
  return entityIncidentsSchema.parse(raw)
}

/** 対象の発火中のアラート。登録されていない vCenter は 404（`ApiError`）。 */
export async function getEntityAlerts(
  query: { vcenter_id: string; entity_moid: string },
  signal?: AbortSignal,
): Promise<EntityAlertsResponse> {
  const raw = await apiGet<unknown>(`/api/entities/alerts?${new URLSearchParams(query)}`, signal)
  return entityAlertsResponseSchema.parse(raw)
}

/** 詳細画面の「直近のイベント」で読む件数（新しい順）。種類の内訳もこの行から数える。 */
export const ENTITY_EVENTS_LIMIT = 50

/**
 * 対象のイベント（`GET /api/events` の `entity_moid`。主な対象と関連する対象、期間は `[from, to)`）。
 * 新しい順に ``ENTITY_EVENTS_LIMIT`` 件と、条件に合う全体の件数を返す。
 */
export async function getEntityEvents(
  query: { vcenter_id: string; entity_moid: string; from: string; to: string; min_score: number },
  signal?: AbortSignal,
): Promise<{ items: EventRow[]; total: number }> {
  const params = new URLSearchParams({ ...query, min_score: String(query.min_score), limit: String(ENTITY_EVENTS_LIMIT), offset: '0' })
  const { items, total } = normalizeEventListPayload(await apiGet<unknown>(`/api/events?${params}`, signal))
  return { items, total }
}

/** 対象の詳細画面の見出し。登録されていない vCenter は 404（`ApiError`）。 */
export async function getEntitySummary(
  query: { vcenter_id: string; entity_moid: string },
  signal?: AbortSignal,
): Promise<EntitySummaryResponse> {
  const raw = await apiGet<unknown>(`/api/entities/summary?${new URLSearchParams(query)}`, signal)
  return entitySummaryResponseSchema.parse(raw)
}

/** 指標の一覧（`GET /api/metrics/catalog`）。詳細画面は、種類に合う既定の指標がカタログにあるかを見る。 */
export async function getMetricCatalog(signal?: AbortSignal): Promise<MetricCatalogResponse> {
  return metricCatalogResponseSchema.parse(await apiGet<unknown>('/api/metrics/catalog', signal))
}

/** 対象の 1 つの指標の値（`GET /api/metrics`。古い順に ``limit`` 件まで、期間は `[from, to]`）。 */
export async function getEntityMetricSeries(
  query: { vcenter_id: string; entity_moid: string; metric_key: string; from: string; to: string; limit: number },
  signal?: AbortSignal,
): Promise<MetricSeriesResponse> {
  const params = new URLSearchParams({
    metric_key: query.metric_key, vcenter_id: query.vcenter_id, entity_moid: query.entity_moid,
    from: query.from, to: query.to, limit: String(query.limit),
  })
  return normalizeMetricSeriesResponse(await apiGet<unknown>(`/api/metrics?${params}`, signal))
}

/** 対象の 1 つの指標の平常の帯（`GET /api/metrics/baseline`）。 */
export async function getMetricBaseline(
  query: { vcenter_id: string; entity_moid: string; metric_key: string; from: string; to: string },
  signal?: AbortSignal,
): Promise<MetricBaselineResponse> {
  return metricBaselineResponseSchema.parse(await apiGet<unknown>(`/api/metrics/baseline?${new URLSearchParams(query)}`, signal))
}
