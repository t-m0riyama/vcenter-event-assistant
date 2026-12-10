import { describe, expect, it } from 'vitest'

import type { TimelineDetectedPattern, TimelineDetectionHistory } from '../../api/schemas'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { detectionHistoryLine, historyDate, historyShortTime, memberHistoryFinder } from './detectionHistory'

const TZ = 'UTC'
const SINCE = '2026-02-01T00:00:00Z'
const LAST = '2026-03-01T14:20:00Z'
const since = historyDate(SINCE, TZ)
const full = (iso: string) => formatIsoInTimeZone(iso, TZ, { omitSeconds: true })

function history(overrides: Partial<TimelineDetectionHistory> = {}): TimelineDetectionHistory {
  return {
    status: 'recorded', reason: null, count: 12, last_first_utc: LAST,
    last_last_utc: '2026-03-01T14:30:00Z', recorded_since: SINCE, window_days: 90, ...overrides,
  }
}

const text = (h: TimelineDetectionHistory | null | undefined, opts: { group?: boolean; saved?: boolean } = {}) =>
  detectionHistoryLine(h, { timeZone: TZ, ...opts })?.text ?? null

describe('detectionHistoryLine', () => {
  it('日付と時刻の書式は、記録の始まりが年月日だけ、前回が月日と時刻', () => {
    expect(historyDate(SINCE, TZ)).toMatch(/2026/)
    expect(historyDate(SINCE, TZ)).not.toMatch(/:/)
    expect(historyShortTime(LAST, TZ)).toMatch(/14:20/)
    expect(historyShortTime(LAST, TZ)).not.toMatch(/2026/)
  })

  it('2 回以上は「約 N 回」、前回は月日と時刻にし、日時の全体は詳しい文に置く', () => {
    const line = detectionHistoryLine(history(), { timeZone: TZ })!
    expect(line.text).toBe(`過去の検知: ${since} 以降に約 12 回（前回 ${historyShortTime(LAST, TZ)}）`)
    expect(line.detail).toBe(
      `記録の始まり ${full(SINCE)}。前回 ${full(LAST)} ～ ${full('2026-03-01T14:30:00Z')}。`,
    )
  })

  it('1 回は「1 回（目安）」と書く（「約 1 回」にしない）', () => {
    expect(text(history({ count: 1 }))).toBe(`過去の検知: ${since} 以降に 1 回（目安。前回 ${historyShortTime(LAST, TZ)}）`)
  })

  it('記録している 0 回だけを「初めて」と書き、記録の始まりの日付を必ず添える', () => {
    const line = detectionHistoryLine(history({ count: 0, last_first_utc: null, last_last_utc: null }), { timeZone: TZ })!
    expect(line.text).toBe(`過去の検知: 記録の始まり（${since}）以降の記録では初めて`)
    expect(line.detail).toBe(`記録の始まり ${full(SINCE)}。`)
  })

  it('まとまりは「まとまりとして」と書き、ホストの回数と読み違えない', () => {
    expect(text(history(), { group: true })).toMatch(new RegExp(`^過去の検知: まとまりとして ${since} 以降に約 12 回`))
    expect(text(history({ count: 0 }), { group: true }))
      .toBe(`過去の検知: まとまりとしては、記録の始まり（${since}）以降の記録では初めて`)
  })

  it.each([
    ['disabled', '検知の記録を止めているため、過去の回数は分かりません'],
    ['no_cursor', 'この vCenter の検知の記録がまだ無いため、過去の回数は分かりません'],
    ['stale', '検知の記録のジョブが動いていないため、過去の回数は分かりません'],
    ['before_recorded_since', `記録の始まり（${since}）より前に始まった検知のため、過去の回数は分かりません`],
    [null, '記録していないため、過去の回数は分かりません'],
    ['later', '記録していないため、過去の回数は分かりません'],
  ])('記録していない（%s）ときは理由を書き、「初めて」とも「0 回」とも書かない', (reason, expected) => {
    const found = text(history({ status: 'not_recorded', reason, count: null }))
    expect(found).toBe(`過去の検知: ${expected}`)
    expect(found).not.toMatch(/初めて|0 回/)
  })

  it('記録の始まりが無いときの「前に始まった」は日付を書かない', () => {
    expect(text(history({ status: 'not_recorded', reason: 'before_recorded_since', count: null, recorded_since: null })))
      .toBe('過去の検知: 記録の始まりより前に始まった検知のため、過去の回数は分かりません')
  })

  it('知らない状態や、回数の無い recorded は「初めて」にしない', () => {
    expect(text(history({ status: 'later', count: 0 }))).toBe('過去の検知: 記録していないため、過去の回数は分かりません')
    expect(text(history({ count: null }))).toBe('過去の検知: 記録していないため、過去の回数は分かりません')
  })

  it('保存した結果では、保存した時点の値だと添える', () => {
    expect(text(history(), { saved: true })).toMatch(/（保存した時点の値）$/)
  })

  it('history が無い（保存済みの古い結果・メンバー）ときは何も出さない', () => {
    expect(detectionHistoryLine(null, { timeZone: TZ })).toBeNull()
    expect(detectionHistoryLine(undefined, { timeZone: TZ })).toBeNull()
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
