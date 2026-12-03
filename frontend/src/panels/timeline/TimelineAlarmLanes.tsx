import { useState } from 'react'
import { ALARM_NARROW_CLEAR_WINDOW_MS, type AlarmInterval } from '../../api/schemas/alarmHistory'
import type { TimelineOverviewBucket } from '../../api/schemas'
import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { alarmLaneSegments, type AlarmLaneSegment } from './alarmLanes'

/** 帯に並べるアラームの数の上限。残りは「ほか n 件」にまとめる。 */
export const ALARM_LANE_LIMIT = 6

const SEVERITY_LABEL = { red: '重大', yellow: '警告' } as const

type Props = {
  /** API の並び順（重いものが先、次に発生の新しい順）のアラーム区間。 */
  intervals: readonly AlarmInterval[]
  /** 選択期間のアラームの総数（重大と警告の件数の合計）。1 ページ目に収まらない分を数えるのに使う。 */
  totalCount: number
  buckets: readonly TimelineOverviewBucket[]
  bucketSeconds: number
  toUtc: string
  timeZone: string
  /** 帯の見出しに添える注記（対象名では絞っていない、現在の記録から取得、など）。 */
  notes?: readonly string[]
  /** 「ほか n 件」を押したとき。選択期間のアラームの表を開く。 */
  onShowAll: () => void
  onSelectAlarm?: (id: string) => void
}

function stateText(item: AlarmInterval, timeZone: string): string {
  const at = (iso: string) => formatIsoInTimeZone(iso, timeZone)
  switch (item.state) {
    case 'cleared': {
      if (!item.ended_at) return `解消 ${at(item.last_seen_at)}`
      // 表と同じく、最後の確認から解消が分かるまでの幅が広いときは、その間に解消したと書く
      const gap = parseApiUtcInstantMs(item.ended_at) - parseApiUtcInstantMs(item.last_seen_at)
      return gap > ALARM_NARROW_CLEAR_WINDOW_MS
        ? `${at(item.last_seen_at)} 〜 ${at(item.ended_at)} の間に解消`
        : `解消 ${at(item.ended_at)}`
    }
    case 'open':
      return '発生中'
    case 'open_unknown':
      return `状態不明（最終確認 ${at(item.last_seen_at)}）`
    case 'unknown':
      return item.ended_at
        ? `不明（${at(item.last_seen_at)} 〜 ${at(item.ended_at)} の間に終わった）`
        : `不明（最終確認 ${at(item.last_seen_at)}）`
  }
}

function describe(item: AlarmInterval, timeZone: string, segment: AlarmLaneSegment): string {
  const severity = item.last_severity === item.max_severity
    ? SEVERITY_LABEL[item.max_severity]
    : `${SEVERITY_LABEL[item.max_severity]}（最後は${SEVERITY_LABEL[item.last_severity]}）`
  const parts = [
    `${alarmTitle(item)}（${entityTitle(item)}）`,
    severity,
    `発生 ${formatIsoInTimeZone(item.triggered_at, timeZone)}`,
    stateText(item, timeZone),
  ]
  if (segment.kind === 'uncertain') parts.push('斜線は終わりが分からない間')
  if (segment.clippedStart) parts.push('表示の期間より前から')
  if (segment.clippedEnd && item.state !== 'open' && item.state !== 'open_unknown') parts.push('表示の期間より後まで')
  return parts.join('、')
}

const alarmTitle = (item: AlarmInterval) => item.alarm_name || item.alarm_moid
const entityTitle = (item: AlarmInterval) => item.entity_name || item.entity_moid

/**
 * 件数の推移グラフの下に、アラーム 1 件を 1 行にした横棒を並べる。位置はグラフの描画域に合わせる
 * （左右の余白は、呼び出し元が CSS 変数 `--timeline-plot-left`・`--timeline-plot-right` で渡す）。
 */
export function TimelineAlarmLanes({ intervals, totalCount, buckets, bucketSeconds, toUtc, timeZone, notes = [], onShowAll, onSelectAlarm }: Props) {
  // 触れた・フォーカスした・押した区間の説明。title はキーボードやタッチでは見られないので、帯の下に出す
  const [detail, setDetail] = useState<string | null>(null)
  if (buckets.length === 0 || intervals.length === 0) return null
  const grid = { firstBucketStartUtc: buckets[0].bucket_start_utc, bucketSeconds, bucketCount: buckets.length, toUtc }
  const lanes = intervals
    .map((item) => ({ item, segments: alarmLaneSegments(item, grid) }))
    .filter((lane) => lane.segments.length > 0)
  if (lanes.length === 0) return null
  const shown = lanes.slice(0, ALARM_LANE_LIMIT)
  // 1 ページ目のうち、表示の期間にかからずに落とした区間は「ほか」に数えない
  const dropped = intervals.length - lanes.length
  const rest = Math.max(0, Math.max(totalCount, intervals.length) - dropped - shown.length)
  const pct = (n: number) => `${(n / buckets.length) * 100}%`
  return (
    <section className="timeline-alarm-lanes" aria-label="アラームが発生していた期間">
      <p className="timeline-alarm-lanes__label">
        アラームが発生していた期間{' '}
        <span className="timeline-alarm-lanes__note">斜線は終わりが分からない間</span>
        {notes.map((note) => (
          <span key={note} className="timeline-alarm-lanes__note">{note}</span>
        ))}
      </p>
      <ul className="timeline-alarm-lanes__list" onMouseLeave={() => setDetail(null)}>
        {shown.map(({ item, segments }) => {
          const title = `${alarmTitle(item)} — ${entityTitle(item)}`
          return (
            <li key={item.id} className="timeline-alarm-lane">
              <div className="timeline-alarm-lane__title" title={title}>{title}</div>
              <div className="timeline-alarm-lane__track">
                {segments.map((segment) => {
                  const description = describe(item, timeZone, segment)
                  const text = onSelectAlarm ? `${description}。押すと自動で見つけた手掛かりの対象にします` : description
                  const classes = [
                    'timeline-alarm-lane__segment',
                    `timeline-alarm-lane__segment--${item.max_severity}`,
                    segment.kind === 'uncertain' && 'timeline-alarm-lane__segment--uncertain',
                    segment.clippedStart && 'timeline-alarm-lane__segment--clipped-start',
                    segment.clippedEnd && 'timeline-alarm-lane__segment--clipped-end',
                  ].filter(Boolean).join(' ')
                  return (
                    <button
                      key={`${segment.kind}-${segment.start}`}
                      type="button"
                      className={classes}
                      aria-label={text}
                      title={text}
                      style={{ left: pct(segment.start), width: pct(segment.end - segment.start + 1) }}
                      onMouseEnter={() => setDetail(text)}
                      onFocus={() => setDetail(text)}
                      onBlur={() => setDetail(null)}
                      onClick={() => {
                        onSelectAlarm?.(item.id)
                        setDetail(text)
                      }}
                    />
                  )
                })}
              </div>
            </li>
          )
        })}
      </ul>
      <p className="timeline-alarm-lanes__detail" aria-live="polite">{detail ?? ''}</p>
      {rest > 0 && (
        <button type="button" className="btn btn--gray timeline-alarm-lanes__more" onClick={onShowAll}>
          ほか {rest} 件（選択期間のアラームの表で見る）
        </button>
      )}
    </section>
  )
}
