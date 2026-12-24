import { z } from 'zod'
import { diagnosticRunSchema } from './diagnostics'

const uuid = z.guid()
const timestamp = z.iso.datetime({ offset: true, local: true })
const integer = z.number().int()
export const incidentStatusSchema = z.enum(['open', 'monitoring', 'resolved'])
export const incidentLevelSchema = z.enum(['critical', 'error', 'warning'])
const title = z.string().max(200).refine((value) => value.trim().length > 0)
/** 経過の本文と要約欄の上限の字数（サーバーと同じ。画面は `String.length` で数える）。 */
export const INCIDENT_ENTRY_MAX_LENGTH = 4_000
export const INCIDENT_SUMMARY_MAX_LENGTH = 20_000
const fields = {
  title,
  status: incidentStatusSchema,
  level: incidentLevelSchema.nullable(),
  assignee: z.string().refine((value) => Array.from(value).length <= 256).nullable(),
  summary: z.string().max(INCIDENT_SUMMARY_MAX_LENGTH),
  started_at: timestamp.nullable(),
}

const optionalFields = z.object(fields).partial().shape

export const timedIncidentSourceSchema = z.strictObject({
  id: integer,
  occurred_at: timestamp.nullish(),
  occurred_from: timestamp.nullish(),
  occurred_to: timestamp.nullish(),
}).refine((item) => item.occurred_at != null || (item.occurred_from != null && item.occurred_to != null))

const timedSources = timedIncidentSourceSchema.array().max(100)
const snapshotIds = uuid.array().max(100)
export const incidentTimedLinksRequestSchema = z.strictObject({ items: timedSources })
export const incidentSnapshotLinksRequestSchema = z.strictObject({ snapshot_ids: snapshotIds })
export const incidentCreateSchema = z.strictObject({
  ...optionalFields,
  title,
  events: timedSources.optional(),
  alerts: timedSources.optional(),
  snapshot_ids: snapshotIds.optional(),
  logs: timedSources.optional(),
})
export const incidentPatchSchema = z.strictObject({
  ...optionalFields,
  summary: fields.summary.nullish(),
  revision: uuid,
})
export const incidentEntryCreateSchema = z.strictObject({
  body: z.string().max(INCIDENT_ENTRY_MAX_LENGTH).refine((value) => value.trim().length > 0),
  llm_text_id: integer.optional(),
})

const incidentReadSchema = z.object({
  id: uuid,
  title: z.string(),
  status: incidentStatusSchema,
  level: fields.level,
  assignee: z.string().nullable(),
  started_at: fields.started_at,
  resolved_at: timestamp.nullable(),
  created_by: z.string(),
  updated_by: z.string(),
  created_at: timestamp,
  updated_at: timestamp,
  revision: uuid,
})
const incidentListItemSchema = incidentReadSchema.extend({
  event_count: integer,
  alert_count: integer,
  snapshot_count: integer,
  // ログの紐付け（Issue #548）より前のサーバーの応答には無い。
  log_count: integer.default(0),
})
export const incidentListSchema = z.object({ items: incidentListItemSchema.array(), total: integer })
/** 対象の詳細画面の「紐付いている過去のインシデント」（`GET /api/entities/incidents`）。一覧の行に、対象に一致した写しの数を足す。 */
export const entityIncidentsSchema = z.object({
  items: incidentListItemSchema.extend({ entity_event_count: integer, entity_alert_count: integer }).array(),
  total: integer,
})
export type EntityIncidents = z.infer<typeof entityIncidentsSchema>

export const incidentEntrySchema = z.object({
  id: integer,
  incident_id: uuid,
  kind: z.enum(['note', 'llm', 'change', 'link', 'diagnostic']),
  body: z.string(),
  author: z.string(),
  created_at: timestamp,
  deleted_by: z.string().nullable(),
  deleted_at: timestamp.nullable(),
})

const copiedSourceSchema = z.object({
  id: integer,
  incident_id: uuid,
  vcenter_id: uuid.nullable(),
  vcenter_name: z.string().nullable(),
  entity_moid: z.string().nullable(),
  entity_name: z.string().nullable(),
  occurred_at: timestamp,
  added_by: z.string(),
  added_at: timestamp,
  source_exists: z.boolean(),
})
const eventLinkSchema = copiedSourceSchema.extend({
  event_id: integer,
  vcenter_id: uuid,
  vcenter_name: z.string(),
  collector_id: z.string(),
  vmware_key: integer,
  event_type: z.string(),
  severity: z.string().nullable(),
  notable_score: integer,
  entity_type: z.string().nullable(),
  user_name: z.string().nullable(),
  message: z.string(),
  user_comment: z.string().nullable(),
})
const alertLinkSchema = copiedSourceSchema.extend({
  alert_history_id: integer,
  rule_id: integer,
  rule_name: z.string().nullable(),
  rule_type: z.string(),
  alert_level: z.string(),
  state: z.string(),
  context_key: z.string(),
  // 対象を列に持つ通知の写し（Issue #576）だけ。イベントの種別か条件の ID と、段。ほかの行ではキーが無い
  condition: z.string().nullish(),
  stage: z.string().nullish(),
})
const logLinkSchema = z.object({
  id: integer,
  incident_id: uuid,
  log_id: integer,
  vcenter_id: uuid,
  vcenter_name: z.string(),
  collector_id: z.string(),
  source_id: z.string(),
  log_kind: z.string(),
  file_generation: z.string(),
  byte_offset: integer,
  host: z.string(),
  severity: z.string().nullable(),
  occurred_at: timestamp.nullable(),
  collected_at: timestamp,
  effective_at: timestamp,
  message: z.string(),
  message_truncated: z.boolean(),
  added_by: z.string(),
  added_at: timestamp,
  source_exists: z.boolean(),
})
const snapshotLinkSchema = z.object({
  id: integer,
  snapshot_id: uuid,
  operator_note: z.string(),
  snapshot_kind: z.string(),
  from_time: timestamp,
  to_time: timestamp,
  created_at: timestamp,
  has_result: z.boolean(),
})
export const incidentDetailSchema = incidentReadSchema.extend({
  summary: z.string(),
  entries: incidentEntrySchema.array(),
  diagnostic_runs: diagnosticRunSchema.array().default([]),
  events: eventLinkSchema.array(),
  alerts: alertLinkSchema.array(),
  snapshots: snapshotLinkSchema.array(),
  logs: logLinkSchema.array().default([]),
})

const linkResultSchema = z.object({
  id: z.union([integer, uuid]),
  result: z.enum(['added', 'already_linked', 'not_found', 'no_result', 'limit_exceeded']),
  link_id: integer.optional(),
})
export const incidentLinkResponseSchema = z.object({ results: linkResultSchema.array(), added: integer })
export const incidentCreateResponseSchema = z.object({
  incident: incidentDetailSchema,
  link_results: z.object({
    events: linkResultSchema.array(),
    alerts: linkResultSchema.array(),
    snapshots: linkResultSchema.array(),
    logs: linkResultSchema.array().default([]),
  }),
})

export type IncidentStatus = z.infer<typeof incidentStatusSchema>
export type IncidentLevel = z.infer<typeof incidentLevelSchema>
export type IncidentDetail = z.infer<typeof incidentDetailSchema>
export type IncidentList = z.infer<typeof incidentListSchema>
export type IncidentCreate = z.infer<typeof incidentCreateSchema>
export type IncidentPatch = z.infer<typeof incidentPatchSchema>
export type TimedIncidentSource = z.infer<typeof timedIncidentSourceSchema>
export type IncidentLinkResult = z.infer<typeof linkResultSchema>
export type IncidentLogLink = z.infer<typeof logLinkSchema>
