import type { TimelineDetectedPattern, TimelineDetectionHistory } from '../../api/schemas'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'

/**
 * 検知のカードの「過去の検知」の 1 行（Issue #574 の PR C、計画書 3.6）。
 *
 * - 「初めて」は、記録している（``recorded``）0 回のときだけ書き、記録の始まりを必ず添える。
 * - 見えている行は記録の始まりを日付だけ、前回を月日と時刻にする（1366px で 1 行に収める）。日時の全体は title と「説明」に置く。
 * - 回数は目安なので、2 回以上は「約 N 回」、1 回は「1 回（目安）」と書く。
 * - 記録していない（``not_recorded``）・知らない状態・回数の無い応答は、理由ごとに「分かりません」と書く。「0 回」とは書かない。
 * - まとまりは「まとまりとして」と書く（2 台以上のまとまりとして記録された回数で、ホストの回数とは違う）。
 * - 記録の始まりはサーバーが保持期間と合わせて決めた値をそのまま使う（画面で計算し直さない）。
 */
export const DETECTION_HISTORY_NOTE =
  '過去の検知の回数は、検知の記録（定期的なジョブ）から数えた目安です。同じパターンでも、原因が同じとは限りません。'

const NOT_RECORDED: Readonly<Record<string, string>> = {
  disabled: '検知の記録を止めているため',
  no_cursor: 'この vCenter の検知の記録がまだ無いため',
  stale: '検知の記録のジョブが動いていないため',
}

function formatter(timeZone: string, options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat | null {
  try {
    return new Intl.DateTimeFormat(undefined, { ...options, timeZone })
  } catch {
    return null
  }
}

function formatWith(value: string, timeZone: string, options: Intl.DateTimeFormatOptions): string {
  const ms = parseApiUtcInstantMs(value)
  const format = formatter(timeZone, options)
  if (Number.isNaN(ms) || format === null) return formatIsoInTimeZone(value, timeZone, { omitSeconds: true })
  return format.format(new Date(ms))
}

/** 見えている行の記録の始まり（年月日だけ。1366px で 1 行に収めるため）。 */
export function historyDate(value: string, timeZone: string): string {
  return formatWith(value, timeZone, { year: 'numeric', month: '2-digit', day: '2-digit' })
}

/** 見えている行の前回（月日と時刻）。 */
export function historyShortTime(value: string, timeZone: string): string {
  return formatWith(value, timeZone, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
}

function full(value: string, timeZone: string): string {
  return formatIsoInTimeZone(value, timeZone, { omitSeconds: true })
}

/** 回数の書き方。どの回数でも目安と分かるようにする（2 回以上は「約」、1 回は「（目安）」）。 */
function countText(count: number, last: string | null): string {
  if (count === 1) return ` 1 回（目安${last ? `。前回 ${last}` : ''}）`
  return `約 ${count} 回${last ? `（前回 ${last}）` : ''}`
}

function body(history: TimelineDetectionHistory, timeZone: string, group: boolean): string {
  const since = history.recorded_since ? historyDate(history.recorded_since, timeZone) : null
  const count = history.count
  if (history.status === 'recorded' && typeof count === 'number' && since !== null) {
    if (count === 0) {
      const first = `記録の始まり（${since}）以降の記録では初めて`
      return group ? `まとまりとしては、${first}` : first
    }
    const last = history.last_first_utc ? historyShortTime(history.last_first_utc, timeZone) : null
    return `${group ? 'まとまりとして ' : ''}${since} 以降に${countText(count, last)}`
  }
  const reason = history.status === 'not_recorded' ? history.reason : null
  if (reason === 'before_recorded_since') {
    return `${since ? `記録の始まり（${since}）` : '記録の始まり'}より前に始まった検知のため、過去の回数は分かりません`
  }
  const cause = (reason && Object.hasOwn(NOT_RECORDED, reason) ? NOT_RECORDED[reason] : null) ?? '記録していないため'
  return `${cause}、過去の回数は分かりません`
}

/** 日時の全体（title と「説明」の中に置く）。 */
function detail(history: TimelineDetectionHistory, timeZone: string): string {
  const parts: string[] = []
  if (history.recorded_since) parts.push(`記録の始まり ${full(history.recorded_since, timeZone)}。`)
  if (history.last_first_utc) {
    const end = history.last_last_utc && history.last_last_utc !== history.last_first_utc
      ? ` ～ ${full(history.last_last_utc, timeZone)}` : ''
    parts.push(`前回 ${full(history.last_first_utc, timeZone)}${end}。`)
  }
  return parts.join('')
}

export type DetectionHistoryLine = { text: string; detail: string }

/** カードに出す 1 行と、日時の全体。``history`` が無い（保存済みの古い結果・まとまりのメンバーで引けない）ときは null。 */
export function detectionHistoryLine(
  history: TimelineDetectionHistory | null | undefined,
  { timeZone, group = false, saved = false }: { timeZone: string; group?: boolean; saved?: boolean },
): DetectionHistoryLine | null {
  if (!history) return null
  return {
    text: `過去の検知: ${body(history, timeZone, group)}${saved ? '（保存した時点の値）' : ''}`,
    detail: detail(history, timeZone),
  }
}

function memberKey(pattern: TimelineDetectedPattern): string {
  return JSON.stringify([
    pattern.pattern_id, pattern.vcenter_id, pattern.entity_moid, pattern.device_id ?? null, pattern.first_utc, pattern.last_utc,
  ])
}

/**
 * まとまりのメンバー（``history`` を持たない）の過去の回数を、同じ応答の検知の一覧（``detected_patterns``）から引く。
 * 一覧は上位 20 件までなので、引けないメンバーは null（何も出さない。0 回とは書かない）。
 */
export function memberHistoryFinder(
  detections: readonly TimelineDetectedPattern[],
): (member: TimelineDetectedPattern) => TimelineDetectionHistory | null {
  const byKey = new Map<string, TimelineDetectionHistory>()
  for (const detection of detections) {
    if (detection.history) byKey.set(memberKey(detection), detection.history)
  }
  return (member) => byKey.get(memberKey(member)) ?? null
}
