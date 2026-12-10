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

// 前回（2026-03-01）と同じ年を「今」にする（年を付けない形を既定で確かめる）
const NOW = Date.parse('2026-12-01T00:00:00Z')
const short = (iso: string) => historyShortTime(iso, TZ, NOW)
const text = (h: TimelineDetectionHistory | null | undefined, opts: { group?: boolean; saved?: boolean } = {}) =>
  detectionHistoryLine(h, { timeZone: TZ, now: NOW, ...opts })?.text ?? null

describe('detectionHistoryLine', () => {
  it('日付と時刻の書式は、記録の始まりが年月日だけ、前回が月日と時刻', () => {
    expect(historyDate(SINCE, TZ)).toMatch(/2026/)
    expect(historyDate(SINCE, TZ)).not.toMatch(/:/)
    expect(short(LAST)).toMatch(/14:20/)
    expect(short(LAST)).not.toMatch(/2026/)
  })

  it('前回は、今年でないときだけ年を付ける', () => {
    expect(historyShortTime(LAST, TZ, Date.parse('2027-01-02T00:00:00Z'))).toMatch(/2026/)
    expect(text(history(), {})).not.toMatch(/前回 [^）]*2026/)
    expect(detectionHistoryLine(history(), { timeZone: TZ, now: Date.parse('2027-01-02T00:00:00Z') })!.text)
      .toMatch(/前回 [^）]*2026/)
  })

  it('2 回以上は「約 N 回」、前回は月日と時刻にし、日時の全体は詳しい文に置く', () => {
    const line = detectionHistoryLine(history(), { timeZone: TZ, now: NOW })!
    expect(line.text).toBe(`過去の検知: ${since} 以降に約 12 回（前回 ${short(LAST)}）`)
    expect(line.detail).toBe(
      `記録の始まり ${full(SINCE)}。前回 ${full(LAST)} ～ ${full('2026-03-01T14:30:00Z')}。`,
    )
  })

  it('1 回は「1 回（目安）」と書く（「約 1 回」にしない）', () => {
    expect(text(history({ count: 1 }))).toBe(`過去の検知: ${since} 以降に 1 回（目安。前回 ${short(LAST)}）`)
    expect(text(history({ count: 1, last_first_utc: null }))).toBe(`過去の検知: ${since} 以降に 1 回（目安）`)
    expect(text(history({ last_first_utc: null }))).toBe(`過去の検知: ${since} 以降に約 12 回`)
  })

  it('記録している 0 回だけを「初めて」と書き、記録の始まりの日付を必ず添える', () => {
    const line = detectionHistoryLine(history({ count: 0, last_first_utc: null, last_last_utc: null }), { timeZone: TZ })!
    expect(line.text).toBe(`過去の検知: 記録の始まり（${since}）以降の記録では初めて`)
    expect(line.detail).toBe(`記録の始まり ${full(SINCE)}。`)
  })

  it('まとまりは「まとまりとして」と書き、ホストの回数と読み違えない', () => {
    // まとまりの行は幅が狭いので前回を出さない（前回の日時は詳しい文にある）
    expect(text(history(), { group: true })).toBe(`過去の検知: まとまりとして ${since} 以降に約 12 回`)
    expect(text(history({ count: 1 }), { group: true })).toBe(`過去の検知: まとまりとして ${since} 以降に 1 回（目安）`)
    expect(detectionHistoryLine(history(), { timeZone: TZ, group: true })!.detail).toMatch(/前回/)
    expect(text(history({ count: 0 }), { group: true }))
      .toBe(`過去の検知: まとまりとしては、${since} 以降の記録で初めて`)
  })

  it.each([
    ['disabled', '回数は不明（記録を止めている）'],
    ['no_cursor', '回数は不明（記録がまだ無い）'],
    ['stale', '回数は不明（記録ジョブが動いていない）'],
    ['before_recorded_since', `回数は不明（記録は ${since} から）`],
    [null, '回数は不明（記録していない）'],
    ['later', '回数は不明（記録していない）'],
  ])('記録していない（%s）ときは理由を書き、「初めて」とも「0 回」とも書かない', (reason, expected) => {
    const found = text(history({ status: 'not_recorded', reason, count: null }))
    expect(found).toBe(`過去の検知: ${expected}`)
    expect(found).not.toMatch(/初めて|0 回/)
    const group = text(history({ status: 'not_recorded', reason, count: null }), { group: true })
    expect(group).toBe(`過去の検知: まとまりの${expected}`)
    expect(group).not.toMatch(/初めて|0 回/)
  })

  it('記録の始まりが無いときの「前に始まった」は日付を書かない', () => {
    expect(text(history({ status: 'not_recorded', reason: 'before_recorded_since', count: null, recorded_since: null })))
      .toBe('過去の検知: 回数は不明（記録の始まりより前）')
  })

  it('知らない状態や、回数の無い recorded は「初めて」にしない', () => {
    expect(text(history({ status: 'later', count: 0 }))).toBe('過去の検知: 回数は不明（記録していない）')
    expect(text(history({ count: null }))).toBe('過去の検知: 回数は不明（記録していない）')
  })

  it('保存した結果では、頭に保存した時点の値だと添え、行末のかっこと重ねない', () => {
    expect(text(history(), { saved: true })).toBe(`過去の検知（保存した時点）: ${since} 以降に約 12 回（前回 ${short(LAST)}）`)
    expect(text(history(), { saved: true })).not.toMatch(/）（/)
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
