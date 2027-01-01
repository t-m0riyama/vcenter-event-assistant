import { describe, expect, it } from 'vitest'

import { KNOWN_METRIC_KEYS, mergeMetricKeyOptions, metricSeriesMode, pickDefaultMetricKey } from './knownMetricKeys'

describe('mergeMetricKeyOptions', () => {
  it('merges API keys with catalog and sorts', () => {
    const out = mergeMetricKeyOptions(['host.mem.usage_pct', 'z.extra'])
    expect(out[0]).toBe('datastore.latency.read_ms')
    expect(out).toContain('z.extra')
    expect(out.length).toBe(KNOWN_METRIC_KEYS.length + 1)
  })

  it('カタログが読めなくてもデータストアの遅延を選べ、最初の指標は容量の使用量のまま', () => {
    const out = mergeMetricKeyOptions([])
    expect(out).toEqual(expect.arrayContaining(['datastore.latency.read_ms', 'datastore.latency.write_ms']))
    expect(pickDefaultMetricKey(out)).toBe('datastore.space.used_bytes')
  })

  it('dedupes', () => {
    const out = mergeMetricKeyOptions(['host.cpu.usage_pct'])
    expect(out.filter((k) => k === 'host.cpu.usage_pct').length).toBe(1)
  })
})

it('カタログが無くても VM のキーは対象別系列になり、固定の選択肢には入らない', () => {
  expect(metricSeriesMode('vm.cpu.ready_pct')).toBe('entity')
  expect(mergeMetricKeyOptions([])).not.toContain('vm.cpu.ready_pct')
})
