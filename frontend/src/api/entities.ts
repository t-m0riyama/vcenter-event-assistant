import { apiGet } from '../api'
import {
  entityAlertsResponseSchema,
  entitySummaryResponseSchema,
  normalizeEventListPayload,
  type EventRow,
  type EntityAlertsResponse,
  type EntitySummaryResponse,
} from './schemas'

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
