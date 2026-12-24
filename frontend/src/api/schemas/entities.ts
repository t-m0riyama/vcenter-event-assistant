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

/** 対象の発火中のアラート（`GET /api/entities/alerts`、Issue #553 の PR C）。 */
export const entityAlertsResponseSchema = z.object({
  enabled_rule_count: z.number(),
  items: z.array(z.object({
    rule_id: z.number(),
    rule_name: z.string(),
    rule_type: z.string(),
    // 知らない重大度は警告として扱う（概要の発火中のアラートと同じ）
    alert_level: z.enum(['critical', 'error', 'warning']).catch('warning'),
    context_key: z.string(),
    fired_at: z.string(),
    /** 対象を列に持つ行（Issue #576）だけ。イベントの種別か条件の ID と、段。ほかの行ではキーが無い。 */
    condition: z.string().nullish(),
    stage: z.string().nullish(),
  })),
})

export type EntityAlertsResponse = z.infer<typeof entityAlertsResponseSchema>
