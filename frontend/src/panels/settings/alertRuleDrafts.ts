/**
 * 設定 → アラートの行の中で編集している値（下書き）の扱い。
 *
 * 下書きは比較の基準になるサーバの値・版・ルール種別と、利用者の変更を持つ。
 * - `base`: 編集開始時または再照合時に読んだ値
 * - `baseRevision` / `baseRuleType`: 基準の版とルール種別
 * - `edits`: 利用者が `base` から変えた項目だけ
 * - `conflict`: 再照合や保存で、この下書きを適用できない変更が見つかった
 *
 * 一覧を読み直すたびに `reconcileAlertRuleDrafts` で 3 つを比べ直す。
 * - 利用者が触っていない項目は、読み直した値をそのまま出す（`edits` に無いので重ならない）
 * - 利用者の値とサーバの値が同じになった項目は `edits` から外す
 * - 利用者が変えた項目がサーバで別の値に変わっていたら `conflict` にし、利用者が
 *   「編集を破棄して読み直す」を選ぶまで保存させない（黙ってどちらかで上書きしない）
 */

import type { AlertRuleRow } from '../../api/schemas'
import { excludedTypesText, sameExcludedTypes } from './alertRuleBaseline'
import { durationText, sameDuration } from './alertRuleDurations'
import {
  expiryDaysText,
  hasExpiryCondition,
  hasSensorCondition,
  sameExpiryDays,
  sensorLevelOf,
  storedConditions,
  type SensorLevel,
  type StateValues,
} from './alertRuleStates'

export type AlertLevel = 'critical' | 'error' | 'warning'

/** 障害パターンのルールの通知のまとめ方（Issue #573）。設定に無ければホストごと。 */
export type AlertRuleGrouping = 'host' | 'shared'

/** イベントスコアのルールのアラートの分け方（Issue #576）。設定に無ければイベント種別ごと。 */
export type AlertRuleKeyBy = 'event_type' | 'entity'

export interface EditDraft {
  name: string
  alert_level: AlertLevel
  is_enabled: boolean
  threshold: number
  metric_key: string
  cooldown_minutes: number
  pattern_ids: string[]
  grouping: AlertRuleGrouping
  key_by: AlertRuleKeyBy
  /** 発火の時点の材料を保存するか（Issue #577）。設定の値が JSON の true のときだけ真。 */
  capture_evidence: boolean
  /** 続いた時間の条件（Issue #576）。欄の文字のまま持つ（`alertRuleDurations.ts`）。 */
  for_minutes: string
  resolve_minutes: string
  /** 状態と期限のルールの条件の ID と、期限の日数（Issue #576）。日数は欄の文字のまま持つ（`alertRuleStates.ts`）。 */
  conditions: string[]
  expiry_days: string
  /** 知らせるセンサーの重さ（Issue #576 の C4）。省略と使えない値は、評価と同じく赤だけ。 */
  sensor_level: SensorLevel
  /** 平常との比較のルールで除く種別（Issue #576 の D2）。1 行に 1 つの欄の文字のまま持つ（`alertRuleBaseline.ts`）。 */
  exclude_event_types: string
  /** 通知先（Issue #576 の E4）。null は未設定（メールだけ）で、`['email']` と区別する。 */
  notify_targets: string[] | null
}

export interface AlertRuleDraftSource {
  id: number
  created_at: string
  revision: string
  name: string
  rule_type: AlertRuleRow['rule_type']
  alert_level: string
  is_enabled: boolean
  /** 古いサーバーの応答には無い。 */
  notify_targets?: string[] | null
  config: {
    threshold?: number
    metric_key?: string
    cooldown_minutes?: number
    pattern_ids?: string[]
    grouping?: unknown
    capture_evidence?: unknown
    key_by?: unknown
    for_minutes?: unknown
    resolve_minutes?: unknown
    conditions?: unknown
    /** 平常との比較のルールで除くイベントの種別（Issue #576） */
    exclude_event_types?: unknown
    expiry_days?: unknown
    sensor_level?: unknown
  }
}

export interface AlertRuleDraft {
  base: EditDraft
  baseRevision: string
  baseRuleType: AlertRuleDraftSource['rule_type']
  edits: Partial<EditDraft>
  conflict: boolean
}

export type AlertRuleDrafts = Record<string, AlertRuleDraft>

/**
 * 下書きのキー。削除した後に同じ id が使い回されても（SQLite など）、別のルールの下書きを
 * 重ねないよう作成日時も含める。
 */
export function draftKey(rule: Pick<AlertRuleDraftSource, 'id' | 'created_at'>): string {
  return `${rule.id}:${rule.created_at}`
}

/** 設定のまとめ方。省略（と、サーバが受け付けない値）はホストごととして出す。 */
export function groupingOf(config: AlertRuleDraftSource['config']): AlertRuleGrouping {
  return config.grouping === 'shared' ? 'shared' : 'host'
}

/** 発火の時点の材料を保存する設定か。サーバーが集めるのと同じく、値が true そのもののときだけ真。 */
export function capturesEvidence(config: AlertRuleDraftSource['config']): boolean {
  return config.capture_evidence === true
}

/** アラートの分け方（`key_by`。Issue #576）が、サーバーの受け付ける値か。イベントスコアのルールだけの設定。 */
export function hasUsableKeyBy({ rule_type, config }: Pick<AlertRuleDraftSource, 'rule_type' | 'config'>): boolean {
  return rule_type === 'event_score' && (config.key_by === 'event_type' || config.key_by === 'entity')
}

/** ルールのアラートの分け方。省略、使えない値、ほかの種類に残った値は、サーバーの評価と同じく種別ごととして出す。 */
export function keyByOf(rule: Pick<AlertRuleDraftSource, 'rule_type' | 'config'>): AlertRuleKeyBy {
  return hasUsableKeyBy(rule) && rule.config.key_by === 'entity' ? 'entity' : 'event_type'
}

/** サーバのルールを、編集欄に出す値の形にする。 */
export function editValuesFromRule(rule: AlertRuleDraftSource): EditDraft {
  return {
    name: rule.name,
    alert_level: rule.alert_level as AlertLevel,
    is_enabled: rule.is_enabled,
    threshold: Number(rule.config.threshold ?? 0),
    metric_key: rule.config.metric_key ?? '',
    cooldown_minutes: Number(rule.config.cooldown_minutes ?? 10),
    pattern_ids: rule.config.pattern_ids ?? [],
    grouping: groupingOf(rule.config),
    key_by: keyByOf(rule),
    capture_evidence: capturesEvidence(rule.config),
    for_minutes: durationText(rule.config.for_minutes),
    resolve_minutes: durationText(rule.config.resolve_minutes),
    conditions: storedConditions(rule.config.conditions),
    expiry_days: expiryDaysText(rule.config.expiry_days),
    sensor_level: sensorLevelOf(rule.config.sensor_level),
    exclude_event_types: excludedTypesText(rule.config.exclude_event_types),
    notify_targets: rule.notify_targets ?? null,
  }
}

function fieldsOf(values: Partial<EditDraft>): (keyof EditDraft)[] {
  return Object.keys(values) as (keyof EditDraft)[]
}

/** パターン・条件・通知先の選択は順序に関係なく比べる。 */
export function samePatternIds(left: readonly string[], right: readonly string[]): boolean {
  const ids = new Set(left)
  return ids.size === new Set(right).size && right.every((id) => ids.has(id))
}

/** 保存すると、状態と期限の条件・日数・重さが同じになるか。日数と重さは、その条件があるときだけ比べる（無ければ送らない）。 */
export function sameStateValues(left: StateValues, right: StateValues): boolean {
  return samePatternIds(left.conditions, right.conditions)
    && (!hasExpiryCondition(right.conditions) || sameExpiryDays(left.expiry_days, right.expiry_days))
    && (!hasSensorCondition(right.conditions) || left.sensor_level === right.sensor_level)
}

function sameValue(left: EditDraft[keyof EditDraft] | undefined, right: EditDraft[keyof EditDraft]): boolean {
  return Array.isArray(left) && Array.isArray(right) ? samePatternIds(left, right) : left === right
}

/** 照合のときの比べ方。続いた時間・期限の日数・除く種別は、書き方が違っても同じ値なら同じとみなす（`１０` と 10、時間の 0 と空、空の行）。 */
function sameSetting(field: keyof EditDraft, left: EditDraft[keyof EditDraft] | undefined, right: EditDraft[keyof EditDraft]): boolean {
  if (field === 'for_minutes' || field === 'resolve_minutes') return sameDuration(String(left), String(right))
  if (field === 'expiry_days') return sameExpiryDays(String(left), String(right))
  if (field === 'exclude_event_types') return sameExcludedTypes(String(left), String(right))
  return sameValue(left, right)
}

/** 編集欄に出す値（サーバの値に、利用者が変えた項目だけを重ねる）。 */
export function draftValues(rule: AlertRuleDraftSource, draft: AlertRuleDraft | undefined): EditDraft {
  return { ...editValuesFromRule(rule), ...draft?.edits }
}

/**
 * 利用者の入力を下書きに入れる。`base` と同じ値に戻した項目は外し、何も残らなければ
 * 下書きごと捨てる（変えた項目が無ければ、競合の印も意味を持たない）。
 */
export function applyAlertRuleEdit(
  drafts: AlertRuleDrafts,
  rule: AlertRuleDraftSource,
  patch: Partial<EditDraft>,
): AlertRuleDrafts {
  const key = draftKey(rule)
  const prev = drafts[key] ?? {
    base: editValuesFromRule(rule),
    baseRevision: rule.revision,
    baseRuleType: rule.rule_type,
    edits: {},
    conflict: false,
  }
  const edits: Partial<EditDraft> = { ...prev.edits, ...patch }
  for (const field of fieldsOf(edits)) {
    if (sameValue(edits[field], prev.base[field])) delete edits[field]
  }
  const next = { ...drafts }
  if (fieldsOf(edits).length === 0) delete next[key]
  else next[key] = { ...prev, edits }
  return next
}

/** 下書きを捨てる（保存・削除・「編集を破棄して読み直す」の後）。 */
export function discardAlertRuleDraft(drafts: AlertRuleDrafts, rule: AlertRuleDraftSource): AlertRuleDrafts {
  const key = draftKey(rule)
  if (!(key in drafts)) return drafts
  const next = { ...drafts }
  delete next[key]
  return next
}

/** 保存時にサーバーが変更または削除を検出した行を競合にする。 */
export function markAlertRuleDraftConflict(drafts: AlertRuleDrafts, rule: AlertRuleDraftSource): AlertRuleDrafts {
  const key = draftKey(rule)
  const draft = drafts[key]
  if (!draft || draft.conflict) return drafts
  return { ...drafts, [key]: { ...draft, conflict: true } }
}

/**
 * 読み直した一覧と下書きを比べ直す。変化が無ければ同じオブジェクトを返す（再描画を増やさない）。
 * - 一覧に無いルール（削除されたもの、id が使い回されたもの）の下書きは捨てる
 * - `base` と版を読み直した値にする
 * - 利用者の値とサーバの値が同じになった項目は外す
 * - ルール種別や編集中の項目もサーバで変わっていたら競合にする
 */
export function reconcileAlertRuleDrafts(
  drafts: AlertRuleDrafts,
  rules: readonly AlertRuleDraftSource[],
): AlertRuleDrafts {
  const byKey = new Map(rules.map((rule) => [draftKey(rule), rule]))
  let changed = false
  const next: AlertRuleDrafts = {}
  for (const [key, draft] of Object.entries(drafts)) {
    const rule = byKey.get(key)
    if (!rule) {
      changed = true
      continue
    }
    if (draft.conflict) {
      next[key] = draft
      continue
    }
    if (rule.rule_type !== draft.baseRuleType) {
      changed = true
      next[key] = { ...draft, conflict: true }
      continue
    }
    const current = editValuesFromRule(rule)
    const edits: Partial<EditDraft> = {}
    let conflict = false
    // 条件を外した（欄を出していない）間の日数と重さは、利用者の変更ではない。残すと、サーバーでその条件が足されたときに
    // 復活するか、競合になる。
    const conditions = draft.edits.conditions ?? draft.base.conditions
    const daysHidden = !hasExpiryCondition(conditions)
    const levelHidden = !hasSensorCondition(conditions)
    for (const field of fieldsOf(draft.edits)) {
      if ((field === 'expiry_days' && daysHidden) || (field === 'sensor_level' && levelHidden)) continue
      const mine = draft.edits[field]
      if (sameValue(mine, current[field])) continue
      if (!sameSetting(field, current[field], draft.base[field])) {
        // サーバの新しい値と同じか、元の値から変えていない（空の欄の 0 など）なら、利用者の変更ではない。
        if (sameSetting(field, mine, current[field]) || sameSetting(field, mine, draft.base[field])) continue
        conflict = true
      }
      ;(edits as Record<string, unknown>)[field] = mine
    }
    const baseChanged = fieldsOf(current).some((field) => !sameValue(current[field], draft.base[field]))
    const editsChanged = fieldsOf(edits).length !== fieldsOf(draft.edits).length
    if (fieldsOf(edits).length === 0) {
      changed = true
      continue
    }
    if (!baseChanged && !editsChanged && !conflict && rule.revision === draft.baseRevision) {
      next[key] = draft
      continue
    }
    changed = true
    next[key] = { ...draft, base: current, baseRevision: rule.revision, edits, conflict }
  }
  return changed ? next : drafts
}
