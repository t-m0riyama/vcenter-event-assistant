/**
 * 平常との比較のルールで除くイベントの種別（Issue #576 の D2。サーバー側は `alert_eval_baseline_unusual.py` と `schemas/alerts.py`）。
 *
 * 1 行に 1 つの欄の文字のまま持つ（`alertRuleDurations.ts` と同じ理由。配列で持つと、改行を打った直後の空の行が消える）。
 * 送るときに、サーバーと同じく前後の空白・空の行・重複を除く。件数は、サーバーが重複を除く前に数えるので、除いた後の値で確かめる。
 */
import { ApiError } from '../../api'
import { MAX_EXCLUDED_EVENT_TYPE_CHARS, MAX_EXCLUDED_EVENT_TYPES } from '../../api/schemas/alerts'
import type { FieldErrors } from '../../hooks/useFieldErrors'

export const BASELINE_FIELDS = ['exclude_event_types'] as const
export type BaselineField = (typeof BASELINE_FIELDS)[number]
export interface BaselineValues {
  exclude_event_types: string
}
type BaselineConfig = { exclude_event_types?: unknown }

export const EXCLUDED_TYPES_LABEL = '除く種別（1 行に 1 つ）'
/** 候補の欄。サーバーに送る値ではないので、`BASELINE_FIELDS` には入れない。 */
export const CANDIDATE_FIELD = 'exclude_candidate'
export const CANDIDATE_LEFT_MESSAGE = 'まだ加えていない種別があります。「加える」を押すか、欄を空にしてください。'

export const BASELINE_FIELD_LABELS: Record<BaselineField, string> = { exclude_event_types: '除く種別' }

const LIMIT_MESSAGE = `除く種別は ${MAX_EXCLUDED_EVENT_TYPES} 件まで、1 件 ${MAX_EXCLUDED_EVENT_TYPE_CHARS} 文字までで入力してください。`

const linesOf = (text: string) => text.split(/\r\n|\r|\n/).map((line) => line.trim())

/** 欄の文字を、送る種別の並びにする。 */
export function parseExcludedTypes(text: string): string[] {
  return [...new Set(linesOf(text).filter((line) => line !== ''))]
}

/** 保存されている種別のうち、評価で使われるもの（評価と同じく、使えない値は無視する）。 */
export function storedExcludedTypes(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string' && item.trim() !== '') : []
}

export function excludedTypesText(value: unknown): string {
  return storedExcludedTypes(value).join('\n')
}

/** 保存すると同じ種別になるか（空白・空の行・重複・順序の違いは、同じとみなす）。 */
export function sameExcludedTypes(left: string, right: string): boolean {
  const types = new Set(parseExcludedTypes(left))
  const others = parseExcludedTypes(right)
  return types.size === others.length && others.every((type) => types.has(type))
}

/** 使えない値を外す。残すと、材料の保存などを変えたときに 422 になる。使える値は、空の配列も含めてそのまま残す。 */
export function dropUnusableExcludedTypes<C extends BaselineConfig>(config: C): C {
  const value = config.exclude_event_types
  const usable = storedExcludedTypes(value)
  if (value === undefined || (Array.isArray(value) && value.length === usable.length)) return config
  const next: C = { ...config, exclude_event_types: usable }
  if (usable.length === 0) delete next.exclude_event_types
  return next
}

/** 設定に除く種別を入れる。空ならキーを消す（除く種別の無いルールと同じ設定にする）。 */
export function setExcludedTypes<C extends BaselineConfig>(config: C, text: string): C {
  const types = parseExcludedTypes(text)
  const next: C = { ...config, exclude_event_types: types }
  if (types.length === 0) delete next.exclude_event_types
  return next
}

/** 種別を 1 つ加える。もう入っていれば null。 */
export function appendExcludedType(text: string, type: string): string | null {
  if (parseExcludedTypes(text).includes(type)) return null
  return `${text}${text === '' || /[\r\n]$/.test(text) ? '' : '\n'}${type}`
}

/** 一覧に出す条件の文。 */
export function baselineSummary(excluded: unknown): string {
  const count = storedExcludedTypes(excluded).length
  return `平常より多いイベント種別${count > 0 ? `（除く種別 ${count} 件）` : ''}`
}

export function baselineErrors({ exclude_event_types: text }: BaselineValues): FieldErrors<BaselineField> {
  const tooLong = linesOf(text).findIndex((line) => [...line].length > MAX_EXCLUDED_EVENT_TYPE_CHARS)
  if (tooLong >= 0) {
    return { exclude_event_types: `${tooLong + 1} 行目の種別が、${MAX_EXCLUDED_EVENT_TYPE_CHARS} 文字を超えています。` }
  }
  const { length } = parseExcludedTypes(text)
  if (length <= MAX_EXCLUDED_EVENT_TYPES) return {}
  return { exclude_event_types: `除く種別は ${MAX_EXCLUDED_EVENT_TYPES} 件までです（今は ${length} 件）。減らしてから保存してください。` }
}

/** 保存の 422 を欄の理由にする。除く種別の理由でなければ null（文は tests/test_baseline_alert_flow.py で固定している）。 */
export function baselineServerErrors(error: unknown): FieldErrors<BaselineField> | null {
  if (!(error instanceof ApiError) || error.status !== 422 || typeof error.detail !== 'string') return null
  if (error.detail.includes('config.exclude_event_types must have at most')) return { exclude_event_types: LIMIT_MESSAGE }
  if (error.detail.includes('config.exclude_event_types must be')) {
    return { exclude_event_types: 'サーバーが受け付けない種別があります。1 行に 1 つずつ、種別の名前を入力してください。' }
  }
  return null
}

/** 除く種別のせいでない 422 の文（新しい版で足した項目が、版を戻した後に残っているとき）。直せる欄が無いので、上の帯に出す。 */
export function baselineServerNotice(error: unknown): string | null {
  if (!(error instanceof ApiError) || error.status !== 422 || typeof error.detail !== 'string') return null
  const extra = error.detail.match(/baseline_unusual config does not accept: (.+)/)?.[1]
  return extra ? `サーバーが受け付けない設定（${extra}）が残っているため、保存できません。ルールを作り直してください。` : null
}
