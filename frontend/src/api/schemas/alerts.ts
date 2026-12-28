import { z } from 'zod'

/** ルールの種類。知らない種類が 1 件でもあると一覧の全体が読めないので、サーバーが受け付ける種類（`AlertRuleType`）と揃える。 */
const alertRuleTypeSchema = z.enum(['event_score', 'metric_threshold', 'event_pattern', 'entity_state', 'baseline_unusual'])

/** 状態と期限のルール（`entity_state`）の条件。サーバーの `STATE_CONDITIONS`（`entity_state_judgement.py`）と揃える。 */
export const ENTITY_STATE_CONDITIONS = [
  'time_skew', 'ntp_no_servers', 'ntp_not_running', 'mount_inaccessible', 'sensor',
  'host_certificate', 'vcenter_certificate', 'license',
] as const
/** 期限の条件。期限の何日前から知らせるか（`expiry_days`）は、これがあるルールだけに指定できる。 */
export const EXPIRY_CONDITIONS: readonly string[] = ['host_certificate', 'vcenter_certificate', 'license']

/** 平常との比較のルールで除く種別の、件数と 1 件の文字数の上限（サーバーの `MAX_EXCLUDED_EVENT_TYPES` など）。 */
export const MAX_EXCLUDED_EVENT_TYPES = 200
export const MAX_EXCLUDED_EVENT_TYPE_CHARS = 512

export const alertRuleConfigSchema = z.record(z.string(), z.unknown())

/**
 * 通知先（Issue #576。`email` と `webhook:名前`）。null はメールだけ、空は「送らない」。欄が無いのは古いサーバーと古いファイルで、
 * 読み込みでは今の値が保たれる。中身はサーバーが確かめる。
 */
const notifyTargetsSchema = z.array(z.string()).nullable().optional()

/** `GET /api/alerts/webhooks`。ルールの通知先に選べる送り先（`webhook:` を付けて入れる）。 */
export const alertWebhooksSchema = z.array(z.object({ name: z.string(), format: z.string() }))

export type AlertWebhook = z.infer<typeof alertWebhooksSchema>[number]

export const alertRuleRowSchema = z.object({
  id: z.number(),
  name: z.string(),
  rule_type: alertRuleTypeSchema,
  is_enabled: z.boolean(),
  alert_level: z.enum(['critical', 'error', 'warning']),
  config: alertRuleConfigSchema,
  notify_targets: notifyTargetsSchema,
  created_at: z.string(),
  revision: z.uuidv4(),
})

export type AlertRuleRow = z.infer<typeof alertRuleRowSchema>

/** エクスポート／インポート用の1行（DB の id は含めない） */
export const alertRuleExportEntrySchema = z.object({
  name: z
    .string()
    .transform((s) => s.trim())
    .pipe(z.string().min(1).max(255)),
  rule_type: alertRuleTypeSchema,
  is_enabled: z.boolean(),
  alert_level: z.enum(['critical', 'error', 'warning']),
  config: alertRuleConfigSchema,
  notify_targets: notifyTargetsSchema,
})

export type AlertRuleExportEntry = z.infer<typeof alertRuleExportEntrySchema>

/**
 * アラートルール JSON ファイル本体。書き出しもこの形で確かめる。
 *
 * 前の版の API が断らなかった値（続いた時間の条件、`key_by`）は、ここでは確かめない。確かめると、使えない値の残った
 * ルール 1 件で、全体を書き出せなくなる。読み込みだけの検証は `alertRulesFileSchema` に足す。
 */
const alertRulesFileShape = z
  .object({
    format: z.literal('vea-alert-rules'),
    version: z.number().int().min(1),
    exportedAt: z.string().optional(),
    rules: z.array(alertRuleExportEntrySchema),
  })
  .superRefine((data, ctx) => {
    const seen = new Set<string>()
    for (let i = 0; i < data.rules.length; i += 1) {
      const { name: ruleName, rule_type, config } = data.rules[i]
      // 理由の文に、どのルールかを書くため。
      const params = { ruleName }
      if (rule_type === 'event_pattern') {
        const { pattern_ids, cooldown_minutes, grouping } = config
        if (pattern_ids !== undefined && (
          !Array.isArray(pattern_ids) || pattern_ids.some((id) => typeof id !== 'string')
        )) {
          ctx.addIssue({ code: 'custom', message: 'pattern_ids', path: ['rules', i, 'config', 'pattern_ids'], params })
        }
        if (cooldown_minutes !== undefined && (
          typeof cooldown_minutes !== 'number' || !Number.isInteger(cooldown_minutes) || cooldown_minutes < 1
        )) {
          ctx.addIssue({ code: 'custom', message: 'cooldown_minutes', path: ['rules', i, 'config', 'cooldown_minutes'], params })
        }
        // 通知のまとめ方（Issue #573）。省略はホストごと。サーバーと同じく host・shared だけを受け付ける。
        if (grouping !== undefined && grouping !== 'host' && grouping !== 'shared') {
          ctx.addIssue({ code: 'custom', message: 'grouping', path: ['rules', i, 'config', 'grouping'], params })
        }
      } else if (config.grouping !== undefined) {
        // まとめ方は障害パターンのルールだけの設定（サーバーも 422 にする）。
        ctx.addIssue({ code: 'custom', message: 'grouping_rule_type', path: ['rules', i, 'config', 'grouping'], params })
      }
      if (seen.has(ruleName)) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          message: 'rules 内に同一の name が重複しています',
          path: ['rules', i, 'name'],
          params,
        })
        return
      }
      seen.add(ruleName)
    }
  })
  .transform((file) => ({
    ...file,
    rules: file.rules.map((rule) => {
      if (rule.rule_type !== 'event_pattern' || !Array.isArray(rule.config.pattern_ids)) return rule
      return { ...rule, config: { ...rule.config, pattern_ids: [...new Set(rule.config.pattern_ids)] } }
    }),
  }))

/**
 * 読み込むファイル。送る前に、アラートの分け方（`key_by`）、状態の条件（`conditions`・`expiry_days`・`sensor_level`）、平常との比較で
 * 除く種別（`exclude_event_types`。どれも Issue #576）も、サーバーと同じ規則で確かめる。
 */
export const alertRulesFileSchema = alertRulesFileShape.superRefine((file, ctx) => {
  file.rules.forEach(({ name: ruleName, rule_type, config }, i) => {
    const report = (key: string, message: string, params = {}) =>
      ctx.addIssue({ code: 'custom', path: ['rules', i, 'config', key], params: { ruleName, ...params }, message })
    if ('key_by' in config) {
      if (rule_type !== 'event_score') report('key_by', 'key_by_rule_type')
      else if (config.key_by !== 'event_type' && config.key_by !== 'entity') report('key_by', 'key_by')
    }
    if ('exclude_event_types' in config) {
      const types = config.exclude_event_types
      if (rule_type !== 'baseline_unusual') report('exclude_event_types', 'exclude_event_types_rule_type')
      else if (!Array.isArray(types) || types.some((id) => typeof id !== 'string' || id.trim() === '')) {
        report('exclude_event_types', 'exclude_event_types')
      } else if (types.length > MAX_EXCLUDED_EVENT_TYPES || types.some((id: string) => [...id.trim()].length > MAX_EXCLUDED_EVENT_TYPE_CHARS)) {
        // 長さはサーバーと同じく、文字（コードポイント）の数で数える。
        report('exclude_event_types', 'exclude_event_types_limit')
      }
    }
    const { conditions, expiry_days: days, sensor_level: level } = config
    if ('expiry_days' in config) {
      if (rule_type !== 'entity_state') report('expiry_days', 'expiry_days_rule_type')
      else if (Array.isArray(conditions) && !conditions.some((id) => EXPIRY_CONDITIONS.includes(id))) {
        report('expiry_days', 'expiry_days_unused')
      } else if (typeof days !== 'number' || !Number.isInteger(days) || days < 1 || days > 3650) {
        report('expiry_days', 'expiry_days')
      }
    }
    if ('sensor_level' in config) {
      if (rule_type !== 'entity_state') report('sensor_level', 'sensor_level_rule_type')
      else if (Array.isArray(conditions) && !conditions.includes('sensor')) report('sensor_level', 'sensor_level_unused')
      else if (level !== 'red' && level !== 'yellow') report('sensor_level', 'sensor_level')
    }
    if (rule_type !== 'entity_state') {
      if ('conditions' in config) report('conditions', 'conditions_rule_type')
    } else if (
      !Array.isArray(conditions) || conditions.length === 0 || conditions.some((id) => typeof id !== 'string')
    ) {
      report('conditions', 'conditions')
    } else {
      const unknown = [...new Set<string>(conditions)].filter(
        (id) => !(ENTITY_STATE_CONDITIONS as readonly string[]).includes(id),
      )
      if (unknown.length > 0) report('conditions', 'conditions_unknown', { unknown: unknown.join(', ') })
    }
  })
})

export type AlertRulesFile = z.infer<typeof alertRulesFileSchema>

/** `POST /api/alerts/rules/import` のレスポンス */
export const alertRulesImportResponseSchema = z.object({
  rules_count: z.number(),
  /** 発火時の材料の保存（Issue #577）が、この読み込みで入った・外れたルールの数。古いサーバーには無い。 */
  capture_evidence_enabled: z.number().int().nonnegative().default(0),
  capture_evidence_disabled: z.number().int().nonnegative().default(0),
  /** 読み込んだルールの通知先のうち、サーバーの設定に無い名前（Issue #576）。古いサーバーには無い。 */
  unknown_notify_targets: z.array(z.string()).default([]),
})

export type AlertRulesImportResponse = z.infer<typeof alertRulesImportResponseSchema>

/**
 * 現在のルール一覧から、アラートルールのファイル保存用オブジェクトを組み立てる。
 */
export function buildAlertRulesExportPayload(rows: readonly AlertRuleRow[]): AlertRulesFile {
  const rules: AlertRuleExportEntry[] = rows.map((r) =>
    alertRuleExportEntrySchema.parse({
      name: r.name,
      rule_type: r.rule_type,
      is_enabled: r.is_enabled,
      alert_level: r.alert_level,
      config: r.config,
      notify_targets: r.notify_targets,
    }),
  )
  return alertRulesFileShape.parse({
    format: 'vea-alert-rules',
    version: 1,
    exportedAt: new Date().toISOString(),
    rules,
  })
}
