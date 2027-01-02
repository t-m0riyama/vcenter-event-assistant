import { z } from 'zod'

export const eventPatternLevelSchema = z.enum(['critical', 'error', 'warning'])

export const eventPatternSchema = z.object({
  id: z.string(),
  title: z.string(),
  description: z.string(),
  level: eventPatternLevelSchema,
  // 'repeat'・'sequence'・'occurrence'。種類が増えても一覧を読めなくならないよう文字列で受ける。
  kind: z.string(),
  steps: z.array(z.object({ event_types: z.array(z.string()) })),
  within_minutes: z.number().int().min(1).max(1440),
  min_count: z.number().int().min(2).nullable(),
  subject: z.literal('device').nullable().default(null),
})
export type EventPattern = z.infer<typeof eventPatternSchema>

export const eventPatternsResponseSchema = z.array(eventPatternSchema)
export type EventPatternsResponse = z.infer<typeof eventPatternsResponseSchema>

/** 検知の記録の 1 行（``GET /api/event-patterns/history``、Issue #574）。 */
export const detectionRecordSchema = z.object({
  id: z.number().int(),
  pattern_id: z.string(),
  title: z.string(),
  // 組み込みに無くなったパターンは null。値が増えても一覧を読めなくならないよう文字列で受ける。
  level: z.string().nullish(),
  unit_kind: z.string(),
  subject_key: z.string(),
  device_id: z.string().nullish(),
  entity_type: z.string().nullish(),
  name: z.string(),
  first_utc: z.string(),
  last_utc: z.string(),
  event_count: z.number().int(),
  host_count: z.number().int().nullish(),
  host_overflow: z.boolean().default(false),
})
export type DetectionRecord = z.infer<typeof detectionRecordSchema>

export const detectionHistoryPageSchema = z.object({
  // 'recorded' か 'not_recorded'。理由は 'disabled'・'no_cursor'・'stale'。知らない値は画面が「記録していない」として扱う。
  status: z.string(),
  reason: z.string().nullish(),
  recorded_since: z.string().nullish(),
  window_days: z.number().int().nullish(),
  // 記録の始まりが recorded_since より遅いパターン（Issue #575）。まだ記録していないものは null。
  later_starts: z.array(z.object({
    pattern_id: z.string(), title: z.string(), recorded_since: z.string().nullable(),
  })).default([]),
  items: z.array(detectionRecordSchema),
  next_cursor: z.string().nullish(),
})
export type DetectionHistoryPage = z.infer<typeof detectionHistoryPageSchema>
