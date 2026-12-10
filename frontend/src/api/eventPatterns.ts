import { apiGet } from '../api'
import { detectionHistoryPageSchema, eventPatternsResponseSchema, type DetectionHistoryPage } from './schemas/eventPatterns'

/** パターンの題（``GET /api/event-patterns``）。知らない ID は null。 */
export async function getEventPatternTitle(patternId: string, signal?: AbortSignal): Promise<string | null> {
  const catalog = eventPatternsResponseSchema.parse(await apiGet<unknown>('/api/event-patterns', signal))
  return catalog.find((p) => p.id === patternId)?.title ?? null
}

/** 対象の障害パターンの検知の記録（終わりの新しい順、50 件ずつ。Issue #574）。登録されていない vCenter は 404。 */
export async function getDetectionHistory(
  query: { vcenter_id: string; entity_moid: string; pattern?: string | null; cursor?: string | null },
  signal?: AbortSignal,
): Promise<DetectionHistoryPage> {
  const params = new URLSearchParams({ vcenter_id: query.vcenter_id, entity_moid: query.entity_moid })
  if (query.pattern) params.set('pattern', query.pattern)
  if (query.cursor) params.set('cursor', query.cursor)
  const raw = await apiGet<unknown>(`/api/event-patterns/history?${params}`, signal)
  return detectionHistoryPageSchema.parse(raw)
}
