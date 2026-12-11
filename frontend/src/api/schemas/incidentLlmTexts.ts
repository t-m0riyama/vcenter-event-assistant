import { z } from 'zod'

import { isoUtcDateTimeSchema } from './base'

/** 生成する文の種類（サーバーの ``IncidentLlmKind`` と同じ値）。 */
export const INCIDENT_LLM_KINDS = ['investigation_summary', 'incident_summary_draft', 'report_draft'] as const
export const incidentLlmKindSchema = z.enum(INCIDENT_LLM_KINDS)
export type IncidentLlmKind = z.infer<typeof incidentLlmKindSchema>

export const incidentLlmTargetScopeSchema = z.enum(['all', 'linked'])
export type IncidentLlmTargetScope = z.infer<typeof incidentLlmTargetScopeSchema>

export const incidentLlmPreviewRequestSchema = z.strictObject({
  kind: incidentLlmKindSchema,
  target_scope: incidentLlmTargetScopeSchema,
})
export type IncidentLlmPreviewRequest = z.infer<typeof incidentLlmPreviewRequestSchema>

const count = z.number().int().nonnegative()
const target = z.object({ vcenter_id: z.string(), entity_moid: z.string(), entity_name: z.string().nullable() })

/**
 * プレビューの応答（`POST /api/incidents/{id}/llm-texts/preview`）。``payload`` は LLM に送る構造（匿名化した後）で、
 * ``token_map`` は画面に出すだけの対応表（LLM には送らない）。
 */
export const incidentLlmPreviewSchema = z.object({
  preview_id: z.string().uuid(),
  kind: incidentLlmKindSchema,
  target_scope: incidentLlmTargetScopeSchema,
  payload: z.record(z.string(), z.unknown()),
  token_map: z.object({ token: z.string(), original: z.string() }).array(),
  not_sent_fields: z.record(z.string(), z.string().array()),
  input_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  period_from: isoUtcDateTimeSchema,
  period_to: isoUtcDateTimeSchema,
  period_clipped_from: isoUtcDateTimeSchema.nullable(),
  vcenters: z.string().array(),
  vcenters_dropped: z.string().array(),
  targets: target.array(),
  targets_dropped: target.array(),
  unidentified_copies: count,
  omitted_sections: z.object({ vcenter_id: z.string().nullable(), entity_moid: z.string().nullable() }).array(),
  unreadable_saved_results: count,
  /** 発火時の材料の行のある自動のスナップショットで、渡さなかった結果の数（Issue #577 の PR E1b。古いサーバーは返さない）。 */
  excluded_alert_evidence_results: count.default(0),
  copies_only: z.boolean(),
  estimated_input_tokens: count,
  max_input_tokens: count,
  token_trimmed: z.record(z.string(), count),
  expires_at: isoUtcDateTimeSchema,
})
export type IncidentLlmPreview = z.infer<typeof incidentLlmPreviewSchema>
