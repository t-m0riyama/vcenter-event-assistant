import { z } from 'zod'
import { observationStatusSchema } from './observation'

/** アラームの vCenter ごとの取得状態と件数（``/api/alarms/summary``・``/api/alarms/active`` で共通）。 */
export const alarmSourceSchema = z.object({
  vcenter_id: z.string(),
  vcenter_name: z.string(),
  status: observationStatusSchema,
  last_success_at: z.string().nullable(),
  red_count: z.number().nullable(),
  yellow_count: z.number().nullable(),
})

/** ``GET /api/alarms/active`` の応答。タイムラインの「現在のアラーム」と概要の「対処が必要なもの」で使う。 */
export const activeAlarmsSchema = z.object({
  vcenters: z.array(alarmSourceSchema),
  items: z.array(z.object({
    vcenter_id: z.string(),
    alarm_key: z.string(),
    alarm_name: z.string().nullable(),
    alarm_moid: z.string(),
    entity_name: z.string().nullable(),
    entity_moid: z.string(),
    entity_type: z.string(),
    severity: z.enum(['red', 'yellow']),
    triggered_at: z.string(),
    acknowledged: z.boolean().nullable(),
  })),
  next_cursor: z.string().nullable(),
})

export type AlarmSource = z.infer<typeof alarmSourceSchema>
export type ActiveAlarms = z.infer<typeof activeAlarmsSchema>

export const parseActiveAlarms = (value: unknown): ActiveAlarms => activeAlarmsSchema.parse(value)
