import { describe, expect, it } from 'vitest'
import type { AlarmInterval } from '../../api/schemas/alarmHistory'
import { alarmLaneSegments, type AlarmLaneGrid } from './alarmLanes'

// 01:00〜02:00 を 10 分ごとの 6 本で表示する
const grid: AlarmLaneGrid = {
  firstBucketStartUtc: '2026-01-01T01:00:00Z',
  bucketSeconds: 600,
  bucketCount: 6,
  toUtc: '2026-01-01T02:00:00Z',
}

const interval = (overrides: Partial<AlarmInterval> = {}): AlarmInterval => ({
  id: 'row-1', vcenter_id: 'vc', vcenter_name: 'vc A', alarm_key: 'k', alarm_name: 'Host CPU usage', alarm_moid: 'alarm-1',
  entity_name: 'esx-01', entity_moid: 'host-1', entity_type: 'HostSystem',
  triggered_at: '2026-01-01T01:12:00Z', last_triggered_at: '2026-01-01T01:12:00Z',
  first_seen_at: '2026-01-01T01:12:30Z', last_seen_at: '2026-01-01T01:31:00Z',
  ended_at: '2026-01-01T01:32:00Z', end_reason: 'cleared', gap_count: 0,
  max_severity: 'red', last_severity: 'red', acknowledged: false, state: 'cleared',
  ...overrides,
})

describe('alarmLaneSegments', () => {
  it('fills a cleared interval from the trigger to the end', () => {
    expect(alarmLaneSegments(interval(), grid)).toEqual([
      { start: 1, end: 3, kind: 'solid', clippedStart: false, clippedEnd: false },
    ])
  })

  it('keeps a short interval visible as one bucket', () => {
    const short = interval({ triggered_at: '2026-01-01T01:41:00Z', last_seen_at: '2026-01-01T01:42:00Z', ended_at: '2026-01-01T01:43:00Z' })
    expect(alarmLaneSegments(short, grid)).toEqual([
      { start: 4, end: 4, kind: 'solid', clippedStart: false, clippedEnd: false },
    ])
  })

  it('pins intervals that start before or end after the range to the edges', () => {
    const wide = interval({ triggered_at: '2025-12-31T23:00:00Z', last_seen_at: '2026-01-01T02:30:00Z', ended_at: '2026-01-01T02:31:00Z' })
    expect(alarmLaneSegments(wide, grid)).toEqual([
      { start: 0, end: 5, kind: 'solid', clippedStart: true, clippedEnd: true },
    ])
  })

  it('draws an open interval to the end of the range and marks it as continuing', () => {
    const open = interval({ state: 'open', ended_at: null, end_reason: null })
    expect(alarmLaneSegments(open, grid)).toEqual([
      { start: 1, end: 5, kind: 'solid', clippedStart: false, clippedEnd: true },
    ])
  })

  it('hatches an open_unknown interval after the last confirmation', () => {
    const lost = interval({ state: 'open_unknown', ended_at: null, end_reason: null, last_seen_at: '2026-01-01T01:25:00Z' })
    expect(alarmLaneSegments(lost, grid)).toEqual([
      { start: 1, end: 2, kind: 'solid', clippedStart: false, clippedEnd: false },
      { start: 3, end: 5, kind: 'uncertain', clippedStart: false, clippedEnd: true },
    ])
  })

  it('hatches an unknown interval between the last confirmation and the end', () => {
    const unknown = interval({ state: 'unknown', end_reason: 'unknown', last_seen_at: '2026-01-01T01:15:00Z', ended_at: '2026-01-01T01:45:00Z' })
    expect(alarmLaneSegments(unknown, grid)).toEqual([
      { start: 1, end: 1, kind: 'solid', clippedStart: false, clippedEnd: false },
      { start: 2, end: 4, kind: 'uncertain', clippedStart: false, clippedEnd: false },
    ])
  })

  it('keeps the shared bucket on the solid side and drops an empty hatch', () => {
    const unknown = interval({ state: 'unknown', end_reason: 'unknown', last_seen_at: '2026-01-01T01:15:00Z', ended_at: '2026-01-01T01:18:00Z' })
    expect(alarmLaneSegments(unknown, grid)).toEqual([
      { start: 1, end: 1, kind: 'solid', clippedStart: false, clippedEnd: false },
    ])
  })

  it('returns only the hatch when the confirmed part is before the range', () => {
    const lost = interval({
      state: 'open_unknown', ended_at: null, end_reason: null,
      triggered_at: '2025-12-31T22:00:00Z', last_seen_at: '2025-12-31T23:00:00Z',
    })
    expect(alarmLaneSegments(lost, grid)).toEqual([
      { start: 0, end: 5, kind: 'uncertain', clippedStart: true, clippedEnd: true },
    ])
  })

  it('returns nothing for an interval outside the range or an empty grid', () => {
    const before = interval({ triggered_at: '2025-12-31T22:00:00Z', last_seen_at: '2025-12-31T23:00:00Z', ended_at: '2025-12-31T23:01:00Z' })
    expect(alarmLaneSegments(before, grid)).toEqual([])
    expect(alarmLaneSegments(interval(), { ...grid, bucketCount: 0 })).toEqual([])
  })
  it('does not paint the bucket that starts exactly at the end time', () => {
    const exact = interval({ last_seen_at: '2026-01-01T01:29:00Z', ended_at: '2026-01-01T01:30:00Z' })
    expect(alarmLaneSegments(exact, grid)).toEqual([
      { start: 1, end: 2, kind: 'solid', clippedStart: false, clippedEnd: false },
    ])
  })

  it('hatches a cleared interval whose end was found long after the last confirmation, like the table', () => {
    const late = interval({ last_seen_at: '2026-01-01T01:15:00Z', ended_at: '2026-01-01T01:45:00Z' })
    expect(alarmLaneSegments(late, grid)).toEqual([
      { start: 1, end: 1, kind: 'solid', clippedStart: false, clippedEnd: false },
      { start: 2, end: 4, kind: 'uncertain', clippedStart: false, clippedEnd: false },
    ])
  })
})
