import { parseApiUtcInstantMs } from './formatIsoInTimeZone'

const pad = (value: number, width = 2) => String(value).padStart(width, '0')

function format(offsetMinutes: number, wall: Date): string {
  const sign = offsetMinutes < 0 ? '-' : '+'
  const abs = Math.abs(offsetMinutes)
  const date = `${pad(wall.getUTCFullYear(), 4)}/${pad(wall.getUTCMonth() + 1)}/${pad(wall.getUTCDate())}`
  const time = `${pad(wall.getUTCHours())}:${pad(wall.getUTCMinutes())}:${pad(wall.getUTCSeconds())}`
  return `${date} ${time} ${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`
}

/**
 * 報告書と同じ時刻の書き方（``YYYY/MM/DD HH:MM:SS +09:00``。サーバーの ``format_time``）。発火時の材料の区画は、
 * サーバーが書いた行とこの書き方の時刻を並べるので、区画の中の時刻をこれ 1 通りにそろえる。秒より細かい値は切り捨て、
 * 知らないタイムゾーンは UTC で書く。
 */
export function formatReportTime(isoString: string, timeZone: string): string {
  const ms = parseApiUtcInstantMs(isoString)
  if (Number.isNaN(ms)) return '—'
  const seconds = Math.floor(ms / 1000) * 1000
  try {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit',
    }).formatToParts(new Date(seconds))
    const part = (type: Intl.DateTimeFormatPartTypes) => Number(parts.find((p) => p.type === type)?.value)
    // 壁時計の時刻を UTC として数え、元の瞬間との差を UTC からのずれにする（24 時を返す環境では 0 時）
    const wall = Date.UTC(part('year'), part('month') - 1, part('day'), part('hour') % 24, part('minute'), part('second'))
    if (Number.isNaN(wall)) throw new Error('unreadable parts')
    return format(Math.round((wall - seconds) / 60000), new Date(wall))
  } catch {
    return format(0, new Date(seconds))
  }
}
