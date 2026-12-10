import { describe, expect, it } from 'vitest'

import { metricName } from '../../metrics/metricLabels'
import { parseTimelineHash } from '../../routing/timelineHash'
import { findSymptom, SYMPTOMS, symptomMetricLinks, symptomTimelineHash } from './symptoms'

const VC = '11111111-1111-4111-8111-111111111111'

/** 組み込みの障害パターンの ID（`services/event_patterns/definitions.py` の BUILTIN_PATTERNS）。 */
const BUILTIN_PATTERN_IDS = [
  'host-conn-flapping', 'host-reconnect-failed', 'apd-timeout', 'apd-repeated',
  'nic-link-flapping', 'ha-failover', 'vmotion-failures', 'pdl',
]

describe('症状と条件の対応の表（Issue #554）', () => {
  it('症状は Issue の決定の 6 つで、この順に並ぶ', () => {
    expect(SYMPTOMS.map(({ id, label }) => [id, label])).toEqual([
      ['vm-slow', 'VM が遅い'],
      ['host-down', 'ホストが切断された、応答しない'],
      ['storage', 'データストアにアクセスできない、容量が足りない'],
      ['task-failed', 'vMotion や電源操作などのタスクが失敗する'],
      ['network', 'ネットワークがつながらない'],
      ['unknown', '何が起きたか分からない（アラートだけ受け取った）'],
    ])
  })

  it('症状ごとの対象の種類・期間・種別・最初に開く手掛かりのタブを固定する', () => {
    expect(Object.fromEntries(SYMPTOMS.map((s) => [s.id, {
      targets: s.targetTypes, range: s.rangeKey, sources: s.sources, tab: s.clueTab,
    }]))).toEqual({
      'vm-slow': { targets: ['VirtualMachine'], range: '6h', sources: ['event', 'alert', 'metric'], tab: 'comparison' },
      'host-down': { targets: ['HostSystem'], range: '24h', sources: ['event', 'alert', 'metric', 'log'], tab: 'detection' },
      storage: { targets: ['Datastore', 'HostSystem'], range: '24h', sources: ['event', 'alert', 'metric', 'log'], tab: 'detection' },
      'task-failed': { targets: ['VirtualMachine', 'HostSystem'], range: '6h', sources: ['event', 'alert'], tab: 'detection' },
      network: { targets: ['HostSystem', 'VirtualMachine'], range: '24h', sources: ['event', 'alert', 'metric', 'log'], tab: 'detection' },
      unknown: { targets: [], range: '6h', sources: ['event', 'alert', 'metric', 'log'], tab: 'detection' },
    })
  })

  it('確かめるメトリクスは、日本語の名前（metricLabels）があるキーだけを使う', () => {
    for (const symptom of SYMPTOMS) {
      for (const key of symptom.metricKeys) expect(metricName(key)).toBeTruthy()
    }
    expect(Object.fromEntries(SYMPTOMS.map((s) => [s.id, s.metricKeys]))).toEqual({
      // VM の対象で絞れるのは VM の指標（vm.）だけなので、VM が遅いでは VM の指標を使う
      'vm-slow': ['vm.cpu.ready_pct', 'vm.mem.balloon_bytes', 'vm.disk.latency_ms'],
      'host-down': ['host.cpu.usage_pct', 'host.mem.usage_pct'],
      storage: ['datastore.space.used_pct', 'host.disk.max_latency_ms'],
      'task-failed': [],
      network: ['host.net.errors_rx_total', 'host.net.errors_tx_total', 'host.net.dropped_rx_total', 'host.net.dropped_tx_total'],
      unknown: [],
    })
  })

  it('対応手順は、組み込みの障害パターンに同梱した手順だけを指す', () => {
    for (const symptom of SYMPTOMS) {
      for (const id of symptom.procedurePatternIds) expect(BUILTIN_PATTERN_IDS).toContain(id)
    }
    expect(Object.fromEntries(SYMPTOMS.map((s) => [s.id, s.procedurePatternIds]))).toEqual({
      'vm-slow': [],
      'host-down': ['host-conn-flapping', 'host-reconnect-failed', 'ha-failover'],
      storage: ['apd-timeout', 'apd-repeated', 'pdl'],
      'task-failed': ['vmotion-failures'],
      network: ['nic-link-flapping'],
      unknown: [],
    })
  })

  it('見るところを症状ごとに 1 つ以上持ち、原因を断定する語を使わない', () => {
    for (const symptom of SYMPTOMS) {
      expect(symptom.checks.length).toBeGreaterThan(0)
      for (const text of [symptom.label, symptom.hint, ...symptom.checks]) {
        expect(text).not.toMatch(/原因は|異常なし|問題ありません/)
      }
    }
  })

  it('id から症状を引く。知らない id は null', () => {
    expect(findSymptom('network')?.label).toBe('ネットワークがつながらない')
    expect(findSymptom('nope')).toBeNull()
    expect(findSymptom(null)).toBeNull()
  })
})

describe('症状を選んで開くタイムラインの URL', () => {
  it('対象を選ぶと、その vCenter・名前・moid と、症状の期間・種別・症状の id を持つ', () => {
    const hash = symptomTimelineHash(findSymptom('task-failed')!, { vcenterId: VC, moid: 'vm-42', name: 'db-01' })
    const parsed = parseTimelineHash(hash)!
    expect(parsed.issue).toBeNull()
    expect(parsed.symptom).toBe('task-failed')
    expect(parsed.conditions).toMatchObject({
      range: { mode: 'rolling', durationMs: 6 * 3_600_000 },
      anchor: null,
      vcenterId: VC,
      entity: 'db-01',
      entityMoid: 'vm-42',
      sources: ['event', 'alert'],
    })
  })

  it('対象を選ばないと、すべての vCenter・対象の指定なしで開く', () => {
    const parsed = parseTimelineHash(symptomTimelineHash(findSymptom('unknown')!, null))!
    expect(parsed.symptom).toBe('unknown')
    expect(parsed.conditions).toMatchObject({ vcenterId: '', entity: '', entityMoid: null })
    expect(parsed.conditions.sources).toEqual(['event', 'alert', 'metric', 'log'])
  })
})

describe('症状で確かめるメトリクスをグラフで開く条件（Issue #554 の PR2）', () => {
  const period = { from: '2026-03-22T00:00:00Z', to: '2026-03-22T06:00:00Z' }

  it('対象の種類と指標の種類が合うときだけ、対象で絞る', () => {
    const links = symptomMetricLinks(findSymptom('network')!, { ...period, vcenterId: VC, entityMoid: 'host-7', entityName: 'esx01' })
    expect(links.map(({ key, name, narrowed }) => [key, name, narrowed])).toEqual([
      ['host.net.errors_rx_total', '受信エラー', true],
      ['host.net.errors_tx_total', '送信エラー', true],
      ['host.net.dropped_rx_total', '受信ドロップ', true],
      ['host.net.dropped_tx_total', '送信ドロップ', true],
    ])
    expect(links[0].focus).toEqual({
      ...period, vcenterId: VC, markerUtc: null, metricKey: 'host.net.errors_rx_total', entityMoid: 'host-7', entityName: 'esx01',
    })
  })

  it('VM の対象にホストの指標を開くとき、データストアの指標のとき、対象が無いときは、対象を渡さない', () => {
    const vm = symptomMetricLinks(findSymptom('network')!, { ...period, vcenterId: VC, entityMoid: 'vm-42', entityName: 'db-01' })
    expect(vm.every(({ narrowed, focus }) => !narrowed && focus.entityMoid === undefined && focus.vcenterId === VC)).toBe(true)
    const ds = symptomMetricLinks(findSymptom('storage')!, { ...period, vcenterId: VC, entityMoid: 'datastore-3', entityName: 'ds01' })
    expect(ds.map(({ key, narrowed }) => [key, narrowed])).toEqual([
      ['datastore.space.used_pct', false],
      ['host.disk.max_latency_ms', false],
    ])
    expect(ds[0].focus.entityMoid).toBeUndefined()
    const none = symptomMetricLinks(findSymptom('host-down')!, { ...period, vcenterId: null, entityMoid: null, entityName: null })
    expect(none.map(({ narrowed, focus }) => [narrowed, focus.vcenterId, focus.entityMoid])).toEqual([
      [false, null, undefined], [false, null, undefined],
    ])
  })

  it('vCenter が「すべて」なら、moid があっても対象で絞らない（moid は vCenter の中でだけ一意）', () => {
    const links = symptomMetricLinks(findSymptom('host-down')!, { ...period, vcenterId: null, entityMoid: 'host-7', entityName: 'esx01' })
    expect(links.every(({ narrowed }) => !narrowed)).toBe(true)
  })

  it('メトリクスの無い症状は空', () => {
    expect(symptomMetricLinks(findSymptom('unknown')!, { ...period, vcenterId: VC, entityMoid: null, entityName: null })).toEqual([])
  })
})
