import { z } from 'zod'

import { isoUtcDateTimeSchema } from './base'
import { incidentStatusSchema } from './incidents'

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
  /** 応答を作ったときのサーバーの時刻。期限の残りは `expires_at` との差で数える（端末の時計のずれを除く。PR E2a-0）。 */
  server_time: isoUtcDateTimeSchema,
  expires_at: isoUtcDateTimeSchema,
})
export type IncidentLlmPreview = z.infer<typeof incidentLlmPreviewSchema>

export const incidentLlmGenerateRequestSchema = z.strictObject({
  preview_id: z.string().uuid(),
  input_sha256: z.string().regex(/^[0-9a-f]{64}$/),
})
export type IncidentLlmGenerateRequest = z.infer<typeof incidentLlmGenerateRequestSchema>

/** 保存した文の要点（`GET /api/incidents/{id}/llm-texts` の 1 行）。 */
export const incidentLlmTextSummarySchema = z.object({
  id: count,
  incident_id: z.string(),
  kind: incidentLlmKindSchema,
  target_scope: incidentLlmTargetScopeSchema,
  period_from: isoUtcDateTimeSchema,
  period_to: isoUtcDateTimeSchema,
  generated_by: z.string(),
  generated_at: isoUtcDateTimeSchema,
  /** 送った材料の指紋（プレビューの `input_sha256` と同じ値。PR E2a-0）。応答が届かなかった生成の文を見分けるのに使う。 */
  input_sha256: z.string().regex(/^[0-9a-f]{64}$/),
})
export type IncidentLlmTextSummary = z.infer<typeof incidentLlmTextSummarySchema>

/**
 * インシデントをまたぐ一覧の 1 行（`GET /api/incident-llm-texts`。operator 以上）。モデルは 1 件の取得だけが返す（計画書 5.2）。
 */
export const incidentLlmTextAcrossItemSchema = incidentLlmTextSummarySchema.extend({
  incident_title: z.string(),
  incident_status: incidentStatusSchema,
})
export type IncidentLlmTextAcrossItem = z.infer<typeof incidentLlmTextAcrossItemSchema>

export const incidentLlmTextAcrossPageSchema = z.object({
  items: incidentLlmTextAcrossItemSchema.array(),
  next_cursor: z.string().nullable(),
})
export type IncidentLlmTextAcrossPage = z.infer<typeof incidentLlmTextAcrossPageSchema>

const sentence = z.object({ text: z.string(), refs: z.string().array(), truncated: z.boolean().default(false) })

/** 保存した文の 1 件。本文は 3 つの区画ごとの文で、`refs` は `evidence` の `id` を指す（計画書 5.3・6.1）。 */
export const incidentLlmTextSchema = incidentLlmTextSummarySchema.extend({
  body: z.object({
    period_summary: sentence.array().default([]),
    suspects: sentence.array().default([]),
    next_checks: sentence.array().default([]),
  }),
  evidence: z.object({
    id: z.string(),
    ref: z.object({ kind: z.string() }).passthrough(),
    label: z.string(),
    /** UTC の ISO 8601（`+00:00` の形もある）。時刻を読めなかった行は null。 */
    occurred_at_utc: z.string().nullable(),
  }).array(),
  provider: z.string(),
  model: z.string(),
  estimated_input_tokens: count,
  output_chars: count,
})
export type IncidentLlmText = z.infer<typeof incidentLlmTextSchema>
export type IncidentLlmEvidence = IncidentLlmText['evidence'][number]

/** 生成の応答。保存しなかった出力の項目の数（`dropped_sentences`）を足したもの。 */
export const incidentLlmGeneratedSchema = incidentLlmTextSchema.extend({ dropped_sentences: count })
export type IncidentLlmGenerated = z.infer<typeof incidentLlmGeneratedSchema>
