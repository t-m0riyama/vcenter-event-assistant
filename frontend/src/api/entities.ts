import { apiGet } from '../api'
import {
  entityAlertsResponseSchema,
  entitySummaryResponseSchema,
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

/** 対象の詳細画面の見出し。登録されていない vCenter は 404（`ApiError`）。 */
export async function getEntitySummary(
  query: { vcenter_id: string; entity_moid: string },
  signal?: AbortSignal,
): Promise<EntitySummaryResponse> {
  const raw = await apiGet<unknown>(`/api/entities/summary?${new URLSearchParams(query)}`, signal)
  return entitySummaryResponseSchema.parse(raw)
}
