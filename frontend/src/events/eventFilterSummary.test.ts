import { describe, expect, it } from 'vitest'

import { summarizeEventTextFilters } from './eventFilterSummary'

const empty = { eventType: '', entity: '', severity: '', message: '', comment: '' }

describe('summarizeEventTextFilters', () => {
  it('条件が無ければ「条件なし」', () => {
    expect(summarizeEventTextFilters(empty)).toBe('条件なし')
    expect(summarizeEventTextFilters({ ...empty, entity: '   ' })).toBe('条件なし')
  })

  it('対象を種別の次に並べる（Issue #543）', () => {
    expect(summarizeEventTextFilters({ ...empty, eventType: 'Host', entity: ' esx01 ', comment: 'メモ' }))
      .toBe('種別「Host」 · 対象「esx01」 · コメント「メモ」')
  })
})
