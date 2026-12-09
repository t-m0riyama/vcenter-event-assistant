import { z } from 'zod'

import { isoOffsetDateTimeSchema } from './base'
import { inventoryImpactResponseSchema } from './inventory'

/** 対象の詳細画面の見出し（`GET /api/entities/summary`、Issue #553）。 */
export const entitySummaryResponseSchema = z.object({
  target: z.object({
    moid: z.string(),
    entity_type: z.string().nullable(),
    name: z.string(),
    removed_at: isoOffsetDateTimeSchema.nullable(),
  }),
  vcenter: z.object({ id: z.string(), name: z.string() }),
  status: inventoryImpactResponseSchema.shape.status,
  last_success_at: isoOffsetDateTimeSchema.nullable(),
  recorded_since: isoOffsetDateTimeSchema.nullable(),
  last_seen_name: z.string().nullable(),
})

export type EntitySummaryResponse = z.infer<typeof entitySummaryResponseSchema>
