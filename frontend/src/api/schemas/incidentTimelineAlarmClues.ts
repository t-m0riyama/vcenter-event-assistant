import { z } from 'zod'

import { isoOffsetDateTimeSchema } from './base'
import {
  timelineConfigChangeSchema,
  timelineNewEventTypeSchema,
  timelineLogScopeSchema,
  timelineOmittedSourceSchema,
  timelineViewItemSchema,
  type IncidentTimelineViewRequest,
} from './incidentTimelineView'

export const incidentTimelineAlarmCluesSchema = z.object({
  alarm_interval_id: z.uuid(),
  vcenter_id: z.uuid(),
  alarm_name: z.string(),
  entity_moid: z.string(),
  entity_name: z.string(),
  entity_type: z.string(),
  from_utc: isoOffsetDateTimeSchema,
  to_utc: isoOffsetDateTimeSchema,
  anchor_utc: isoOffsetDateTimeSchema,
  first_signal: timelineViewItemSchema.nullable().default(null),
  new_event_types: z.array(timelineNewEventTypeSchema).default([]),
  config_changes: z.array(timelineConfigChangeSchema).nullable().default(null),
  config_changes_total: z.number().int().nonnegative().default(0),
  config_change_counts: z.record(z.string(), z.number().int().nonnegative()).default({}),
  config_changes_truncated: z.boolean().default(false),
  omitted_sources: z.array(timelineOmittedSourceSchema).default([]),
  log_scope: timelineLogScopeSchema.nullish(),
  // 配下の対象（Issue #573 の PR E）。クラスタ・データセンターのアラームだけ
  member_scope: z.enum(['cluster', 'datacenter']).nullable().default(null),
  member_entity_types: z.enum(['hosts', 'hosts_and_vms']).nullable().default(null),
  member_first_signal: timelineViewItemSchema.nullable().default(null),
  member_events_truncated: z.boolean().default(false),
  member_events_total: z.number().int().nonnegative().nullable().default(null),
  member_omitted_reason: z.enum(['too_many_events']).nullable().default(null),
  member_config_changes_truncated: z.boolean().default(false),
})

export type IncidentTimelineAlarmClues = z.infer<typeof incidentTimelineAlarmCluesSchema>
export type AlarmClueConditions = Pick<IncidentTimelineViewRequest,
  'min_score' | 'sources' | 'metric_threshold_cpu_pct' | 'metric_threshold_memory_pct'>
export type IncidentTimelineAlarmCluesRequest = AlarmClueConditions & { alarm_interval_id: string }

export function pickAlarmClueConditions(request: IncidentTimelineViewRequest): AlarmClueConditions {
  return {
    min_score: request.min_score,
    sources: request.sources,
    metric_threshold_cpu_pct: request.metric_threshold_cpu_pct,
    metric_threshold_memory_pct: request.metric_threshold_memory_pct,
  }
}
