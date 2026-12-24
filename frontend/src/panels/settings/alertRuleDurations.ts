/**
 * メトリクスのルールの続いた時間の条件（Issue #576 の A2。サーバー側は `metric_run.py` と `schemas/alerts.py`）。
 *
 * 欄の値は文字のまま持つ。`type="number"` の欄や数での持ち方では、誤った入力が空（＝条件なし）と見分けられない。
 */
import { ApiError } from '../../api'
import type { FieldErrors } from '../../hooks/useFieldErrors'

/** 画面に並ぶ順。 */
export const DURATION_FIELDS = ['for_minutes', 'resolve_minutes'] as const
export type DurationField = (typeof DURATION_FIELDS)[number]
export type DurationTexts = Record<DurationField, string>

export const DURATION_LABELS: Record<DurationField, string> = {
  for_minutes: '発火までの時間（分）',
  resolve_minutes: '解消までの時間（分）',
}

const MAX_MINUTES = 1440
const RANGE = `0〜${MAX_MINUTES} の整数（分）`
const RANGE_MESSAGE = `${RANGE}で入力してください。`
const STORED_MESSAGE = '保存されている値は使えないため、条件なしとして判定しています。'

function isUsable(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 && value <= MAX_MINUTES
}

/**
 * 保存されている値を欄の文字にする。前の版の API は使えない値を断らなかったので、そのときは JSON の形で出す
 * （文字列の "10" を 10 と出すと、使える値と見分けられず、打ち直しても変更にならない）。
 */
export function durationText(value: unknown): string {
  return value === undefined ? '' : isUsable(value) ? String(value) : JSON.stringify(value)
}

/** 全角の数字だけを半角にする（NFKC では「10²」が 102、「⑩」が 10 になる）。 */
export function asciiDigits(text: string): string {
  return text.replace(/[０-９]/g, (digit) => String.fromCharCode(digit.charCodeAt(0) - 0xfee0))
}

/** 欄の文字を分にする。空は 0（条件なし）、全角の数字は半角と同じ。使えなければ null。 */
export function parseDurationMinutes(text: string): number | null {
  const normalized = asciiDigits(text).trim()
  if (normalized === '') return 0
  if (!/^[0-9]+$/.test(normalized)) return null
  const minutes = Number(normalized)
  return isUsable(minutes) ? minutes : null
}

/** 同じ時間か（空と 0、全角と半角は同じ）。使えない値は、文字が同じときだけ同じとする。 */
export function sameDuration(left: string, right: string): boolean {
  if (left === right) return true
  const minutes = parseDurationMinutes(left)
  return minutes !== null && minutes === parseDurationMinutes(right)
}

/** 設定に時間を入れる。条件なし（空と 0）はキーを消す（条件の無い今までのルールと同じ設定にする）。 */
export function setDuration<C extends Partial<Record<DurationField, unknown>>>(config: C, field: DurationField, text: string): C {
  const next = { ...config }
  const minutes = parseDurationMinutes(text)
  if (minutes) next[field] = minutes
  else delete next[field]
  return next
}

/** 一覧の条件の後ろに足す文。 */
export function durationSummary(config: Partial<Record<DurationField, unknown>>): string {
  const { for_minutes, resolve_minutes } = config
  let text = ''
  if (isUsable(for_minutes) && for_minutes > 0) text += `・${for_minutes} 分続いたら発火`
  if (isUsable(resolve_minutes) && resolve_minutes > 0) text += `・しきい値未満が ${resolve_minutes} 分続いたら解消`
  if (DURATION_FIELDS.some((field) => config[field] !== undefined && !isUsable(config[field]))) text += '・時間の条件に使えない値あり'
  return text
}

/** 欄ごとの理由。`stored` は保存されている値の文字で、触っていない使えない値には別の理由を出す。 */
export function durationErrors(values: DurationTexts, stored?: DurationTexts, canEdit = true): FieldErrors<DurationField> {
  const errors: FieldErrors<DurationField> = {}
  for (const field of DURATION_FIELDS) {
    if (parseDurationMinutes(values[field]) !== null) continue
    if (stored?.[field] !== values[field]) errors[field] = RANGE_MESSAGE
    else errors[field] = canEdit ? `${STORED_MESSAGE}空にするか、${RANGE}に直して保存してください。` : STORED_MESSAGE
  }
  return errors
}

/*
 * 次の 2 つはサーバーの英語の文を照合する。文は tests/test_alerts_api.py の test_metric_duration_error_details で
 * 固定している。サーバーの文を変えるときは、ここも直す（直さないと、理由が欄に付かず英語の帯に戻る）。
 */

/** 保持期間の 422（`api/routes/alerts.py` の `_validated_config`）。要る長さと保持の日数。 */
function retentionError(detail: string): { needed: number; days: number } | null {
  const match = detail.match(/for_minutes \/ resolve_minutes needs ([\d.e+]+) minutes of samples, longer than METRIC_RETENTION_DAYS \((\d+)\)/)
  return match ? { needed: Number(match[1]), days: Number(match[2]) } : null
}

/** 項目を名指しした 422（`api/schemas/alerts.py` の `validate_alert_rule_config`）。 */
function namedError(detail: string): { field: DurationField; otherType: boolean } | null {
  const match = detail.match(/config\.(for_minutes|resolve_minutes) (must be an integer|is only for)/)
  return match ? { field: match[1] as DurationField, otherType: match[2] === 'is only for' } : null
}

/**
 * 保存の 422 を欄の理由にする。時間の条件の理由でなければ null。保持期間の理由は両方の項目を挙げるので、
 * 上限を超えた欄のすべてに付ける（上限は、長いほうで決まる要る長さから逆算する）。要る長さは鮮度の窓（画面には渡らない）によるので、画面では先に確かめない。
 */
export function durationServerErrors(error: unknown, values: DurationTexts): FieldErrors<DurationField> | null {
  if (!(error instanceof ApiError) || error.status !== 422 || typeof error.detail !== 'string') return null
  const retention = retentionError(error.detail)
  if (retention) {
    const minutes = DURATION_FIELDS.map((field) => parseDurationMinutes(values[field]) ?? 0)
    const longest = Math.max(...minutes)
    const limit = Math.floor(retention.days * 1440 - (retention.needed - longest))
    const tooLong = `メトリクスの保持期間（${retention.days} 日）より長い計測が要るため、`
    const message = tooLong + (limit >= 1
      ? `保存できません。${limit} 分以下にしてください。`
      : '今のサーバーの設定では時間の条件を使えません。')
    return Object.fromEntries(DURATION_FIELDS.filter((_, index) => (
      minutes[index] > 0 && (minutes[index] === longest || minutes[index] > limit)
    )).map((field) => [field, message]))
  }
  const named = namedError(error.detail)
  return named && { [named.field]: RANGE_MESSAGE }
}

/** ファイルの読み込みの 422 の文。どのルールの理由かはサーバーが返さないので、項目の名前で書く。 */
export function durationImportError(detail: string | null): string | null {
  if (!detail) return null
  const retention = retentionError(detail)
  if (retention) {
    return `for_minutes・resolve_minutes が、メトリクスの保持期間（METRIC_RETENTION_DAYS、${retention.days} 日）に対して長すぎます。短くしてください。`
  }
  const named = namedError(detail)
  if (!named) return null
  return named.otherType
    ? `${named.field} はメトリクスしきい値（metric_threshold）のルールだけに指定できます。ほかの種類のルールからは ${named.field} を消してください。`
    : `${named.field} は ${RANGE}で指定してください（条件を付けないときは項目を消します）。`
}
