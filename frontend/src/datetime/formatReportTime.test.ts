import { describe, expect, it } from 'vitest'
import { formatReportTime } from './formatReportTime'

/** サーバーの報告書の時刻（``format_time``）と同じ文字列になること。期待値はサーバーが書く文字列。 */
describe('formatReportTime', () => {
  it.each([
    ['2026-12-01T03:01:05Z', 'Asia/Tokyo', '2026/12/01 12:01:05 +09:00'],
    ['2026-12-01T03:01:05Z', 'UTC', '2026/12/01 03:01:05 +00:00'],
    ['2026-12-01T03:01:05Z', 'Asia/Kolkata', '2026/12/01 08:31:05 +05:30'],
    ['2026-12-01T03:01:05Z', 'America/New_York', '2026/11/30 22:01:05 -05:00'],
    ['2026-07-01T03:01:05Z', 'America/New_York', '2026/06/30 23:01:05 -04:00'],
    // 秒より細かい値は切り捨てる（サーバーは timespec="seconds"）
    ['2026-12-01T03:01:05.999Z', 'UTC', '2026/12/01 03:01:05 +00:00'],
    // ずれの無い ISO は UTC として読む（API の時刻の読み方と同じ）
    ['2026-12-31T15:00:00', 'Asia/Tokyo', '2027/01/01 00:00:00 +09:00'],
  ])('%s を %s で %s と書く', (iso, zone, expected) => {
    expect(formatReportTime(iso, zone)).toBe(expected)
  })

  it('読めない時刻は — にし、知らないタイムゾーンは UTC で書く', () => {
    expect(formatReportTime('not-a-time', 'UTC')).toBe('—')
    expect(formatReportTime('2026-12-01T03:01:05Z', 'Nowhere/City')).toBe('2026/12/01 03:01:05 +00:00')
  })
})
