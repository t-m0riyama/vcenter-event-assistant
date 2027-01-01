import { describe, expect, it } from 'vitest'

import { metricName } from '../../metrics/metricLabels'
import { parseTimelineHash } from '../../routing/timelineHash'
import {
  findSymptom, SYMPTOMS, symptomMetricLinks, symptomTargetKind, symptomTimelineHash, symptomView, type SymptomTargetKind,
} from './symptoms'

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
      'vm-slow': { targets: ['VirtualMachine', 'HostSystem'], range: '6h', sources: ['event', 'alert', 'metric'], tab: 'comparison' },
      'host-down': { targets: ['HostSystem'], range: '24h', sources: ['event', 'alert', 'metric', 'log'], tab: 'detection' },
      storage: { targets: ['Datastore', 'HostSystem'], range: '24h', sources: ['event', 'alert', 'metric', 'log'], tab: 'detection' },
      'task-failed': { targets: ['VirtualMachine', 'HostSystem'], range: '6h', sources: ['event', 'alert'], tab: 'detection' },
      network: { targets: ['HostSystem', 'VirtualMachine'], range: '24h', sources: ['event', 'alert', 'metric', 'log'], tab: 'detection' },
      unknown: { targets: [], range: '6h', sources: ['event', 'alert', 'metric', 'log'], tab: 'detection' },
    })
  })

  it('確かめるメトリクスは、日本語の名前があるキー（metricLabels）だけを使い、選んだ対象の種類で出し分ける', () => {
    const kinds: SymptomTargetKind[] = [null, 'VirtualMachine', 'HostSystem', 'Datastore']
    for (const symptom of SYMPTOMS) {
      for (const kind of kinds) {
        for (const key of symptomView(symptom, kind).metricKeys) expect(metricName(key)).toBeTruthy()
      }
    }
    const keys = (id: string, kind: SymptomTargetKind) => symptomView(findSymptom(id)!, kind).metricKeys
    expect(keys('vm-slow', 'VirtualMachine')).toEqual(['vm.cpu.ready_pct', 'vm.mem.balloon_bytes', 'vm.disk.latency_ms'])
    expect(keys('vm-slow', 'HostSystem')).toEqual(['host.cpu.usage_pct', 'host.mem.usage_pct', 'host.cpu.ready_pct'])
    expect(keys('vm-slow', null)).toEqual(['host.cpu.usage_pct', 'host.mem.usage_pct', 'host.cpu.ready_pct'])
    expect(keys('host-down', 'HostSystem')).toEqual(['host.cpu.usage_pct', 'host.mem.usage_pct'])
    expect(keys('storage', 'Datastore')).toEqual([
      'datastore.space.used_pct', 'datastore.latency.read_ms', 'datastore.latency.write_ms', 'host.disk.max_latency_ms',
    ])
    expect(keys('storage', null)).toEqual(['datastore.space.used_pct', 'host.disk.max_latency_ms'])
    expect(keys('storage', 'HostSystem')).toEqual(['host.disk.max_latency_ms', 'datastore.space.used_pct'])
    expect(keys('task-failed', 'VirtualMachine')).toEqual([])
    expect(keys('network', null)).toEqual(['host.net.errors_rx_total', 'host.net.errors_tx_total', 'host.net.dropped_rx_total', 'host.net.dropped_tx_total'])
    expect(keys('unknown', null)).toEqual([])
  })

  it('見るところは、選んだ対象の種類で出し分け、対象が無いときは対象で絞ったときだけの区画を指さない', () => {
    const labels = (id: string, kind: SymptomTargetKind) => symptomView(findSymptom(id)!, kind).checks.map((c) => c.label)
    // VM が遅い: VM では VM の指標とホストで絞る案内、ホストでは負荷の高い VM の区画
    expect(labels('vm-slow', 'VirtualMachine')).toEqual([
      '自動で見つけた手掛かりの「初出と平常比較」', '出来事の一覧のメトリクスの超過',
      '負荷の高い VM の区画は、VM が載っているホストで絞ると出ます',
    ])
    expect(labels('vm-slow', 'HostSystem')).toEqual([
      '自動で見つけた手掛かりの「初出と平常比較」', '負荷の高い VM（このホストの上位の VM）', '出来事の一覧のメトリクスの超過',
    ])
    expect(labels('host-down', 'HostSystem')).toEqual([
      '自動で見つけた手掛かりの「検知と変更」の障害パターン（切断の繰り返し・HA・NIC のリンク）',
      '今起きていること（現在のアラーム）', '絞った対象の影響範囲',
    ])
    for (const symptom of SYMPTOMS) {
      const none = symptomView(symptom, null).checks
      expect(none.length).toBeGreaterThan(0)
      for (const check of none) {
        expect(check.label).not.toMatch(/絞った対象|このホスト/)
        expect(['impact', 'top-vms', 'config-diff']).not.toContain(check.place)
      }
    }
  })

  it('種類の合わない対象では、対象を選ばないときの見るところを出し、合わないことを返す', () => {
    const view = symptomView(findSymptom('vm-slow')!, 'Datastore')
    expect(view.mismatch).toBe(true)
    expect(view.checks).toEqual(symptomView(findSymptom('vm-slow')!, null).checks)
    expect(symptomView(findSymptom('vm-slow')!, 'HostSystem').mismatch).toBe(false)
    expect(symptomView(findSymptom('unknown')!, 'HostSystem').mismatch).toBe(true)
  })

  it('対象の種類は moid の形で決め、名前だけの対象や知らない形は null', () => {
    expect(symptomTargetKind('vm-42')).toBe('VirtualMachine')
    expect(symptomTargetKind('host-7')).toBe('HostSystem')
    expect(symptomTargetKind('datastore-3')).toBe('Datastore')
    expect(symptomTargetKind('domain-c8')).toBeNull()
    expect(symptomTargetKind(null)).toBeNull()
  })

  it('対応手順は、組み込みの障害パターンに同梱した手順だけを指す', () => {
    for (const symptom of SYMPTOMS) {
      for (const id of symptom.procedurePatternIds) expect(BUILTIN_PATTERN_IDS).toContain(id)
    }
    expect(Object.fromEntries(SYMPTOMS.map((s) => [s.id, s.procedurePatternIds]))).toEqual({
      'vm-slow': [],
      'host-down': ['host-conn-flapping', 'host-reconnect-failed', 'ha-failover', 'nic-link-flapping'],
      storage: ['apd-timeout', 'apd-repeated', 'pdl'],
      'task-failed': ['vmotion-failures'],
      network: ['nic-link-flapping'],
      unknown: [],
    })
  })

  it('原因を断定する語を使わない', () => {
    for (const symptom of SYMPTOMS) {
      const checks = [null, ...symptom.targetTypes].flatMap((kind) => symptomView(symptom, kind as SymptomTargetKind).checks.map((c) => c.label))
      for (const text of [symptom.label, symptom.hint, ...checks]) {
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
  const keysOf = (id: string, kind: SymptomTargetKind) => symptomView(findSymptom(id)!, kind).metricKeys

  it('対象の種類と指標の種類が合うときだけ、対象で絞る', () => {
    const links = symptomMetricLinks(keysOf('network', 'HostSystem'), { ...period, vcenterId: VC, entityMoid: 'host-7', entityName: 'esx01' })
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
    const vm = symptomMetricLinks(keysOf('network', 'VirtualMachine'), { ...period, vcenterId: VC, entityMoid: 'vm-42', entityName: 'db-01' })
    expect(vm.every(({ narrowed, focus }) => !narrowed && focus.entityMoid === undefined && focus.vcenterId === VC)).toBe(true)
    const ds = symptomMetricLinks(keysOf('storage', 'Datastore'), { ...period, vcenterId: VC, entityMoid: 'datastore-3', entityName: 'ds01' })
    expect(ds.map(({ key, narrowed }) => [key, narrowed])).toEqual([
      ['datastore.space.used_pct', false],
      ['datastore.latency.read_ms', false],
      ['datastore.latency.write_ms', false],
      ['host.disk.max_latency_ms', false],
    ])
    expect(ds.every(({ focus }) => focus.entityMoid === undefined)).toBe(true)
    const none = symptomMetricLinks(keysOf('host-down', null), { ...period, vcenterId: null, entityMoid: null, entityName: null })
    expect(none.map(({ narrowed, focus }) => [narrowed, focus.vcenterId, focus.entityMoid])).toEqual([
      [false, null, undefined], [false, null, undefined],
    ])
  })

  it('vCenter が「すべて」なら、moid があっても対象で絞らない（moid は vCenter の中でだけ一意）', () => {
    const links = symptomMetricLinks(keysOf('host-down', 'HostSystem'), { ...period, vcenterId: null, entityMoid: 'host-7', entityName: 'esx01' })
    expect(links.every(({ narrowed }) => !narrowed)).toBe(true)
  })

  it('メトリクスの無い症状は空', () => {
    expect(symptomMetricLinks(keysOf('unknown', null), { ...period, vcenterId: VC, entityMoid: null, entityName: null })).toEqual([])
  })
})
