import { describe, expect, it } from 'vitest'

import { pickMetricKeyAfterFetch } from './fetchMetricKeys'

describe('pickMetricKeyAfterFetch', () => {
  it('keeps previous when present in list', () => {
    expect(
      pickMetricKeyAfterFetch('host.cpu.usage_pct', [
        'a',
        'host.cpu.usage_pct',
        'b',
      ]),
    ).toBe('host.cpu.usage_pct')
  })

  it('falls back to first key', () => {
    expect(pickMetricKeyAfterFetch('missing', ['a', 'b'])).toBe('a')
  })

  it('前回の選択が一覧に無ければ、先頭でなくても容量の使用量を選ぶ', () => {
    expect(pickMetricKeyAfterFetch('missing', [
      'datastore.latency.read_ms', 'datastore.space.used_bytes', 'host.cpu.usage_pct',
    ])).toBe('datastore.space.used_bytes')
  })

  it('returns empty when list is empty', () => {
    expect(pickMetricKeyAfterFetch('any', [])).toBe('')
  })
})
