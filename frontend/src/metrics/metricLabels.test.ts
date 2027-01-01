import { describe, expect, it } from 'vitest'

import { groupMetricKeys, metricName, metricOptionLabel } from './metricLabels'

/** バックエンドの組み込みのコレクタが保存する全キー（collectors/ と plugins/builtin.py）。 */
const COLLECTED_KEYS = [
  'datastore.latency.read_ms',
  'datastore.latency.write_ms',
  'datastore.space.used_bytes',
  'datastore.space.used_pct',
  'host.cpu.ready_pct',
  'host.cpu.usage_pct',
  'host.disk.max_latency_ms',
  'host.disk.read_kbps',
  'host.disk.usage_kbps',
  'host.disk.write_kbps',
  'host.mem.state',
  'host.mem.usage_pct',
  'host.net.bytes_rx_kbps',
  'host.net.bytes_tx_kbps',
  'host.net.dropped_rx_total',
  'host.net.dropped_tx_total',
  'host.net.errors_rx_total',
  'host.net.errors_tx_total',
  'host.net.usage_kbps',
  'vm.cpu.costop_pct',
  'vm.cpu.ready_pct',
  'vm.disk.latency_ms',
  'vm.mem.balloon_bytes',
  'vm.mem.swapped_bytes',
]

describe('metricOptionLabel', () => {
  it('日本語の名前と単位に内部の名前を併記する', () => {
    expect(metricOptionLabel('host.cpu.ready_pct')).toBe('CPU Ready（%）— host.cpu.ready_pct')
    expect(metricOptionLabel('vm.mem.balloon_bytes')).toBe('バルーン（バイト）— vm.mem.balloon_bytes')
  })

  it('収集している全キーに日本語の名前がある', () => {
    for (const key of COLLECTED_KEYS) {
      expect(metricName(key), key).toBeDefined()
      expect(metricOptionLabel(key)).toMatch(new RegExp(`^[^—]+（[^）]+）— ${key.replace(/\./g, '\\.')}$`))
    }
  })

  it('タイムラインの負荷の高い VM と同じ名前を返す', () => {
    expect(['host.cpu.usage_pct', 'host.mem.state', 'host.cpu.ready_pct', 'host.disk.max_latency_ms'].map(metricName))
      .toEqual(['CPU 使用率', 'メモリ状態', 'CPU Ready', 'ディスク遅延'])
    expect(['vm.cpu.ready_pct', 'vm.cpu.costop_pct', 'vm.mem.balloon_bytes', 'vm.mem.swapped_bytes', 'vm.disk.latency_ms'].map(metricName))
      .toEqual(['CPU Ready', 'Co-Stop', 'バルーン', 'スワップ', 'ディスク遅延'])
  })

  it('データストアの遅延は、ミリ秒の単位と読み書きの名前で出す（Issue #563）', () => {
    expect(metricOptionLabel('datastore.latency.read_ms')).toBe('読み取りの遅延（ms）— datastore.latency.read_ms')
    expect(metricOptionLabel('datastore.latency.write_ms')).toBe('書き込みの遅延（ms）— datastore.latency.write_ms')
  })

  it('対応のないキーは内部の名前のまま', () => {
    expect(metricName('plugin.foo.bar')).toBeUndefined()
    expect(metricOptionLabel('plugin.foo.bar')).toBe('plugin.foo.bar')
  })
})

describe('groupMetricKeys', () => {
  it('ホスト・VM・データストア・その他に分け、空の区切りは出さない', () => {
    const groups = groupMetricKeys(['datastore.space.used_bytes', 'host.cpu.usage_pct', 'vm.cpu.ready_pct', 'z.extra'])
    expect(groups).toEqual([
      { label: 'ホスト', keys: ['host.cpu.usage_pct'] },
      { label: 'VM', keys: ['vm.cpu.ready_pct'] },
      { label: 'データストア', keys: ['datastore.space.used_bytes'] },
      { label: 'その他', keys: ['z.extra'] },
    ])
    expect(groupMetricKeys(['host.cpu.usage_pct']).map((g) => g.label)).toEqual(['ホスト'])
  })

  it('収集している全キーはその他に入らず、どのキーも一度だけ出る', () => {
    const groups = groupMetricKeys(COLLECTED_KEYS)
    expect(groups.map((g) => g.label)).toEqual(['ホスト', 'VM', 'データストア'])
    expect(groups.flatMap((g) => g.keys).sort()).toEqual([...COLLECTED_KEYS].sort())
  })

  it('区切りの中は、受け取った順ではなく表の順に並べる', () => {
    const hostKeys = groupMetricKeys(COLLECTED_KEYS).find((g) => g.label === 'ホスト')?.keys
    expect(hostKeys?.slice(0, 5)).toEqual([
      'host.cpu.usage_pct', 'host.cpu.ready_pct', 'host.mem.usage_pct', 'host.mem.state', 'host.disk.max_latency_ms',
    ])
    expect(groupMetricKeys(['vm.disk.latency_ms', 'vm.cpu.ready_pct'])).toEqual([
      { label: 'VM', keys: ['vm.cpu.ready_pct', 'vm.disk.latency_ms'] },
    ])
  })

  it('データストアの区切りは、容量、遅延の順に並べる', () => {
    expect(groupMetricKeys(COLLECTED_KEYS).find((g) => g.label === 'データストア')?.keys).toEqual([
      'datastore.space.used_pct', 'datastore.space.used_bytes', 'datastore.latency.read_ms', 'datastore.latency.write_ms',
    ])
  })

  it('同じキーを重ねて受け取っても一度だけ出す', () => {
    expect(groupMetricKeys(['host.cpu.usage_pct', 'z.extra', 'host.cpu.usage_pct', 'z.extra'])).toEqual([
      { label: 'ホスト', keys: ['host.cpu.usage_pct'] },
      { label: 'その他', keys: ['z.extra'] },
    ])
  })

  it('対応のない host. のキーは接頭辞で振り分けずその他に入れる', () => {
    expect(groupMetricKeys(['host.plugin.custom'])).toEqual([{ label: 'その他', keys: ['host.plugin.custom'] }])
  })
})
