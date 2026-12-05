import { formatIsoInTimeZone, parseApiUtcInstantMs } from '../../datetime/formatIsoInTimeZone'
import { getWallClockInZone, utcIsoToZonedLocalDateTimeInput } from '../../datetime/zonedLocalDateTime'
import { TIMELINE_ROLLING_PRESETS, type TimelineRange } from '../../routing/timelineHash'
import { formatDurationMs, type ResolvedRange } from './timelineModel'

/** 期間の端点を「12/02 22:00 〜 06:00」の形にする（今年なら年を省き、同じ日と翌朝までは終わりの日付を省く）。 */
export function formatTimelineEndpoints({ from, to }: ResolvedRange, timeZone: string, nowMs: number): string {
  const fromLocal = utcIsoToZonedLocalDateTimeInput(from, timeZone)
  const toLocal = utcIsoToZonedLocalDateTimeInput(to, timeZone)
  return fromLocal && toLocal
    ? formatLocalEndpoints(fromLocal, toLocal, getWallClockInZone(nowMs, timeZone).year)
    : `${formatIsoInTimeZone(from, timeZone, { omitSeconds: true })} 〜 ${formatIsoInTimeZone(to, timeZone, { omitSeconds: true })}`
}

export function formatTimelineRangeLabel(
  range: TimelineRange,
  { from, to }: ResolvedRange,
  timeZone: string,
  nowMs: number,
): string {
  const endpoints = formatTimelineEndpoints({ from, to }, timeZone, nowMs)

  if (range.mode === 'rolling') {
    const preset = TIMELINE_ROLLING_PRESETS.find((p) => p.durationMs === range.durationMs)
    return `${preset?.label ?? `直近 ${formatDurationMs(range.durationMs)}`}: ${endpoints}`
  }
  const durationMs = parseApiUtcInstantMs(to) - parseApiUtcInstantMs(from)
  const hours = Math.floor(durationMs / 3_600_000)
  const minutes = Math.floor((durationMs % 3_600_000) / 60_000)
  const width = hours > 0
    ? `${hours}時間${minutes > 0 ? `${minutes}分` : ''}`
    : formatDurationMs(durationMs).replaceAll(' ', '')
  return `固定期間: ${endpoints}（${width}）`
}

function formatLocalEndpoints(from: string, to: string, currentYear: number): string {
  const [fromDate, fromTime] = from.split('T')
  const [toDate, toTime] = to.split('T')
  const fromYear = Number(fromDate.slice(0, 4))
  const toYear = Number(toDate.slice(0, 4))
  // 同じ年の翌日で終了時刻が開始時刻より早ければ、時刻だけで日またぎと読める。
  const overnight = fromYear === toYear && toTime < fromTime && Date.parse(toDate) - Date.parse(fromDate) === 86_400_000
  const dateStart = fromYear === currentYear && toYear === currentYear ? 5 : 0
  const start = `${fromDate.slice(dateStart).replaceAll('-', '/')} ${fromTime}`
  const end = fromDate === toDate || overnight ? toTime : `${toDate.slice(dateStart).replaceAll('-', '/')} ${toTime}`
  return `${start} 〜 ${end}`
}
