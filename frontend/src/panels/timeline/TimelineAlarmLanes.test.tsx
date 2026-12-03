import { fireEvent, render, screen, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { AlarmInterval } from '../../api/schemas/alarmHistory'
import type { TimelineOverviewBucket } from '../../api/schemas'
import { ALARM_LANE_LIMIT, TimelineAlarmLanes } from './TimelineAlarmLanes'

// 01:00〜02:00 を 10 分ごとの 6 本で表示する
const buckets: TimelineOverviewBucket[] = Array.from({ length: 6 }, (_, i) => ({
  bucket_start_utc: `2026-01-01T01:${String(i * 10).padStart(2, '0')}:00Z`,
  event_total: 0, event_notable: 0, alert: 0, metric_breach: 0, log_error: 0,
}))

const interval = (id: string, overrides: Partial<AlarmInterval> = {}): AlarmInterval => ({
  id, vcenter_id: 'vc', vcenter_name: 'vc A', alarm_key: `k-${id}`, alarm_name: `Alarm ${id}`, alarm_moid: `alarm-${id}`,
  entity_name: 'esx-01', entity_moid: 'host-1', entity_type: 'HostSystem',
  triggered_at: '2026-01-01T01:12:00Z', last_triggered_at: '2026-01-01T01:12:00Z',
  first_seen_at: '2026-01-01T01:12:30Z', last_seen_at: '2026-01-01T01:31:00Z',
  ended_at: '2026-01-01T01:32:00Z', end_reason: 'cleared', gap_count: 0,
  max_severity: 'red', last_severity: 'red', acknowledged: false, state: 'cleared',
  ...overrides,
})

const renderLanes = (props: Partial<Parameters<typeof TimelineAlarmLanes>[0]> = {}) =>
  render(
    <TimelineAlarmLanes
      intervals={[interval('a')]}
      totalCount={1}
      buckets={buckets}
      bucketSeconds={600}
      toUtc="2026-01-01T02:00:00Z"
      timeZone="UTC"
      onShowAll={vi.fn()}
      {...props}
    />,
  )

it('places each segment on the buckets it covers', () => {
  renderLanes()
  const segment = screen.getByRole('button', { name: /Alarm a（esx-01）/ })
  // 01:12〜01:32 は 2〜4 本目（添字 1〜3）
  expect(segment.style.left).toBe(`${(1 / 6) * 100}%`)
  expect(segment.style.width).toBe('50%')
})

it('shows the severity change, hatches the unknown end, and marks intervals before the range', () => {
  renderLanes({
    intervals: [
      interval('a', { max_severity: 'red', last_severity: 'yellow' }),
      interval('b', { state: 'open_unknown', ended_at: null, end_reason: null, triggered_at: '2025-12-31T23:00:00Z', last_seen_at: '2026-01-01T01:15:00Z' }),
    ],
    totalCount: 2,
  })
  expect(screen.getByRole('button', { name: /Alarm a（esx-01）、重大（最後は警告）/ })).toBeInTheDocument()
  const confirmed = screen.getByRole('button', { name: /Alarm b.*状態不明（最終確認 .*）、表示の期間より前から/ })
  expect(confirmed).toHaveClass('timeline-alarm-lane__segment--clipped-start')
  expect(confirmed).not.toHaveClass('timeline-alarm-lane__segment--uncertain')
  const hatch = screen.getByRole('button', { name: /Alarm b.*斜線は終わりが分からない間/ })
  expect(hatch).toHaveClass('timeline-alarm-lane__segment--uncertain', 'timeline-alarm-lane__segment--clipped-end')
})

it(`shows at most ${ALARM_LANE_LIMIT} lanes and counts the rest from the totals`, () => {
  const onShowAll = vi.fn()
  const many = Array.from({ length: 8 }, (_, i) => interval(String(i)))
  renderLanes({ intervals: many, totalCount: 20, onShowAll })
  const region = within(screen.getByRole('region', { name: 'アラームが発生していた期間' }))
  expect(region.getByText('斜線は終わりが分からない間')).toBeVisible()
  expect(region.getByText(/^アラームが発生していた期間/)).toBeVisible()
  expect(region.getAllByRole('listitem')).toHaveLength(ALARM_LANE_LIMIT)
  fireEvent.click(region.getByRole('button', { name: 'ほか 14 件（選択期間のアラームの表で見る）' }))
  expect(onShowAll).toHaveBeenCalledTimes(1)
})

it('adds the notes and hides itself when nothing falls in the range', () => {
  const { rerender } = renderLanes({ notes: ['アラームは対象では絞っていません（vCenter と moid の指定が必要です）。'] })
  expect(screen.getByText('アラームは対象では絞っていません（vCenter と moid の指定が必要です）。')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /ほか/ })).not.toBeInTheDocument()
  rerender(
    <TimelineAlarmLanes
      intervals={[interval('old', { triggered_at: '2025-12-31T20:00:00Z', last_seen_at: '2025-12-31T21:00:00Z', ended_at: '2025-12-31T21:01:00Z' })]}
      totalCount={1}
      buckets={buckets}
      bucketSeconds={600}
      toUtc="2026-01-01T02:00:00Z"
      timeZone="UTC"
      onShowAll={vi.fn()}
    />,
  )
  expect(screen.queryByRole('region', { name: 'アラームが発生していた期間' })).not.toBeInTheDocument()
})

it('shows the description below the lanes for keyboard and touch users', () => {
  renderLanes()
  const segment = screen.getByRole('button', { name: /Alarm a（esx-01）/ })
  fireEvent.focus(segment)
  expect(screen.getByText(/^Alarm a（esx-01）、重大、発生/, { selector: '.timeline-alarm-lanes__detail' })).toBeInTheDocument()
  fireEvent.blur(segment)
  expect(document.querySelector('.timeline-alarm-lanes__detail')).toHaveTextContent('')
})

it('does not count intervals outside the range as the rest', () => {
  const outside = interval('old', { triggered_at: '2025-12-31T20:00:00Z', last_seen_at: '2025-12-31T21:00:00Z', ended_at: '2025-12-31T21:01:00Z' })
  renderLanes({ intervals: [interval('a'), outside], totalCount: 2 })
  expect(screen.queryByRole('button', { name: /ほか/ })).not.toBeInTheDocument()
})

it('describes a late-found clearance as a window, like the table', () => {
  renderLanes({ intervals: [interval('a', { last_seen_at: '2026-01-01T01:15:00Z', ended_at: '2026-01-01T01:45:00Z' })] })
  expect(screen.getAllByRole('button', { name: /Alarm a（esx-01）.*1:15:00 AM 〜 .*1:45:00 AM の間に解消/ })).toHaveLength(2)
  expect(screen.queryByRole('button', { name: /、解消 / })).not.toBeInTheDocument()
})
