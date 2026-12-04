import { describe, expect, it } from 'vitest'

import { formatTimelineRangeLabel } from './formatTimelineRangeLabel'

const NOW = Date.parse('2026-12-04T00:00:00Z')

describe('formatTimelineRangeLabel', () => {
  it('直近のプリセット名と解決した開始・終了を表示する', () => {
    expect(formatTimelineRangeLabel(
      { mode: 'rolling', durationMs: 6 * 3_600_000 },
      { from: '2026-12-03T00:00:00Z', to: '2026-12-03T06:00:00Z' },
      'UTC',
      NOW,
    )).toBe('直近 6 時間: 12/03 00:00 〜 06:00')
  })

  it.each([
    ['UTC', '固定期間: 12/02 22:00 〜 06:00（8時間）'],
    ['Asia/Tokyo', '固定期間: 12/03 07:00 〜 15:00（8時間）'],
    ['Asia/Kolkata', '固定期間: 12/03 03:30 〜 11:30（8時間）'],
  ])('日をまたぐ固定期間を %s の時刻で表示する', (timeZone, expected) => {
    const range = { from: '2026-12-02T22:00:00Z', to: '2026-12-03T06:00:00Z' }
    expect(formatTimelineRangeLabel({ mode: 'fixed', ...range }, range, timeZone, NOW)).toBe(expected)
  })

  it('夏時間で壁時計が飛んでも、幅は経過した時間で表示する', () => {
    const range = { from: '2026-03-08T06:00:00Z', to: '2026-03-08T07:30:00Z' }
    expect(formatTimelineRangeLabel({ mode: 'fixed', ...range }, range, 'America/New_York', NOW))
      .toBe('固定期間: 03/08 01:00 〜 03:30（1時間30分）')
  })

  it('時刻だけでは終了日を判断できないときは終了日も表示する', () => {
    const range = { from: '2026-12-02T22:00:00Z', to: '2026-12-04T06:00:00Z' }
    expect(formatTimelineRangeLabel({ mode: 'fixed', ...range }, range, 'UTC', NOW))
      .toBe('固定期間: 12/02 22:00 〜 12/04 06:00（32時間）')
  })

  it('開始と終了が同じ年でも今年と違えば年を表示する', () => {
    const range = { from: '2025-12-02T22:00:00Z', to: '2025-12-03T06:00:00Z' }
    expect(formatTimelineRangeLabel({ mode: 'fixed', ...range }, range, 'UTC', NOW))
      .toBe('固定期間: 2025/12/02 22:00 〜 06:00（8時間）')
  })

  it('年をまたぐ期間は両方の年を表示する', () => {
    const range = { from: '2026-12-31T22:00:00Z', to: '2027-01-01T06:00:00Z' }
    expect(formatTimelineRangeLabel({ mode: 'fixed', ...range }, range, 'UTC', NOW))
      .toBe('固定期間: 2026/12/31 22:00 〜 2027/01/01 06:00（8時間）')
  })

  it('年が変わる時期は表示タイムゾーンの暦年で判断する', () => {
    const now = Date.parse('2027-01-01T03:00:00Z')
    const range = { from: '2026-12-30T13:00:00Z', to: '2026-12-30T19:00:00Z' }
    const fixed = { mode: 'fixed', ...range } as const
    expect(formatTimelineRangeLabel(fixed, range, 'UTC', now))
      .toBe('固定期間: 2026/12/30 13:00 〜 19:00（6時間）')
    expect(formatTimelineRangeLabel(fixed, range, 'America/New_York', now))
      .toBe('固定期間: 12/30 08:00 〜 14:00（6時間）')
  })
})
