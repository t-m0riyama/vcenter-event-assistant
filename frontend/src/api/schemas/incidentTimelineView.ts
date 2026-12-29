import { z } from 'zod'

import { isoOffsetDateTimeSchema } from './base'
import { eventPatternLevelSchema } from './eventPatterns'
import { alarmIntervalSchema } from './alarmHistory'
import { inventoryImpactResponseSchema, inventoryTopVmsResponseSchema, timelineConfigDiffSchema } from './inventory'
import { timelineNewLogPatternSchema } from './logPatterns'

/**
 * `POST /api/incident-timeline/view` の応答（`api/schemas/incident_timeline_view.py` に対応）。
 * 時刻は SQLite 由来で `Z` の無い文字列が返ることがあるため、検証は `z.string()` にとどめ、
 * 表示側で `parseApiUtcInstantMs` を使って UTC として解釈する。
 */
export const timelineSourceSchema = z.enum(['event', 'alert', 'metric', 'log'])
export type TimelineSource = z.infer<typeof timelineSourceSchema>

export const timelineLevelSchema = z.enum(['critical', 'error', 'warning', 'info'])
export type TimelineLevel = z.infer<typeof timelineLevelSchema>

export const timelineItemRefSchema = z.object({
  event_id: z.number().nullable().optional(),
  event_type: z.string().nullable().optional(),
  alert_history_id: z.number().nullable().optional(),
  alert_rule_id: z.number().nullable().optional(),
  alert_rule_name: z.string().nullable().optional(),
  alert_rule_type: z.string().nullable().optional(),
  alert_state: z.string().nullable().optional(),
  metric_key: z.string().nullable().optional(),
  entity_moid: z.string().nullable().optional(),
  // 障害パターンの共通の対象の鍵（Issue #573）のアラートの行だけ。そのとき entity_moid は null
  scope_kind: z.string().nullable().optional(),
  scope_value: z.string().nullable().optional(),
  log_id: z.number().nullable().optional(),
  // ログの行だけに入る、集めたホストの表記とログの種類（Issue #569）。保存済みの古い結果には無い
  log_host: z.string().nullable().optional(),
  log_kind: z.string().nullable().optional(),
  /** ホストの対応はあるが、確かめ直すまで使わない表記のログ。名前が同じでも、moid のある対象の行とみなさない */
  log_link_unused: z.boolean().nullable().optional(),
  // 以下はメトリクスの超過区間の行だけに入る構造化した値（古いサーバには無いので任意）
  threshold_pct: z.number().nullable().optional(),
  peak_value: z.number().nullable().optional(),
  peak_at_utc: z.string().nullable().optional(),
  sample_count: z.number().int().nullable().optional(),
  /** 期間の開始前から超過が続いているか。 */
  continues_from_before: z.boolean().nullable().optional(),
  /** 期間内の最後のサンプルの時点で、まだ超過していたか。`continues_from_before` と対になる。 */
  continues_after: z.boolean().nullable().optional(),
})
export type TimelineItemRef = z.infer<typeof timelineItemRefSchema>

export const timelineViewItemSchema = z.object({
  id: z.string(),
  kind: timelineSourceSchema,
  timestamp_utc: z.string(),
  end_utc: z.string().nullable().optional(),
  level: timelineLevelSchema,
  title: z.string(),
  detail: z.string().nullable().optional(),
  entity_name: z.string().nullable().optional(),
  entity_type: z.string().nullable().optional(),
  vcenter_id: z.string().nullable().optional(),
  vcenter_name: z.string().nullable().optional(),
  score: z.number().nullable().optional(),
  config_change_kind: z.string().nullable().optional(),
  /**
   * moid で絞ったときのイベントの行だけに入る。`related` は、絞り込んだ対象が主な対象ではなく、
   * 関連する対象（vMotion の移動先のホストなど）として入っている行。保存済みの古い結果には無い。
   */
  entity_match: z.enum(['primary', 'related', 'member']).nullable().optional(),
  count: z.number().int().min(1).default(1),
  ref: timelineItemRefSchema.default({}),
})
export type TimelineViewItem = z.infer<typeof timelineViewItemSchema>

export const timelineOverviewBucketSchema = z.object({
  bucket_start_utc: z.string(),
  event_total: z.number().int().min(0),
  event_notable: z.number().int().min(0),
  alert: z.number().int().min(0),
  metric_breach: z.number().int().min(0),
  log_error: z.number().int().min(0),
})
export type TimelineOverviewBucket = z.infer<typeof timelineOverviewBucketSchema>

export const timelineTopEntitySchema = z.object({
  entity_name: z.string(),
  entity_moid: z.string().nullish(),
  entity_type: z.string().nullable().optional(),
  vcenter_id: z.string().nullable().optional(),
  vcenter_name: z.string().nullable().optional(),
  item_count: z.number().int(),
  first_seen_utc: z.string(),
})
export type TimelineTopEntity = z.infer<typeof timelineTopEntitySchema>

export const timelineNewEventTypeSchema = z.object({
  event_type: z.string(),
  count: z.number().int(),
  first_seen_utc: z.string(),
  max_score: z.number().int(),
  /** アラームの手掛かりで配下を含めたときだけ入る、count のうち配下の対象のイベントの件数（Issue #573 の PR E） */
  member_count: z.number().int().nonnegative().nullable().optional(),
})
export type TimelineNewEventType = z.infer<typeof timelineNewEventTypeSchema>

/**
 * 同じパターンと対象の過去の回数（Issue #574）。``status`` と ``reason`` は、値が増えても応答全体を読めなくならないよう
 * 文字列で受ける。表示は ``panels/timeline/detectionHistory.ts`` が、知らない値を「分からない」として扱う。
 */
export const timelineDetectionHistorySchema = z.object({
  // 'recorded' か 'not_recorded'
  status: z.string(),
  // not_recorded の理由: 'disabled'・'no_cursor'・'stale'・'before_recorded_since'
  reason: z.string().nullish(),
  count: z.number().int().min(0).nullish(),
  last_first_utc: z.string().nullish(),
  last_last_utc: z.string().nullish(),
  recorded_since: z.string().nullish(),
  window_days: z.number().int().nullish(),
})
export type TimelineDetectionHistory = z.infer<typeof timelineDetectionHistorySchema>

export const timelineDetectedPatternSchema = z.object({
  pattern_id: z.string(),
  title: z.string(),
  description: z.string(),
  level: eventPatternLevelSchema,
  vcenter_id: z.string(),
  vcenter_name: z.string().nullish(),
  entity_moid: z.string(),
  entity_name: z.string().nullish(),
  entity_type: z.string().nullish(),
  first_utc: z.string(),
  last_utc: z.string(),
  event_count: z.number().int().min(1),
  event_ids: z.array(z.number().int()).max(20),
  subject: z.literal('device').nullable().default(null),
  device_id: z.string().nullable().default(null),
  // 過去の回数。保存済みの古い結果（キーが無い）とまとまりのメンバー（null）では無い。
  history: timelineDetectionHistorySchema.nullish(),
})
export type TimelineDetectedPattern = z.infer<typeof timelineDetectedPatternSchema>

/** 全メンバーがマウントしていたデータストア。原因ではなく候補（Issue #573 の PR B2）。4 件以上なら items は空。 */
export const timelineCandidateDatastoresSchema = z.object({
  total: z.number().int().min(0),
  items: z.array(z.object({ moid: z.string(), name: z.string() })).default([]),
})
export type TimelineCandidateDatastores = z.infer<typeof timelineCandidateDatastoresSchema>

/** デバイスのまとまりの検知の時点に、このデバイスが載っていたデータストア（PR G）。名前は今のもの、10 件まで。 */
export const timelineDeviceDatastoresSchema = timelineCandidateDatastoresSchema.extend({
  // 検知の時点で対応のジョブが止まっていた（古い可能性がある）。
  stale: z.boolean().default(false),
})

/** まとまりの共通の対象（Issue #573）。デバイス（PR B1）かクラスタ（PR B2）。 */
export const timelineDetectedPatternScopeSchema = z.object({
  kind: z.enum(['cluster', 'device']),
  moid: z.string().nullish(),
  name: z.string().nullish(),
  device_id: z.string().nullish(),
})
export type TimelineDetectedPatternScope = z.infer<typeof timelineDetectedPatternScopeSchema>

/** 同じパターンの、2 台以上のホストの検知を、共通の対象でまとめたもの。 */
export const timelineDetectedPatternGroupSchema = z.object({
  group_id: z.string(),
  pattern_id: z.string(),
  title: z.string(),
  description: z.string(),
  level: eventPatternLevelSchema,
  vcenter_id: z.string(),
  vcenter_name: z.string().nullish(),
  scope: timelineDetectedPatternScopeSchema,
  host_count: z.number().int().min(0),
  first_utc: z.string(),
  last_utc: z.string(),
  event_count: z.number().int().min(0),
  // 件数の上限はサーバーが決める。ここで固く検証すると、上限を変えたときに応答全体を読めなくなる。
  members: z.array(timelineDetectedPatternSchema),
  members_total: z.number().int().min(0),
  // 以下は PR B2（クラスタでのまとめ）。B1 の応答や保存済みの結果には無いので、省略と null を受ける。
  candidate_datastores: timelineCandidateDatastoresSchema.nullish(),
  relations_observed_at: z.string().nullish(),
  // 'ok' か 'stale'。値が増えても応答全体を読めなくならないよう、文字列で受ける。
  relations_status: z.string().nullish(),
  // 観測の時刻が分からない（保持期間の境目で消えた）ホストの数。
  relations_unobserved_hosts: z.number().int().min(0).nullish(),
  // PR G。デバイスのまとまりで、対応の表から分かったデータストア（名前は 10 件まで、total は切る前の数）。
  device_datastores: timelineDeviceDatastoresSchema.nullish(),
  // Issue #574。2 台以上のまとまりとして記録された過去の回数。保存済みの古い結果では無い。
  history: timelineDetectionHistorySchema.nullish(),
})
export type TimelineDetectedPatternGroup = z.infer<typeof timelineDetectedPatternGroupSchema>

export const timelineDetectedPatternRowSchema = z.discriminatedUnion('kind', [
  z.object({ kind: z.literal('detection'), detection: timelineDetectedPatternSchema }),
  z.object({ kind: z.literal('group'), group: timelineDetectedPatternGroupSchema }),
])
export type TimelineDetectedPatternRow = z.infer<typeof timelineDetectedPatternRowSchema>

export const timelineConfigChangeSchema = z.object({
  kind: z.string(),
  label: z.string(),
  first_utc: z.string(),
  last_utc: z.string(),
  vcenter_id: z.string().nullish(),
  vcenter_name: z.string().nullish(),
  entity_name: z.string().nullish(),
  entity_moid: z.string().nullish(),
  entity_type: z.string().nullish(),
  user_names: z.array(z.string()).default([]),
  event_types: z.array(z.string()).default([]),
  event_count: z.number().int().min(0).default(0),
  event_ids: z.array(z.number().int()).default([]),
  diffs: z.array(timelineConfigDiffSchema).nullish().transform((diffs) => diffs ?? null),
  diffs_total: z.number().int().nonnegative().nullish().transform((total) => total ?? 0),
  diffs_first_success_at: isoOffsetDateTimeSchema.nullish(),
  diffs_multiple_targets: z.boolean().optional(),
})
export type TimelineConfigChange = z.infer<typeof timelineConfigChangeSchema>

const timelineLogPatternWarmupSchema = z.object({
  vcenter_id: z.string(),
  vcenter_name: z.string(),
  source_id: z.string().nullable(),
  host: z.string().nullable(),
  log_kind: z.string(),
  warmup_ends_at: z.string().nullable(),
})

/** 過去の同じ曜日・同じ時間帯の値から作った平常の帯。 */
export const baselineBandSchema = z.object({
  low: z.number(),
  median: z.number(),
  high: z.number(),
  weeks: z.number().int(),
})
export type BaselineBand = z.infer<typeof baselineBandSchema>

export const baselineStatusSchema = z.enum(['ok', 'warming_up', 'disabled', 'window_too_long', 'out_of_range'])
export type BaselineStatus = z.infer<typeof baselineStatusSchema>

/** 平常より多く出たイベント種別（vCenter 全体）。 */
export const timelineUnusualEventTypeSchema = z.object({
  vcenter_id: z.string(),
  vcenter_name: z.string().nullable().optional(),
  event_type: z.string(),
  count: z.number().int(),
  band: baselineBandSchema,
  hour_start_utc: z.string().nullable().optional(),
})
export type TimelineUnusualEventType = z.infer<typeof timelineUnusualEventTypeSchema>

/** 平常から外れたホストのメトリクス。 */
export const timelineUnusualMetricSchema = z.object({
  vcenter_id: z.string(),
  vcenter_name: z.string().nullable().optional(),
  entity_moid: z.string(),
  entity_name: z.string().nullable().optional(),
  metric_key: z.string(),
  value: z.number(),
  direction: z.enum(['high', 'low']),
  band: baselineBandSchema,
  hour_start_utc: z.string().nullable().optional(),
})
export type TimelineUnusualMetric = z.infer<typeof timelineUnusualMetricSchema>

/** エラーログが平常より多いホスト。 */
export const timelineUnusualLogHostSchema = z.object({
  vcenter_id: z.string(),
  vcenter_name: z.string().nullable().optional(),
  host: z.string(),
  error_count: z.number().int(),
  band: baselineBandSchema,
  hour_start_utc: z.string().nullable().optional(),
})
export type TimelineUnusualLogHost = z.infer<typeof timelineUnusualLogHostSchema>

export const timelineHighlightsSchema = z.object({
  first_signal: timelineViewItemSchema.nullable().optional(),
  top_entities: z.array(timelineTopEntitySchema).default([]),
  new_event_types: z.array(timelineNewEventTypeSchema).default([]),
  new_log_patterns: z.array(timelineNewLogPatternSchema).nullable().default(null),
  new_log_patterns_total: z.number().int().min(0).default(0),
  log_patterns_backfill_pending: z.boolean().default(false),
  log_patterns_warming_up: z.array(timelineLogPatternWarmupSchema).default([]),
  log_patterns_warming_up_total: z.number().int().min(0).default(0),
  new_log_patterns_out_of_retention: z.boolean().default(false),
  detected_patterns: z.array(timelineDetectedPatternSchema).default([]),
  detected_patterns_total: z.number().int().min(0).default(0),
  // 単独の検知とまとまりの行（Issue #573）。項目が無い（保存済みの古い結果）か null（イベントを取得していない）ときは、
  // 空の配列（まとめた結果が 0 件）と区別し、画面は detected_patterns からカードを作る。
  detected_pattern_rows: z.array(timelineDetectedPatternRowSchema).nullish(),
  detected_pattern_rows_total: z.number().int().min(0).nullish(),
  omitted_patterns: z.array(z.string()).default([]),
  config_changes: z.array(timelineConfigChangeSchema).nullable().optional(),
  config_changes_total: z.number().int().min(0).default(0),
  config_change_counts: z.record(z.string(), z.number().int().min(0)).default({}),
  config_changes_truncated: z.boolean().default(false),
  // 平常との比較。項目が無い（旧スナップショット）か null のときは未判定。リストは baseline_status が ok のときだけ入る。
  baseline_status: baselineStatusSchema.nullable().optional(),
  baseline_weeks: z.number().int().nullable().optional(),
  unusual_event_types: z.array(timelineUnusualEventTypeSchema).nullable().optional(),
  unusual_event_types_total: z.number().int().min(0).default(0),
  unusual_metrics: z.array(timelineUnusualMetricSchema).nullable().optional(),
  unusual_metrics_total: z.number().int().min(0).default(0),
  unusual_metrics_omitted: z.boolean().default(false),
  unusual_log_hosts: z.array(timelineUnusualLogHostSchema).nullable().optional(),
  unusual_log_hosts_total: z.number().int().min(0).default(0),
})
export type TimelineHighlights = z.infer<typeof timelineHighlightsSchema>

/** 件数が多すぎて、一覧の行を省いた種別。`overview` の `log_error` は省いても入る。 */
export const timelineOmittedSourceSchema = z.object({
  source: z.string(),
  reason: z.string(),
})
export type TimelineOmittedSource = z.infer<typeof timelineOmittedSourceSchema>

/** ログをどう絞ったか（Issue #569）。ログを読み込んでいない結果は null、この項目より前に保存した結果には無い。 */
export const timelineLogScopeSchema = z.enum(['all', 'linked', 'name', 'none'])

export const incidentTimelineViewResponseSchema = z.object({
  from_utc: z.string(),
  to_utc: z.string(),
  anchor_utc: z.string().nullable().optional(),
  bucket_seconds: z.number().int().min(1),
  overview: z.array(timelineOverviewBucketSchema),
  items: z.array(timelineViewItemSchema),
  truncated: z.boolean(),
  total_items: z.number().int().min(0),
  config_change_items_total: z.number().int().min(0).default(0),
  config_change_items_shown: z.number().int().min(0).default(0),
  config_change_items_truncated: z.boolean().default(false),
  highlights: timelineHighlightsSchema,
  omitted_sources: z.array(timelineOmittedSourceSchema).default([]),
  log_scope: timelineLogScopeSchema.nullish(),
  /**
   * サーバーが保存と出力のときだけ入れる 3 つと、大きさの上限で外した節（Issue #578 の PR G1）。
   * `/view` の応答と集めていない結果には欄が無い。`omitted_sections` は空なら 3 つとも入れた結果。
   */
  impact: inventoryImpactResponseSchema.optional(),
  top_vms: inventoryTopVmsResponseSchema.optional(),
  alarm_intervals: z.object({
    items: z.array(alarmIntervalSchema),
    total: z.number().int().min(0),
    truncated: z.boolean(),
    observations: z.array(z.object({
      vcenter_id: z.string(),
      vcenter_name: z.string(),
      status: z.enum(['disabled', 'pending', 'failed', 'stale', 'ready']),
    })).default([]),
  }).optional(),
  omitted_sections: z.array(z.enum(['impact', 'top_vms', 'alarm_intervals'])).optional(),
})
export type IncidentTimelineViewResponse = z.infer<typeof incidentTimelineViewResponseSchema>

/** `POST /api/incident-timeline/view` の本文。 */
export type IncidentTimelineViewRequest = {
  from: string
  to: string
  anchor?: string
  vcenter_id?: string
  entity?: string
  entity_moid?: string | null
  min_score?: number
  sources?: TimelineSource[]
  metric_threshold_cpu_pct?: number
  metric_threshold_memory_pct?: number
  item_limit?: number
}

/**
 * スナップショットに保存された view のリクエスト（サーバが返す形）。サーバは未指定の項目を既定値で埋め、
 * `null` を返すことがあるので、`null` を許す。古い保存の形でも読めるよう、項目は緩く検証する。
 */
export const incidentTimelineViewRequestSchema = z.object({
  from: z.string(),
  to: z.string(),
  anchor: z.string().nullable().optional(),
  vcenter_id: z.string().nullable().optional(),
  entity: z.string().nullable().optional(),
  entity_moid: z.string().nullish(),
  min_score: z.number().nullish(),
  sources: z.array(timelineSourceSchema).nullish(),
  metric_threshold_cpu_pct: z.number().nullish(),
  metric_threshold_memory_pct: z.number().nullish(),
  metric_threshold_disk_pct: z.number().nullish(),
  metric_threshold_network_pct: z.number().nullish(),
  item_limit: z.number().nullish(),
})
export type SavedIncidentTimelineViewRequest = z.infer<typeof incidentTimelineViewRequestSchema>
