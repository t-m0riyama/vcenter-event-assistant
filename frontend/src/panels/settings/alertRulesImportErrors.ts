import type { ZodIssue } from 'zod'

import { BASELINE_RULE_TYPE_LABEL, STATE_RULE_TYPE_LABEL } from '../../alerts/stateConditions'
import { durationImportError } from './alertRuleDurations'
import { formatImportApiError } from './importExport/fastApiImportError'
import { formatJsonFileParseError, zodIssuePathKey } from './importExport/formatJsonFileParseError'

const GROUPING_MESSAGE = 'grouping は "host"（ホストごと）か "shared"（まとめて通知）で指定してください。'
const GROUPING_RULE_TYPE_MESSAGE =
  'grouping は障害パターン（event_pattern）のルールだけに指定できます。ほかの種類のルールからは grouping を消してください。'
const KEY_BY_MESSAGE = 'key_by は "event_type"（イベント種別ごと）か "entity"（対象ごと）で指定してください。'
const KEY_BY_RULE_TYPE_MESSAGE =
  'key_by はイベントスコア（event_score）のルールだけに指定できます。ほかの種類のルールからは key_by を消してください。'

const CONDITIONS_MESSAGE = `conditions には、${STATE_RULE_TYPE_LABEL}（entity_state）の条件の ID を 1 つ以上の配列で指定してください。`
const CONDITIONS_RULE_TYPE_MESSAGE =
  `conditions は${STATE_RULE_TYPE_LABEL}（entity_state）のルールだけに指定できます。ほかの種類のルールからは conditions を消してください。`

const EXPIRY_DAYS_MESSAGE = 'expiry_days（期限の何日前から知らせるか）は 1〜3650 の整数で指定してください。'
const EXPIRY_DAYS_RULE_TYPE_MESSAGE =
  `expiry_days は${STATE_RULE_TYPE_LABEL}（entity_state）のルールだけに指定できます。ほかの種類のルールからは expiry_days を消してください。`
const EXPIRY_DAYS_UNUSED_MESSAGE =
  'expiry_days は、証明書かライセンスの期限の条件（host_certificate・vcenter_certificate・license）があるルールだけに指定できます。'

const SENSOR_LEVEL_MESSAGE = 'sensor_level（知らせるセンサーの重さ）は "red"（赤だけ）か "yellow"（黄も）で指定してください。'
const SENSOR_LEVEL_RULE_TYPE_MESSAGE =
  `sensor_level は${STATE_RULE_TYPE_LABEL}（entity_state）のルールだけに指定できます。ほかの種類のルールからは sensor_level を消してください。`
const SENSOR_LEVEL_UNUSED_MESSAGE = 'sensor_level は、センサーの条件（sensor）があるルールだけに指定できます。'

const EXCLUDE_TYPES_MESSAGE = 'exclude_event_types（除くイベントの種別）は、空でない文字列の配列で指定してください。'
const EXCLUDE_TYPES_LIMIT_MESSAGE = 'exclude_event_types（除くイベントの種別）は、200 件まで、1 件 512 文字までで指定してください。'
const EXCLUDE_TYPES_RULE_TYPE_MESSAGE =
  `exclude_event_types は${BASELINE_RULE_TYPE_LABEL}（baseline_unusual）のルールだけに指定できます。ほかの種類のルールからは exclude_event_types を消してください。`

const NOTIFY_TARGETS_MESSAGE = 'notify_targets（通知先）は、"email" か "webhook:名前" の配列（20 件まで）か null で指定してください。'

/** 読み込んだルールの通知先に、サーバーの設定（`ALERT_WEBHOOKS`）に無い名前があったときの文。保存はされている。 */
export function importUnknownTargetsNote(names: readonly string[]): string | null {
  if (names.length === 0) return null
  return `読み込んだルールの通知先に、サーバーの設定に無い名前があります（${names.join('、')}）。ルールは保存しました。`
}

const unknownConditionsMessage = (ids: string) => `このサーバーで使えない条件が指定されています（${ids}）。`

/** 理由のあるルール（「3 件目のルール「名前」: 」）。名前は、ファイルの検証が添えたときだけ書く。ルールの理由でなければ空。 */
function ruleLabel(issue: ZodIssue | undefined): string {
  const [root, index] = issue?.path ?? []
  if (root !== 'rules' || typeof index !== 'number') return ''
  const name = issue?.code === 'custom' ? issue.params?.ruleName : undefined
  return `${index + 1} 件目のルール${typeof name === 'string' ? `「${name}」` : ''}: `
}

/** アラートルール import 時の JSON パースエラーメッセージ。どのルールの理由かを先頭に書く。 */
export function formatAlertRulesFileParseError(err: unknown): string {
  return formatJsonFileParseError(err, (issues) => ruleLabel(issues[0]) + describeAlertRulesZodIssues(issues))
}

/** Zod  issue をアラートルール import 向け日本語に整形する。 */
export function describeAlertRulesZodIssues(issues: readonly ZodIssue[]): string {
  if (issues.length === 0) return 'ファイルの形式が正しくありません。'

  const first = issues[0]
  const pathStr = zodIssuePathKey(first)
  const pathArr = first.path

  if (first.message.includes('重複')) {
    return 'ファイル内で同じルール名（name）が重複しています。ルール名ごとに 1 行だけにしてください。'
  }
  if (pathArr.includes('format')) {
    return '想定したアラートルールファイルではありません。format が "vea-alert-rules" である必要があります。'
  }
  if (pathStr.includes('version')) {
    return 'version（バージョン番号）が不正です。1 以上の整数を指定してください。'
  }
  if (first.code === 'invalid_type' && pathArr.includes('name')) {
    return 'ルール名（name）は文字列で指定してください。'
  }
  if (pathStr.includes('name')) {
    return 'ルール名（name）は 1〜255 文字の文字列として指定してください。'
  }
  if (pathStr.includes('rule_type')) {
    return 'rule_type は "event_score" / "metric_threshold" / "event_pattern" / "entity_state" / "baseline_unusual" のいずれか を指定してください。'
  }
  if (pathStr.includes('alert_level')) {
    return 'alert_level は "critical" / "error" / "warning" のいずれかを指定してください。'
  }
  if (pathStr.includes('is_enabled')) {
    return 'is_enabled は true または false で指定してください。'
  }
  if (pathArr.includes('pattern_ids')) {
    return 'pattern_ids は障害パターン ID の文字列配列で指定してください。'
  }
  if (pathArr.includes('grouping')) {
    return first.message === 'grouping_rule_type' ? GROUPING_RULE_TYPE_MESSAGE : GROUPING_MESSAGE
  }
  if (pathArr.includes('key_by')) {
    return first.message === 'key_by_rule_type' ? KEY_BY_RULE_TYPE_MESSAGE : KEY_BY_MESSAGE
  }
  if (pathArr.includes('conditions')) {
    if (first.message === 'conditions_unknown' && first.code === 'custom') {
      return unknownConditionsMessage(String(first.params?.unknown))
    }
    return first.message === 'conditions_rule_type' ? CONDITIONS_RULE_TYPE_MESSAGE : CONDITIONS_MESSAGE
  }
  if (pathArr.includes('expiry_days')) {
    if (first.message === 'expiry_days_unused') return EXPIRY_DAYS_UNUSED_MESSAGE
    return first.message === 'expiry_days_rule_type' ? EXPIRY_DAYS_RULE_TYPE_MESSAGE : EXPIRY_DAYS_MESSAGE
  }
  if (pathArr.includes('sensor_level')) {
    if (first.message === 'sensor_level_unused') return SENSOR_LEVEL_UNUSED_MESSAGE
    return first.message === 'sensor_level_rule_type' ? SENSOR_LEVEL_RULE_TYPE_MESSAGE : SENSOR_LEVEL_MESSAGE
  }
  if (pathArr.includes('exclude_event_types')) {
    if (first.message === 'exclude_event_types_limit') return EXCLUDE_TYPES_LIMIT_MESSAGE
    return first.message === 'exclude_event_types_rule_type' ? EXCLUDE_TYPES_RULE_TYPE_MESSAGE : EXCLUDE_TYPES_MESSAGE
  }
  if (pathArr.includes('notify_targets')) return NOTIFY_TARGETS_MESSAGE
  if (pathArr.includes('cooldown_minutes')) {
    return 'cooldown_minutes は 1 以上の整数で指定してください。'
  }
  if (pathStr.includes('rules')) {
    return 'rules 配列の形式が正しくありません。各要素に name、rule_type、is_enabled、alert_level、config があるか確認してください。'
  }

  return 'ファイルの形式が想定と異なります。本アプリの「ファイルにエクスポート」で保存した JSON か確認してください。'
}

const API_DETAIL_JA: Record<string, string> = {
  'duplicate name in rules':
    'インポートするルールの中に、同じルール名が重複しています。ファイルを修正するか、エクスポートし直してください。',
}

/** アラートルール import API エラーを表示用に整形する。 */
export function formatAlertRulesImportApiError(err: unknown): string {
  return formatImportApiError(err, {
    apiDetailJa: API_DETAIL_JA,
    format422Message: (detailText) => {
      const unknown = detailText?.match(/unknown event_pattern pattern_ids: ([^/]+)/)?.[1]?.trim()
      if (unknown) return `未定義の障害パターン ID が指定されています（${unknown}）。`
      if (detailText?.includes('config.grouping must be')) return GROUPING_MESSAGE
      if (detailText?.includes('config.grouping is only for event_pattern')) return GROUPING_RULE_TYPE_MESSAGE
      if (detailText?.includes('config.key_by must be')) return KEY_BY_MESSAGE
      if (detailText?.includes('config.key_by is only for event_score')) return KEY_BY_RULE_TYPE_MESSAGE
      // 状態のアラート（Issue #576）。文は tests/test_entity_state_alert_flow.py で固定している。
      if (detailText?.includes('config.conditions must be')) return CONDITIONS_MESSAGE
      if (detailText?.includes('config.conditions is only for entity_state')) return CONDITIONS_RULE_TYPE_MESSAGE
      if (detailText?.includes('config.expiry_days must be')) return EXPIRY_DAYS_MESSAGE
      if (detailText?.includes('config.expiry_days is only for entity_state')) return EXPIRY_DAYS_RULE_TYPE_MESSAGE
      if (detailText?.includes('config.sensor_level must be')) return SENSOR_LEVEL_MESSAGE
      if (detailText?.includes('config.sensor_level is only for entity_state')) return SENSOR_LEVEL_RULE_TYPE_MESSAGE
      const unknownCondition = detailText?.match(/unknown entity_state conditions: ([^/]+)/)?.[1]?.trim()
      if (unknownCondition) return unknownConditionsMessage(unknownCondition)
      const extraKey = detailText?.match(/entity_state config does not accept: ([^/]+)/)?.[1]?.trim()
      if (extraKey) return `${STATE_RULE_TYPE_LABEL}（entity_state）のルールでは使えない設定があります（${extraKey}）。`
      // 平常との比較（Issue #576 の PR D1）。文は tests/test_baseline_alert_flow.py で固定している。
      if (detailText?.includes('config.exclude_event_types must have at most')) return EXCLUDE_TYPES_LIMIT_MESSAGE
      if (detailText?.includes('config.exclude_event_types must be')) return EXCLUDE_TYPES_MESSAGE
      if (detailText?.includes('config.exclude_event_types is only for baseline_unusual')) return EXCLUDE_TYPES_RULE_TYPE_MESSAGE
      const extraBaselineKey = detailText?.match(/baseline_unusual config does not accept: ([^/]+)/)?.[1]?.trim()
      if (extraBaselineKey) return `${BASELINE_RULE_TYPE_LABEL}（baseline_unusual）のルールでは使えない設定があります（${extraBaselineKey}）。`
      if (detailText?.includes('notify_targets')) return NOTIFY_TARGETS_MESSAGE
      const duration = durationImportError(detailText)
      if (duration) return duration
      return 'サーバーが送信内容を検証できませんでした。ルールの値（name、rule_type、alert_level、config）を確認してください。'
    },
  })
}
