import { z } from 'zod'

/** `GET /api/alarms/history` の応答（アラーム区間の 1 ページ）。 */
const severitySchema = z.enum(['red', 'yellow'])

export const alarmIntervalSchema = z.object({
  id: z.string(),
  vcenter_id: z.string(),
  vcenter_name: z.string(),
  alarm_key: z.string(),
  alarm_name: z.string(),
  alarm_moid: z.string(),
  entity_name: z.string(),
  entity_moid: z.string(),
  entity_type: z.string(),
  triggered_at: z.string(),
  last_triggered_at: z.string(),
  first_seen_at: z.string(),
  last_seen_at: z.string(),
  ended_at: z.string().nullable(),
  end_reason: z.enum(['cleared', 'unknown']).nullable(),
  gap_count: z.number(),
  max_severity: severitySchema,
  last_severity: severitySchema,
  acknowledged: z.boolean().nullable(),
  state: z.enum(['open', 'open_unknown', 'cleared', 'unknown']),
})

export const alarmHistoryPageSchema = z.object({
  items: z.array(alarmIntervalSchema),
  next_cursor: z.string().nullable(),
  red_count: z.number().nullable(),
  yellow_count: z.number().nullable(),
})

export type AlarmInterval = z.infer<typeof alarmIntervalSchema>
export type AlarmHistoryPage = z.infer<typeof alarmHistoryPageSchema>
export type AlarmSeverity = z.infer<typeof severitySchema>

export const parseAlarmHistoryPage = (value: unknown): AlarmHistoryPage => alarmHistoryPageSchema.parse(value)

/**
 * 解消の時刻の幅（最後に確認した時刻 〜 消えたと分かった時刻）を 1 つの時刻として扱う上限。
 * 取得の間隔（120 秒）の 2 倍。これを超える幅は「この間に解消」として扱う。
 */
export const ALARM_NARROW_CLEAR_WINDOW_MS = 2 * 120_000
