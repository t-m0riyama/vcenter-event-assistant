import { z } from 'zod'

export const vcenterSchema = z
  .object({
    id: z.string(),
    name: z.string(),
    host: z.string(),
    protocol: z.enum(['https', 'http']).default('https'),
    port: z.number(),
    username: z.string(),
    verify_ssl: z.boolean().default(true),
    is_enabled: z.boolean(),
    created_at: z.string(),
  })
  .passthrough()

export type VCenter = z.infer<typeof vcenterSchema>

export const appConfigSchema = z.object({
  event_retention_days: z.number(),
  log_retention_days: z.number().default(7),
  metric_retention_days: z.number(),
  perf_sample_interval_seconds: z.number(),
  /** チャットの WEB 検索（検索プロバイダ構成済み + 対応 LLM）が使えるか（旧サーバ互換で optional） */
  chat_web_search_available: z.boolean().optional(),
  /** デモ・開発用モックモード（外部サービス非接続）。旧サーバ互換で optional */
  mock_mode: z.boolean().optional(),
  diagnostics_enabled: z.boolean().optional(),
  /** 平常時との比較の集計が有効か。旧サーバ互換で optional */
  baseline_enabled: z.boolean().optional(),
  baseline_weeks: z.number().optional(),
  /** 発火時の材料（Issue #577）の設定。ルールの画面の説明と、全体の停止（max_per_day が 0）に使う。旧サーバ互換で optional */
  alert_evidence: z.object({
    max_per_day: z.number(),
    max_per_key_per_day: z.number(),
    before_hours: z.number(),
    after_minutes: z.number(),
    retention_days: z.number(),
    /** 材料の中身の保持（結果の保持と同じ）。0 は消さない。この欄の無い古いサーバーでは 0 とみなす */
    result_retention_days: z.number().optional(),
  }).nullish(),
  /** インシデントの LLM の要約（Issue #555）。キーの無い古いサーバーの応答は「無効」として扱う。 */
  incident_llm_summary_enabled: z.boolean().optional(),
  /** 機能が有効で、LLM が設定済みで、匿名化が有効か。偽なら生成の操作を出さない。 */
  incident_llm_summary_available: z.boolean().optional(),
  /** LLM の実際の時間切れ（秒）。画面の時間切れに使う（PR E2）。 */
  incident_llm_summary_timeout_seconds: z.number().optional(),
})

export type AppConfig = z.infer<typeof appConfigSchema>
