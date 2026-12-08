import { describe, expect, it } from 'vitest'

import { incidentTimelineViewResponseSchema, type IncidentTimelineViewResponse } from '../../api/schemas'
import { VIEW_RESPONSE_EXAMPLE } from '../../test/timelineViewFixtures'
import { autoRefreshNoticeText, describeBackgroundUpdate } from './autoRefresh'

const base = incidentTimelineViewResponseSchema.parse(VIEW_RESPONSE_EXAMPLE)

function view(overrides: Partial<IncidentTimelineViewResponse> = {}): IncidentTimelineViewResponse {
  return { ...base, ...overrides }
}

const row = (id: string, timestamp: string, extra: Record<string, unknown> = {}) => ({
  ...base.items[1], id, timestamp_utc: timestamp, ...extra,
})

describe('describeBackgroundUpdate', () => {
  it('前の一覧に無く、前の期間の終わりより後に始まる行を数える', () => {
    const next = view({
      from_utc: '2026-03-22T00:05:00Z',
      to_utc: '2026-03-22T01:05:00Z',
      items: [...base.items, row('alert:9', '2026-03-22T01:02:00Z'), row('event:10', '2026-03-22T01:04:00')],
    })
    expect(describeBackgroundUpdate(base, next)).toEqual({ kind: 'count', count: 2 })
  })

  it('期間がずれて ID が替わっただけの行（前の期間の内側に始まる行）は数えない', () => {
    // まとめた行は先頭の出来事の ID を使うので、先頭が期間から外れると ID が替わる。
    const next = view({
      from_utc: '2026-03-22T00:11:00Z',
      to_utc: '2026-03-22T01:11:00Z',
      items: [{ ...base.items[0], id: 'event:13', timestamp_utc: '2026-03-22T00:11:00Z' }, base.items[1]],
    })
    expect(describeBackgroundUpdate(base, next)).toEqual({ kind: 'none' })
  })

  it('同じ一覧なら知らせない', () => {
    expect(describeBackgroundUpdate(base, view())).toEqual({ kind: 'none' })
  })

  it('どちらかの一覧が一部だけのとき（truncated・構成変更の上限）は、件数を数えずに変化だけを知らせる', () => {
    const added = [...base.items, row('alert:9', '2026-03-22T01:02:00Z')]
    expect(describeBackgroundUpdate(base, view({ truncated: true, items: added, total_items: 900 })))
      .toEqual({ kind: 'uncounted' })
    expect(describeBackgroundUpdate(view({ truncated: true }), view({ items: added })))
      .toEqual({ kind: 'uncounted' })
    expect(describeBackgroundUpdate(base, view({ config_change_items_truncated: true, items: added })))
      .toEqual({ kind: 'uncounted' })
    // 一部だけでも、何も変わっていなければ知らせない。
    expect(describeBackgroundUpdate(view({ truncated: true }), view({ truncated: true }))).toEqual({ kind: 'none' })
  })
})

describe('autoRefreshNoticeText', () => {
  it('件数があれば件数を、数えられないときは件数なしの文にする', () => {
    expect(autoRefreshNoticeText({ kind: 'count', count: 3 })).toBe('新しい出来事が 3 件あります')
    expect(autoRefreshNoticeText({ kind: 'uncounted' })).toBe('新しい出来事があります')
    expect(autoRefreshNoticeText({ kind: 'none' })).toBeNull()
  })
})
