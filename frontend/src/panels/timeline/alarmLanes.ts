import { ALARM_NARROW_CLEAR_WINDOW_MS, type AlarmInterval } from '../../api/schemas/alarmHistory'
import { parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'

/** 帯の 1 区切り。添字は件数の推移グラフのバケットの位置（`start`・`end` とも含む）。 */
export type AlarmLaneSegment = {
  start: number
  end: number
  /** solid: 発生していたと分かっている間。uncertain: 終わりが分からない間（斜線で描く）。 */
  kind: 'solid' | 'uncertain'
  /** 表示の期間より前から続いている。 */
  clippedStart: boolean
  /** 表示の期間より後まで続いている（発生中を含む）。 */
  clippedEnd: boolean
}

export type AlarmLaneGrid = {
  /** 最初のバケットの開始時刻（UTC の ISO 8601）。 */
  firstBucketStartUtc: string
  bucketSeconds: number
  bucketCount: number
  /** 表示の期間の終わり（UTC の ISO 8601）。 */
  toUtc: string
}

type Span = { from: number; to: number; kind: AlarmLaneSegment['kind']; continues: boolean }

/** 状態ごとの「塗る範囲」と「斜線の範囲」（時刻、ミリ秒）。 */
function spansOf(interval: AlarmInterval, rangeEnd: number): Span[] {
  const triggered = parseApiUtcInstantMs(interval.triggered_at)
  const lastSeen = parseApiUtcInstantMs(interval.last_seen_at)
  const ended = interval.ended_at ? parseApiUtcInstantMs(interval.ended_at) : null
  switch (interval.state) {
    case 'cleared':
      // 収集が止まっていた後に解消を見つけたときは、表と同じく、最後の確認から解消までを分からない間にする
      if (ended !== null && ended - lastSeen > ALARM_NARROW_CLEAR_WINDOW_MS) {
        return [
          { from: triggered, to: lastSeen, kind: 'solid', continues: false },
          { from: lastSeen, to: ended, kind: 'uncertain', continues: false },
        ]
      }
      return [{ from: triggered, to: ended ?? lastSeen, kind: 'solid', continues: false }]
    case 'open':
      return [{ from: triggered, to: rangeEnd, kind: 'solid', continues: true }]
    case 'open_unknown':
      return [
        { from: triggered, to: lastSeen, kind: 'solid', continues: false },
        { from: lastSeen, to: rangeEnd, kind: 'uncertain', continues: true },
      ]
    case 'unknown':
      return [
        { from: triggered, to: lastSeen, kind: 'solid', continues: false },
        { from: lastSeen, to: ended ?? rangeEnd, kind: 'uncertain', continues: ended === null },
      ]
  }
}

/**
 * アラーム区間を、件数の推移グラフのバケットの位置に直す。期間の外にはみ出す端は最初・最後のバケットに寄せ、
 * はみ出したことを `clippedStart`・`clippedEnd` で返す。期間に 1 つもかからない区切りは返さない。
 */
export function alarmLaneSegments(interval: AlarmInterval, grid: AlarmLaneGrid): AlarmLaneSegment[] {
  const { bucketCount } = grid
  if (bucketCount <= 0) return []
  const rangeStart = parseApiUtcInstantMs(grid.firstBucketStartUtc)
  const rangeEnd = parseApiUtcInstantMs(grid.toUtc)
  const bucketMs = grid.bucketSeconds * 1000
  const last = bucketCount - 1
  const clamp = (i: number) => Math.min(last, Math.max(0, i))
  const indexOf = (t: number) => clamp(Math.floor((t - rangeStart) / bucketMs))
  // 終わりの時刻はそのバケットに含まない（ちょうど境目で終わった区間を 1 本分長く描かない）
  const endIndexOf = (t: number) => clamp(Math.ceil((t - rangeStart) / bucketMs) - 1)
  const out: AlarmLaneSegment[] = []
  for (const span of spansOf(interval, rangeEnd)) {
    if (span.to < span.from || span.to < rangeStart || span.from >= rangeEnd) continue
    const clippedStart = span.from < rangeStart
    const clippedEnd = span.continues || span.to > rangeEnd
    let start = clippedStart ? 0 : indexOf(span.from)
    const end = span.to >= rangeEnd ? last : Math.max(start, endIndexOf(span.to))
    const prev = out[out.length - 1]
    // 塗りと斜線が同じバケットにかかるときは、そのバケットを塗りの側に残す
    if (prev && start <= prev.end) start = prev.end + 1
    if (start > end) {
      if (prev && clippedEnd) prev.clippedEnd = true
      continue
    }
    out.push({ start, end, kind: span.kind, clippedStart: clippedStart && !prev, clippedEnd })
  }
  return out
}
