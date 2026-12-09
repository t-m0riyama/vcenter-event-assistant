import { apiGet } from '../api'
import { entitySummaryResponseSchema, type EntitySummaryResponse } from './schemas'

/** 対象の詳細画面の見出し。登録されていない vCenter は 404（`ApiError`）。 */
export async function getEntitySummary(
  query: { vcenter_id: string; entity_moid: string },
  signal?: AbortSignal,
): Promise<EntitySummaryResponse> {
  const raw = await apiGet<unknown>(`/api/entities/summary?${new URLSearchParams(query)}`, signal)
  return entitySummaryResponseSchema.parse(raw)
}
