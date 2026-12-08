import { describe, expect, it } from 'vitest'

import { summarizeEventTextFilters } from './eventFilterSummary'

const empty = { eventType: '', entity: '', severity: '', message: '', comment: '' }

describe('summarizeEventTextFilters', () => {
  it('条件が無ければ「条件なし」', () => {
    expect(summarizeEventTextFilters(empty)).toBe('条件なし')
    expect(summarizeEventTextFilters({ ...empty, entity: '   ' })).toBe('条件なし')
  })

  it('期間が入っていれば、閉じた欄でも分かるように先頭に出す（Issue #549）', () => {
    expect(summarizeEventTextFilters({ ...empty, rangeFrom: '2026-12-08T21:41', rangeTo: '2026-12-08T22:41' }))
      .toBe('期間「2026-12-08 21:41 ～ 2026-12-08 22:41」')
    expect(summarizeEventTextFilters({ ...empty, rangeFrom: '2026-12-08T21:41', rangeTo: '', eventType: 'Host' }))
      .toBe('期間「2026-12-08 21:41 ～ 指定なし」 · 種別「Host」')
    expect(summarizeEventTextFilters({ ...empty, rangeFrom: ' ', rangeTo: '' })).toBe('条件なし')
  })

  it('対象を種別の次に並べる（Issue #543）', () => {
    expect(summarizeEventTextFilters({ ...empty, eventType: 'Host', entity: ' esx01 ', comment: 'メモ' }))
      .toBe('種別「Host」 · 対象「esx01」 · コメント「メモ」')
  })
})
