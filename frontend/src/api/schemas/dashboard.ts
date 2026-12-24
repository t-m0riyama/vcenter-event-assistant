import { z } from 'zod'

import { asArray } from '../../utils/asArray'
import { eventRowSchema, type EventRow } from './events'
import { eventTypeGuideSnippetSchema } from './eventTypeGuides'

export const summaryHostMetricRowSchema = z.object({
  vcenter_id: z.string(),
  vcenter_label: z.string(),
  entity_name: z.string(),
  entity_moid: z.string(),
  value: z.number(),
  sampled_at: z.string(),
})

export type SummaryHostMetricRow = z.infer<typeof summaryHostMetricRowSchema>

export const topEventTypeRowSchema = z.object({
  event_type: z.string(),
  event_count: z.number(),
  max_notable_score: z.number(),
  type_guide: eventTypeGuideSnippetSchema.nullable().optional(),
})

export type TopEventTypeRow = z.infer<typeof topEventTypeRowSchema>

/** タブのアテンションドット用の軽量サマリ（GET /api/dashboard/attention）。 */
export const dashboardAttentionSchema = z.object({
  notable_events_last_24h: z.number(),
  firing_alerts: z.number(),
  // 新しいアラートの知らせ（Issue #556）。古いサーバーの応答には無い
  latest_fired_history_id: z.number().nullable().optional(),
  latest_alarm_seen_at: z.string().nullable().optional(),
  // 通知履歴の行の発火の時刻の最大。fired_after_at に渡すと、SQLite が消した行の id を使い回したときも数える
  latest_fired_occurred_at: z.string().nullable().optional(),
  new_fired: z.object({
    total: z.number(),
    items: z.array(z.object({
      id: z.number(),
      rule_id: z.number(),
      rule_name: z.string().nullable(),
      rule_type: z.string(),
      alert_level: z.string(),
      context_key: z.string(),
      occurred_at: z.string(),
      vcenter_id: z.string().nullable().optional(),
      entity_moid: z.string().nullable().optional(),
      entity_name: z.string().nullable().optional(),
      scope_name: z.string().nullable().optional(),
      /** 対象を列に持つ行（Issue #576）だけ。通知に出した表記と、イベントの種別か条件の ID。ほかの行ではキーが無い。 */
      target_label: z.string().nullish(),
      condition: z.string().nullish(),
    })),
  }).nullable().optional(),
  new_red_alarms: z.object({
    total: z.number(),
    items: z.array(z.object({
      id: z.string(),
      vcenter_id: z.string(),
      alarm_name: z.string(),
      entity_name: z.string(),
      entity_moid: z.string(),
      triggered_at: z.string(),
      first_seen_at: z.string(),
    })),
    // 当てはまる区間の id と初めて見た時刻（新しい順に 500 件まで、items より多い）。古いサーバーには無い
    marks: z.array(z.object({ id: z.string(), first_seen_at: z.string() })).optional(),
  }).nullable().optional(),
})

export type DashboardAttention = z.infer<typeof dashboardAttentionSchema>

const attentionLevelSchema = z.enum(['critical', 'error', 'warning'])

/** 概要の「対処が必要なもの」の発火中のアラート（GET /api/dashboard/firing-alerts、Issue #542）。 */
export const dashboardFiringAlertsSchema = z.object({
  total: z.number(),
  enabled_rule_count: z.number(),
  items: z.array(z.object({
    rule_id: z.number(),
    rule_name: z.string(),
    rule_type: z.string(),
    // 知らない重大度は警告として扱う（古い・新しいサーバーとの組み合わせで落とさない）
    alert_level: attentionLevelSchema.catch('warning'),
    context_key: z.string(),
    fired_at: z.string(),
    vcenter_id: z.string().nullable(),
    vcenter_name: z.string().nullable(),
    entity_moid: z.string().nullable(),
    entity_name: z.string().nullable(),
    /** 障害パターンの共通の対象の鍵（Issue #573）の行だけ。そのとき entity_moid・entity_name は null。古い API には無い。 */
    scope_kind: z.string().nullish(),
    scope_value: z.string().nullish(),
    scope_name: z.string().nullish(),
    /** 対象を列に持つ行（Issue #576）だけ。通知に出した表記と、イベントの種別か条件の ID、段。ほかの行ではキーが無い。 */
    target_label: z.string().nullish(),
    condition: z.string().nullish(),
    stage: z.string().nullish(),
  })),
})

export type DashboardFiringAlerts = z.infer<typeof dashboardFiringAlertsSchema>

/** 概要の「対処が必要なもの」の障害パターン（GET /api/dashboard/detected-patterns、Issue #542）。 */
export const dashboardDetectedPatternsSchema = z.object({
  /** ホストごとの検知の数。 */
  total: z.number(),
  /** まとまり（Issue #573）を 1 件と数えた行の数。古い API には無い。 */
  rows_total: z.number().nullable().optional(),
  pattern_count: z.number(),
  omitted_patterns: z.array(z.string()),
  evaluated_at: z.string(),
  items: z.array(z.object({
    pattern_id: z.string(),
    title: z.string(),
    level: attentionLevelSchema.catch('warning'),
    vcenter_id: z.string(),
    vcenter_name: z.string().nullable(),
    entity_moid: z.string(),
    entity_name: z.string().nullable(),
    entity_type: z.string().nullable(),
    first_utc: z.string(),
    last_utc: z.string(),
    event_count: z.number(),
    device_id: z.string().nullable().optional(),
    /** 行がまとまりのときの要約（Issue #573 の PR D）。検知の項目には代表のメンバーの値が入る。 */
    group: z.object({
      scope_kind: z.enum(['cluster', 'device']),
      scope_moid: z.string().nullable().optional(),
      scope_name: z.string().nullable().optional(),
      device_id: z.string().nullable().optional(),
      host_count: z.number(),
      first_utc: z.string(),
      last_utc: z.string(),
      event_count: z.number(),
    }).nullable().optional(),
  })),
})

export type DashboardDetectedPatterns = z.infer<typeof dashboardDetectedPatternsSchema>

export const summarySchema = z
  .object({
    vcenter_count: z.number(),
    events_last_24h: z.number(),
    notable_events_last_24h: z.number(),
    // 旧サーバーはこのフィールドを返さないため optional（スパークライン非表示にフォールバック）
    events_last_24h_hourly: z.array(z.number()).optional(),
    notable_events_last_24h_hourly: z.array(z.number()).optional(),
    top_notable_events: z.unknown(),
    high_cpu_hosts: z.unknown(),
    high_mem_hosts: z.unknown(),
    top_event_types_24h: z.unknown(),
  })
  .passthrough()

export type Summary = {
  vcenter_count: number
  events_last_24h: number
  notable_events_last_24h: number
  events_last_24h_hourly: number[]
  notable_events_last_24h_hourly: number[]
  top_notable_events: EventRow[]
  high_cpu_hosts: SummaryHostMetricRow[]
  high_mem_hosts: SummaryHostMetricRow[]
  top_event_types_24h: TopEventTypeRow[]
}

export function parseSummary(raw: unknown): Summary {
  const base = summarySchema.parse(raw)
  return {
    vcenter_count: base.vcenter_count,
    events_last_24h: base.events_last_24h,
    notable_events_last_24h: base.notable_events_last_24h,
    events_last_24h_hourly: base.events_last_24h_hourly ?? [],
    notable_events_last_24h_hourly: base.notable_events_last_24h_hourly ?? [],
    top_notable_events: asArray<unknown>(base.top_notable_events)
      .map((row) => eventRowSchema.safeParse(row))
      .flatMap((r) => (r.success ? [r.data] : [])),
    high_cpu_hosts: asArray<unknown>(base.high_cpu_hosts)
      .map((h) => summaryHostMetricRowSchema.safeParse(h))
      .flatMap((r) => (r.success ? [r.data] : [])),
    high_mem_hosts: asArray<unknown>(base.high_mem_hosts)
      .map((h) => summaryHostMetricRowSchema.safeParse(h))
      .flatMap((r) => (r.success ? [r.data] : [])),
    top_event_types_24h: asArray<unknown>(base.top_event_types_24h)
      .map((r) => topEventTypeRowSchema.safeParse(r))
      .flatMap((x) => (x.success ? [x.data] : [])),
  }
}
