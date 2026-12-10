import { describe, expect, it } from 'vitest'

import { buildEventListSearchParams } from './buildEventListQuery'

const emptyFilters = {
  minScore: '',
  filterEventType: '',
  filterSeverity: '',
  filterMessage: '',
  filterComment: '',
  filterEntity: '',
} as const

describe('buildEventListSearchParams', () => {
  it('sets limit and offset', () => {
    const q = buildEventListSearchParams({
      limit: 50,
      offset: 100,
      filters: emptyFilters,
      range: {},
    })
    expect(q.get('limit')).toBe('50')
    expect(q.get('offset')).toBe('100')
  })

  it('adds optional filters when non-empty', () => {
    const q = buildEventListSearchParams({
      limit: 20,
      offset: 0,
      filters: {
        minScore: '40',
        filterEventType: 'Vm',
        filterSeverity: 'warn',
        filterMessage: 'fail',
        filterComment: 'note',
        filterEntity: ' esx01 ',
      },
      range: {},
    })
    expect(q.get('entity_contains')).toBe('esx01')
    expect(q.get('min_score')).toBe('40')
    expect(q.get('event_type_contains')).toBe('Vm')
    expect(q.get('severity_contains')).toBe('warn')
    expect(q.get('message_contains')).toBe('fail')
    expect(q.get('comment_contains')).toBe('note')
  })

  it('trims text filters', () => {
    const q = buildEventListSearchParams({
      limit: 200,
      offset: 0,
      filters: {
        ...emptyFilters,
        filterEventType: '  x  ',
      },
      range: {},
    })
    expect(q.get('event_type_contains')).toBe('x')
  })

  it.each([
    ['警告', 'warning'], [' エラー ', 'error'], ['情報', 'info'], ['クリティカル', 'critical'], ['warn', 'warn'], ['警', '警'],
  ])('重大度の語 %j は API の値 %s に直して渡す（Issue #550）', (input, value) => {
    const q = buildEventListSearchParams({
      limit: 50,
      offset: 0,
      filters: { ...emptyFilters, filterSeverity: input },
      range: {},
    })
    expect(q.get('severity_contains')).toBe(value)
  })

  it('omits empty trimmed filters', () => {
    const q = buildEventListSearchParams({
      limit: 200,
      offset: 0,
      filters: {
        ...emptyFilters,
        filterEventType: '   ',
        filterEntity: '   ',
      },
      range: {},
    })
    expect(q.has('event_type_contains')).toBe(false)
    expect(q.has('entity_contains')).toBe(false)
  })

  it('sends the target moid only with a vCenter (Issue #553)', () => {
    const args = { limit: 50, offset: 0, range: {} }
    const withVc = buildEventListSearchParams({ ...args, filters: { ...emptyFilters, vcenterId: 'vc-1', filterEntityMoid: ' host-10 ' } })
    expect(withVc.get('entity_moid')).toBe('host-10')
    const noVc = buildEventListSearchParams({ ...args, filters: { ...emptyFilters, filterEntityMoid: 'host-10' } })
    expect(noVc.has('entity_moid')).toBe(false)
  })

  it('adds from and to when provided', () => {
    const q = buildEventListSearchParams({
      limit: 200,
      offset: 400,
      filters: emptyFilters,
      range: {
        from: '2025-01-01T00:00:00.000Z',
        to: '2025-01-02T00:00:00.000Z',
      },
    })
    expect(q.get('from')).toBe('2025-01-01T00:00:00.000Z')
    expect(q.get('to')).toBe('2025-01-02T00:00:00.000Z')
  })
})
