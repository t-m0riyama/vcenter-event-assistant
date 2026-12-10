import type { TimelineDetectedPattern, TimelineDetectionHistory } from '../../api/schemas'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'

/**
 * 検知のカードの「過去の検知」の 1 行（Issue #574 の PR C、計画書 3.6）。
 *
 * - 「初めて」は、記録している（``recorded``）0 回のときだけ書き、記録の始まりを必ず添える。
 * - 見えている行は記録の始まりを日付だけ、前回を月日と時刻にする（1366px で 1 行に収める）。日時の全体は title と「説明」に置く。
 * - 回数は目安なので、2 回以上は「約 N 回」、1 回は「1 回（目安）」と書く。
 * - 記録していない（``not_recorded``）・知らない状態・回数の無い応答は「回数は不明（理由）」と書く。「0 回」「初めて」とは書かない。
 *   まとまりのカード（行の幅が約 386px）でも 1366px で 1 行に収まるよう、理由は短く書き、まとまりの行には前回を出さない
 *   （前回の日時は title と「説明」の中にある）。
 * - まとまりは「まとまりとして」と書く（2 台以上のまとまりとして記録された回数で、ホストの回数とは違う）。
 * - 前回は、今年でないときだけ年を付ける。保存した結果は頭に「（保存した時点）」と付ける（行末のかっこと重ねない）。
 * - 記録の始まりはサーバーが保持期間と合わせて決めた値をそのまま使う（画面で計算し直さない）。
 */
export const DETECTION_HISTORY_NOTE =
  '過去の検知の回数は、検知の記録（定期的なジョブ）から数えた目安です。同じパターンでも、原因が同じとは限りません。'

const NOT_RECORDED: Readonly<Record<string, string>> = {
  disabled: '記録を止めている',
  no_cursor: '記録がまだ無い',
  stale: '記録ジョブが動いていない',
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

function yearIn(ms: number, timeZone: string): string | null {
  return formatter(timeZone, { year: 'numeric' })?.format(new Date(ms)) ?? null
}

/** 見えている行の前回（月日と時刻。今年でないときだけ年を付ける）。 */
export function historyShortTime(value: string, timeZone: string, now: number = Date.now()): string {
  const ms = parseApiUtcInstantMs(value)
  const otherYear = !Number.isNaN(ms) && yearIn(ms, timeZone) !== yearIn(now, timeZone)
  return formatWith(value, timeZone, {
    ...(otherYear ? { year: 'numeric' } : {}), month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  })
}

function full(value: string, timeZone: string): string {
  return formatIsoInTimeZone(value, timeZone, { omitSeconds: true })
}

/**
 * 回数の書き方。どの回数でも目安と分かるようにする（2 回以上は「約 N 回」、1 回は「1 回（目安）」）。
 * 数字の前後だけを半角の空白で区切る（「以降に約 12 回」「以降に 1 回」。漢字の「約」の前には空白を入れない）。
 */
function countText(count: number, last: string | null): string {
  const amount = count === 1 ? ' 1 回' : `約 ${count} 回`
  const notes = [count === 1 ? '目安' : null, last ? `前回 ${last}` : null].filter(Boolean).join('。')
  return notes ? `${amount}（${notes}）` : amount
}

function body(history: TimelineDetectionHistory, timeZone: string, group: boolean, now: number): string {
  const since = history.recorded_since ? historyDate(history.recorded_since, timeZone) : null
  const count = history.count
  if (history.status === 'recorded' && typeof count === 'number' && since !== null) {
    if (count === 0) {
      return group ? `まとまりとしては、${since} 以降の記録で初めて` : `記録の始まり（${since}）以降の記録では初めて`
    }
    const last = history.last_first_utc && !group ? historyShortTime(history.last_first_utc, timeZone, now) : null
    return `${group ? 'まとまりとして ' : ''}${since} 以降に${countText(count, last)}`
  }
  const reason = history.status === 'not_recorded' ? history.reason : null
  // 記録の始まりより前に始まった検知は、記録の始まりの日付を書く（日付が無ければ「記録の始まりより前」）
  const cause = reason === 'before_recorded_since'
    ? (since ? `記録は ${since} から` : '記録の始まりより前')
    : (reason && Object.hasOwn(NOT_RECORDED, reason) ? NOT_RECORDED[reason] : null) ?? '記録していない'
  return `${group ? 'まとまりの' : ''}回数は不明（${cause}）`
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
  { timeZone, group = false, saved = false, now = Date.now() }: { timeZone: string; group?: boolean; saved?: boolean; now?: number },
): DetectionHistoryLine | null {
  if (!history) return null
  return {
    text: `過去の検知${saved ? '（保存した時点）' : ''}: ${body(history, timeZone, group, now)}`,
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
