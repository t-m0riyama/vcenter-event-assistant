/**
 * 状態と期限のルールの条件と、期限の日数・センサーの重さ（Issue #576 の C3・C4。サーバー側は `entity_state_judgement.py` と `schemas/alerts.py`）。
 *
 * 日数は文字のまま持つ（`alertRuleDurations.ts` と同じ理由）。期限の条件が 1 つも無い間は、下書きの日数を、変更の判定・検証・
 * 送信のどれでも無視する（欄が出ていないので）。センサーの重さも、センサーの条件が無い間は同じ。重さは 2 択なので、省略と使えない値は、
 * サーバーの評価と同じく「赤だけ」として持つ（`key_by` と同じ）。
 */
import { ApiError } from '../../api'
import { EXPIRY_CONDITIONS } from '../../api/schemas/alerts'
import { isStateCondition, stateConditionLabel } from '../../alerts/stateConditions'
import type { FieldErrors } from '../../hooks/useFieldErrors'
import { asciiDigits } from './alertRuleDurations'

/** 画面に並ぶ順。 */
export const STATE_FIELDS = ['conditions', 'sensor_level', 'expiry_days'] as const
export type StateField = (typeof STATE_FIELDS)[number]
/** 知らせるセンサーの重さ。設定に無ければ赤だけ。 */
export type SensorLevel = 'red' | 'yellow'
export interface StateValues {
  conditions: string[]
  expiry_days: string
  sensor_level: SensorLevel
}
type StateConfig = { conditions?: unknown; expiry_days?: unknown; sensor_level?: unknown }

export const STATE_FIELD_LABELS: Record<StateField, string> = {
  conditions: '条件',
  expiry_days: '期限の何日前から知らせるか（日）',
  sensor_level: '知らせるセンサーの重さ',
}

const MAX_DAYS = 3650
const RANGE_MESSAGE = `1〜${MAX_DAYS} の整数（日）で入力してください。空にすると、サーバーの設定の日数を使います。`
const STORED_MESSAGE = '保存されている値は使えないため、サーバーの設定の日数で判定しています。'

function isUsableDays(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= MAX_DAYS
}

/** 保存されている条件（重複は除く）。読めない形なら空。 */
export function storedConditions(value: unknown): string[] {
  return Array.isArray(value) ? [...new Set(value.map(String))] : []
}

/** 保存されている日数を欄の文字にする。使えない値は JSON の形で出す（使える値と見分けるため）。 */
export function expiryDaysText(value: unknown): string {
  return value === undefined ? '' : isUsableDays(value) ? String(value) : JSON.stringify(value)
}

/** 欄の文字を日数にする。空は undefined（サーバーの設定の日数）、使えなければ null。 */
function parseExpiryDays(text: string): number | undefined | null {
  const normalized = asciiDigits(text).trim()
  if (normalized === '') return undefined
  const days = /^[0-9]+$/.test(normalized) ? Number(normalized) : null
  return isUsableDays(days) ? days : null
}

/** 同じ日数か（全角と半角は同じ）。使えない値は、文字が同じときだけ同じとする。 */
export function sameExpiryDays(left: string, right: string): boolean {
  if (left === right) return true
  const days = parseExpiryDays(left)
  return days !== null && days === parseExpiryDays(right)
}

export function hasExpiryCondition(conditions: readonly string[]): boolean {
  return conditions.some((id) => EXPIRY_CONDITIONS.includes(id))
}

export function hasSensorCondition(conditions: readonly string[]): boolean {
  return conditions.includes('sensor')
}

export function sensorLevelOf(value: unknown): SensorLevel {
  return value === 'yellow' ? 'yellow' : 'red'
}

/** 効かない日数・重さ（その条件が無い）と、使えない重さを外す。残すと 422 になる。 */
export function dropUnusedStateKeys<C extends StateConfig>(config: C, conditions: readonly string[]): C {
  const next: C = { ...config }
  if (!hasExpiryCondition(conditions)) delete next.expiry_days
  if (!hasSensorCondition(conditions) || (next.sensor_level !== 'red' && next.sensor_level !== 'yellow')) delete next.sensor_level
  return next
}

/**
 * 設定に条件と日数と重さを入れる。空の日数はキーを消す。赤だけ（既定）はキーを送らず、保存済みの `"red"` は残す。
 */
export function setStateConfig<C extends StateConfig>(config: C, values: StateValues): C {
  const next: C = { ...config, conditions: values.conditions }
  const days = hasExpiryCondition(values.conditions) ? parseExpiryDays(values.expiry_days) : undefined
  if (days) next.expiry_days = days
  else delete next.expiry_days
  if (sensorLevelOf(next.sensor_level) !== values.sensor_level) {
    if (values.sensor_level === 'yellow') next.sensor_level = 'yellow'
    else delete next.sensor_level
  }
  return dropUnusedStateKeys(next, values.conditions)
}

/**
 * 一覧に出す条件の文。日数は、保存されているときだけ添える（省略したときの日数は、画面では分からない）。センサーは、黄も知らせるときだけ添える。要約は 2 行で切れるので、
 * 条件より前に置く。
 */
export function stateSummary(config: StateConfig): string {
  const conditions = storedConditions(config.conditions)
  if (conditions.length === 0) return '条件なし'
  const text = conditions
    .map((id) => stateConditionLabel(id) + (id === 'sensor' && config.sensor_level === 'yellow' ? '（黄も）' : ''))
    .join('、')
  const days = config.expiry_days
  if (!hasExpiryCondition(conditions) || days === undefined) return text
  return `${isUsableDays(days) ? `期限の ${days} 日前から` : '日数に使えない値あり'}・${text}`
}

/**
 * 欄ごとの理由。`stored` は保存されている値で、触っていない使えない値には別の理由を出す。この版で使えない条件は、版を戻した
 * ときに残りうる。評価は飛ばすだけだが、設定を送ると 422 になる。
 */
export function stateErrors(values: StateValues, stored?: StateValues, canEdit = true): FieldErrors<StateField> {
  const errors: FieldErrors<StateField> = {}
  const unknown = values.conditions.filter((id) => !isStateCondition(id))
  if (values.conditions.length === 0) {
    errors.conditions = '条件を 1 つ以上選んでください。'
  } else if (unknown.length > 0) {
    errors.conditions = `この版で使えない条件（${unknown.join('、')}）は、判定していません。${canEdit ? '条件などを変えて保存するには、外してください。' : ''}`
  }
  if (hasExpiryCondition(values.conditions) && parseExpiryDays(values.expiry_days) === null) {
    if (stored?.expiry_days !== values.expiry_days) errors.expiry_days = RANGE_MESSAGE
    else errors.expiry_days = canEdit ? `${STORED_MESSAGE}${RANGE_MESSAGE}` : STORED_MESSAGE
  }
  return errors
}

/** サーバーが断った条件の ID（誤りの印を付ける条件）。条件の理由の 422 でなければ空。 */
export function rejectedConditions(error: unknown): string[] {
  if (!(error instanceof ApiError) || typeof error.detail !== 'string') return []
  return error.detail.match(/unknown entity_state conditions: (.+)/)?.[1].split(', ') ?? []
}

/**
 * 保存の 422 を欄の理由にする。条件と日数の理由でなければ null。サーバーの英語の文を照合する（文は
 * tests/test_entity_state_alert_flow.py と tests/test_entity_state_expiry_flow.py で固定している）。
 */
export function stateServerErrors(error: unknown): FieldErrors<StateField> | null {
  if (!(error instanceof ApiError) || error.status !== 422 || typeof error.detail !== 'string') return null
  const rejected = rejectedConditions(error)
  if (rejected.length > 0) {
    const names = rejected.map(stateConditionLabel).join('、')
    return { conditions: `サーバーが受け付けない条件があります（${names}）。外してから保存してください。` }
  }
  // 新しい版で足した項目が、版を戻した後に残っているとき。
  const extra = error.detail.match(/entity_state config does not accept: (.+)/)?.[1]
  if (extra) return { conditions: `サーバーが受け付けない設定（${extra}）が残っているため、保存できません。ルールを作り直してください。` }
  if (error.detail.includes('config.conditions must be')) return { conditions: '条件を 1 つ以上選んでください。' }
  if (error.detail.includes('config.expiry_days must be')) return { expiry_days: RANGE_MESSAGE }
  if (error.detail.includes('config.sensor_level must be')) return { sensor_level: 'サーバーが受け付けない重さです。選び直してください。' }
  return null
}
