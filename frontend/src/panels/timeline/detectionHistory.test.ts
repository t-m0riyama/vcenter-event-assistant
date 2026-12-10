import { describe, expect, it } from 'vitest'

import type { TimelineDetectedPattern, TimelineDetectionHistory } from '../../api/schemas'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { detectionHistoryText, memberHistoryFinder } from './detectionHistory'

const TZ = 'UTC'
const SINCE = '2026-02-01T00:00:00Z'
const since = formatIsoInTimeZone(SINCE, TZ, { omitSeconds: true })

function history(overrides: Partial<TimelineDetectionHistory> = {}): TimelineDetectionHistory {
  return {
    status: 'recorded', reason: null, count: 2, last_first_utc: '2026-03-01T00:00:00Z',
    last_last_utc: '2026-03-01T00:10:00Z', recorded_since: SINCE, window_days: 90, ...overrides,
  }
}

describe('detectionHistoryText', () => {
  it('過去の回数と前回の時刻を、記録の始まりと一緒に出す', () => {
    const last = formatIsoInTimeZone('2026-03-01T00:00:00Z', TZ, { omitSeconds: true })
    expect(detectionHistoryText(history(), { timeZone: TZ })).toBe(
      `過去の検知: ${since} 以降に 2 回（前回 ${last}）`,
    )
  })

  it('記録している 0 回だけを「初めて」と書き、記録の始まりを必ず添える', () => {
    expect(detectionHistoryText(history({ count: 0, last_first_utc: null, last_last_utc: null }), { timeZone: TZ }))
      .toBe(`過去の検知: 記録の始まり（${since}）以降では初めて`)
  })

  it('まとまりは「まとまりとして」と書き、ホストの回数と読み違えない', () => {
    expect(detectionHistoryText(history({ count: 1 }), { timeZone: TZ, group: true })).toMatch(
      new RegExp(`^過去の検知: まとまりとして ${since} 以降に 1 回（前回 `),
    )
    expect(detectionHistoryText(history({ count: 0 }), { timeZone: TZ, group: true }))
      .toBe(`過去の検知: まとまりとしては、記録の始まり（${since}）以降では初めて`)
  })

  it.each([
    ['disabled', '検知の記録を止めているため、過去の回数は分かりません'],
    ['no_cursor', 'この vCenter の検知の記録がまだ無いため、過去の回数は分かりません'],
    ['stale', '検知の記録のジョブが動いていないため、過去の回数は分かりません'],
    ['before_recorded_since', `記録の始まり（${since}）より前に始まった検知のため、過去の回数は分かりません`],
    [null, '記録していないため、過去の回数は分かりません'],
    ['later', '記録していないため、過去の回数は分かりません'],
  ])('記録していない（%s）ときは理由を書き、「初めて」とも「0 回」とも書かない', (reason, text) => {
    const found = detectionHistoryText(history({ status: 'not_recorded', reason, count: null }), { timeZone: TZ })
    expect(found).toBe(`過去の検知: ${text}`)
    expect(found).not.toMatch(/初めて|0 回/)
  })

  it('記録の始まりが無いときの「前に始まった」は日時を書かない', () => {
    expect(detectionHistoryText(
      history({ status: 'not_recorded', reason: 'before_recorded_since', count: null, recorded_since: null }), { timeZone: TZ },
    )).toBe('過去の検知: 記録の始まりより前に始まった検知のため、過去の回数は分かりません')
  })

  it('知らない状態や、回数の無い recorded は「初めて」にしない', () => {
    expect(detectionHistoryText(history({ status: 'later', count: 0 }), { timeZone: TZ }))
      .toBe('過去の検知: 記録していないため、過去の回数は分かりません')
    expect(detectionHistoryText(history({ count: null }), { timeZone: TZ }))
      .toBe('過去の検知: 記録していないため、過去の回数は分かりません')
  })

  it('保存した結果では、保存した時点の値だと添える', () => {
    expect(detectionHistoryText(history(), { timeZone: TZ, saved: true })).toMatch(/（保存した時点の値）$/)
  })

  it('history が無い（保存済みの古い結果・メンバー）ときは何も出さない', () => {
    expect(detectionHistoryText(null, { timeZone: TZ })).toBeNull()
    expect(detectionHistoryText(undefined, { timeZone: TZ })).toBeNull()
  })
})

describe('memberHistoryFinder', () => {
  const base: TimelineDetectedPattern = {
    pattern_id: 'flap', title: 'F', description: '', level: 'warning', vcenter_id: 'vc-1', entity_moid: 'host-1',
    first_utc: '2026-03-22T00:00:00Z', last_utc: '2026-03-22T00:05:00Z', event_count: 3, event_ids: [1],
    subject: null, device_id: null,
  }

  it('メンバーと同じ検知を、上位の検知の一覧から引く（無ければ null）', () => {
    const found = history({ count: 4 })
    const find = memberHistoryFinder([
      { ...base, history: found },
      { ...base, entity_moid: 'host-2', history: history({ count: 9 }) },
      { ...base, entity_moid: 'host-3', device_id: 'naa.1', history: history({ count: 7 }) },
    ])
    expect(find({ ...base, history: null })).toBe(found)
    expect(find({ ...base, entity_moid: 'host-3', history: null })).toBeNull()
    expect(find({ ...base, first_utc: '2026-03-22T00:01:00Z', history: null })).toBeNull()
    expect(find({ ...base, entity_moid: 'host-9', history: null })).toBeNull()
  })
})
