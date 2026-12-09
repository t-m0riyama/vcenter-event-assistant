import { z } from 'zod'

import { isoOffsetDateTimeSchema } from './base'

/** ヘッダーの横断検索（`GET /api/search`、Issue #552）。 */
export const searchEntitySchema = z.object({
  vcenter_id: z.string(),
  vcenter_name: z.string(),
  moid: z.string(),
  entity_type: z.string(),
  name: z.string(),
  removed_at: isoOffsetDateTimeSchema.nullable(),
})

export const searchEventTypeSchema = z.object({
  event_type: z.string(),
  description: z.string().nullable(),
})

export const searchIncidentSchema = z.object({
  id: z.string(),
  title: z.string(),
  status: z.enum(['open', 'monitoring', 'resolved']),
  updated_at: isoOffsetDateTimeSchema,
})

export const searchResponseSchema = z.object({
  query: z.string(),
  entities: z.object({ items: z.array(searchEntitySchema), total: z.number().int() }),
  event_types: z.object({ items: z.array(searchEventTypeSchema), total: z.number().int() }),
  incidents: z.object({ items: z.array(searchIncidentSchema), total: z.number().int() }),
})

export type SearchEntity = z.infer<typeof searchEntitySchema>
export type SearchEventType = z.infer<typeof searchEventTypeSchema>
export type SearchIncident = z.infer<typeof searchIncidentSchema>
export type SearchResponse = z.infer<typeof searchResponseSchema>
