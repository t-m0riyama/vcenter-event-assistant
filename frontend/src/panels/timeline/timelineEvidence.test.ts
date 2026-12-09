import { describe, expect, it } from 'vitest'

import { timelineDetectedPatternGroupSchema, type TimelineDetectedPatternGroup } from '../../api/schemas'
import { timelineGroupLinkSource } from './timelineEvidence'

function member(moid: string, ids: number[], minute = 0) {
  const at = `2026-03-22T00:${String(minute).padStart(2, '0')}:00Z`
  return {
    pattern_id: 'pdl', title: 'PDL', description: '', level: 'critical', vcenter_id: 'vc', entity_moid: moid,
    first_utc: at, last_utc: at, event_count: Math.max(1, ids.length), event_ids: ids,
  }
}

function group(members: ReturnType<typeof member>[], hostCount: number): TimelineDetectedPatternGroup {
  return timelineDetectedPatternGroupSchema.parse({
    group_id: 'g', pattern_id: 'pdl', title: ' PDL ', description: '', level: 'critical', vcenter_id: 'vc',
    scope: { kind: 'device', device_id: 'naa.1' }, host_count: hostCount,
    first_utc: members[0].first_utc, last_utc: members[members.length - 1].last_utc,
    event_count: members.reduce((sum, m) => sum + m.event_count, 0), members, members_total: members.length,
  })
}

describe('timelineGroupLinkSource（Issue #573 の PR D）', () => {
  it('ホストごとに最初のメンバーの先頭のイベントを 1 件ずつ追加する。同じホストの 2 件目の検知は使わない', () => {
    const link = timelineGroupLinkSource(group([member('host-1', [11, 12], 1), member('host-2', [21], 2), member('host-1', [13], 3)], 2))
    expect(link?.source).toEqual({
      kind: 'events',
      label: 'PDL',
      items: [
        { id: 11, occurred_from: '2026-03-22T00:01:00Z', occurred_to: '2026-03-22T00:01:00Z' },
        { id: 21, occurred_from: '2026-03-22T00:02:00Z', occurred_to: '2026-03-22T00:02:00Z' },
      ],
    })
    expect(link?.notice).toBe('ホスト 2 台の、それぞれ最初のイベントを 1 件ずつ追加します')
  })

  it('ホストが 20 台を超えると、先頭の 20 台分を追加すると添える', () => {
    const members = Array.from({ length: 23 }, (_, i) => member(`host-${i}`, [i + 1], i))
    const link = timelineGroupLinkSource(group(members, 23))
    expect(link?.source.items.map(({ id }) => id)).toEqual(Array.from({ length: 20 }, (_, i) => i + 1))
    expect(link?.notice).toBe('ホスト 23 台のうち、先頭の 20 台分（それぞれ最初のイベント）を追加します')
  })

  it('応答のメンバーが上限で切れて台数に足りないときも、追加できた台数を添える', () => {
    const link = timelineGroupLinkSource(group([member('host-1', [1]), member('host-2', [2])], 60))
    expect(link?.notice).toBe('ホスト 60 台のうち、先頭の 2 台分（それぞれ最初のイベント）を追加します')
  })

  it('ホストの最初のメンバーに ID が無ければ、同じホストのあとのメンバーの ID を使う（Issue #573 の PR D のレビュー）', () => {
    const link = timelineGroupLinkSource(group([member('host-1', [], 1), member('host-2', [21], 2), member('host-1', [13], 3)], 2))
    expect(link?.source.items).toEqual([
      { id: 21, occurred_from: '2026-03-22T00:02:00Z', occurred_to: '2026-03-22T00:02:00Z' },
      { id: 13, occurred_from: '2026-03-22T00:03:00Z', occurred_to: '2026-03-22T00:03:00Z' },
    ])
    expect(link?.notice).toBe('ホスト 2 台の、それぞれ最初のイベントを 1 件ずつ追加します')
  })

  it('イベント ID の無いメンバーしかなければ追加の操作を出さない', () => {
    expect(timelineGroupLinkSource(group([member('host-1', []), member('host-2', [])], 2))).toBeNull()
  })
})
