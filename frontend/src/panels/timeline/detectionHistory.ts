import type { TimelineDetectedPattern, TimelineDetectionHistory } from '../../api/schemas'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'

/**
 * 検知のカードの「過去の検知」の 1 行（Issue #574 の PR C、計画書 3.6）。
 *
 * - 「初めて」は、記録している（``recorded``）0 回のときだけ書き、記録の始まりを必ず添える。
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

function time(value: string, timeZone: string): string {
  return formatIsoInTimeZone(value, timeZone, { omitSeconds: true })
}

function body(history: TimelineDetectionHistory, timeZone: string, group: boolean): string {
  const since = history.recorded_since ? time(history.recorded_since, timeZone) : null
  const count = history.count
  if (history.status === 'recorded' && typeof count === 'number' && since !== null) {
    if (count === 0) {
      return group ? `まとまりとしては、記録の始まり（${since}）以降では初めて` : `記録の始まり（${since}）以降では初めて`
    }
    const last = history.last_first_utc ? `（前回 ${time(history.last_first_utc, timeZone)}）` : ''
    return `${group ? 'まとまりとして ' : ''}${since} 以降に ${count} 回${last}`
  }
  const reason = history.status === 'not_recorded' ? history.reason : null
  if (reason === 'before_recorded_since') {
    return `${since ? `記録の始まり（${since}）` : '記録の始まり'}より前に始まった検知のため、過去の回数は分かりません`
  }
  const cause = (reason && Object.hasOwn(NOT_RECORDED, reason) ? NOT_RECORDED[reason] : null) ?? '記録していないため'
  return `${cause}、過去の回数は分かりません`
}

/** カードに出す 1 行。``history`` が無い（保存済みの古い結果・まとまりのメンバーで引けない）ときは null。 */
export function detectionHistoryText(
  history: TimelineDetectionHistory | null | undefined,
  { timeZone, group = false, saved = false }: { timeZone: string; group?: boolean; saved?: boolean },
): string | null {
  if (!history) return null
  return `過去の検知: ${body(history, timeZone, group)}${saved ? '（保存した時点の値）' : ''}`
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
