import { describe, expect, it } from 'vitest'

import { collectionNotes, type CollectionFacts } from './symptomCollection'
import { findSymptom, symptomView } from './symptoms'

const VC_A = '11111111-1111-4111-8111-11111111111a'
const VC_B = '11111111-1111-4111-8111-11111111111b'

const collector = (id: string, kinds: string[], extra: Partial<CollectionFacts['collectors'][number]> = {}) => ({
  id, display_name: null, status: 'enabled' as const, data_kinds: kinds, runs: [], ...extra,
})

const healthy: CollectionFacts = {
  collectors: [
    collector('builtin.vcenter.events', ['event'], { display_name: 'vCenter Events' }),
    collector('builtin.vcenter.host_quickstats', ['metric'], { display_name: 'Host quickStats' }),
  ],
  catalog: [
    { key: 'host.cpu.usage_pct', collector_id: 'builtin.vcenter.host_quickstats' },
    { key: 'host.mem.usage_pct', collector_id: 'builtin.vcenter.host_quickstats' },
  ],
  spans: [],
  spansTotal: 0,
}

const scope = { sources: ['event', 'metric'] as const, metricKeys: ['host.cpu.usage_pct', 'host.mem.usage_pct'], vcenterId: null, vcenterCount: 2, symptomId: 'host-down' as const }

describe('収集していないデータの注記（Issue #554）', () => {
  it('収集に問題が見えなければ注記を出さない', () => {
    expect(collectionNotes(healthy, scope)).toEqual([])
  })

  it('vCenter が 1 つも登録されていなければ、そのことだけを出す', () => {
    expect(collectionNotes(healthy, { ...scope, vcenterCount: 0 })).toEqual(['vCenter が登録されていません。'])
  })

  it('手掛かりの元になるコレクタが無効・読み込みの失敗なら出す（関係しないコレクタは出さない）', () => {
    const facts: CollectionFacts = {
      ...healthy,
      collectors: [
        collector('builtin.vcenter.events', ['event'], { display_name: 'vCenter Events', status: 'disabled' }),
        collector('builtin.vcenter.host_quickstats', ['metric'], { display_name: 'Host quickStats', status: 'failed' }),
        collector('builtin.vcenter.datastore_capacity', ['metric'], { status: 'disabled' }),
      ],
    }
    expect(collectionNotes(facts, scope)).toEqual([
      'vCenter Events（イベント）の収集は無効です。',
      'Host quickStats（メトリクス）は読み込みに失敗しています。',
    ])
  })

  it('直近の収集の失敗は、絞った vCenter のものだけを出す', () => {
    const runs = [
      { vcenter_id: VC_A, vcenter_name: 'vc-a', status: 'failed' as const },
      { vcenter_id: VC_B, vcenter_name: 'vc-b', status: 'ok' as const },
    ]
    const facts: CollectionFacts = {
      ...healthy,
      collectors: [collector('builtin.vcenter.events', ['event'], { display_name: 'vCenter Events', runs }), healthy.collectors[1]],
    }
    expect(collectionNotes(facts, scope)).toEqual(['vCenter Events（イベント）の直近の収集が失敗しています（vc-a）。'])
    expect(collectionNotes(facts, { ...scope, vcenterId: VC_B })).toEqual([])
  })

  it('種別にイベントが無ければイベントのコレクタを見ない。イベントのコレクタが 1 つも無ければ出す', () => {
    const facts: CollectionFacts = { ...healthy, collectors: [healthy.collectors[1]] }
    expect(collectionNotes(facts, scope)).toEqual(['イベントを収集するコレクタがありません。'])
    expect(collectionNotes(facts, { ...scope, sources: ['metric'] })).toEqual([])
  })

  it('確かめるメトリクスを記録するコレクタが読み込まれていなければ出す', () => {
    const facts: CollectionFacts = { ...healthy, catalog: [healthy.catalog[0]] }
    expect(collectionNotes(facts, scope)).toEqual(['ホストのメモリ使用率を記録するコレクタは読み込まれていません。'])
  })

  it('記録するコレクタが無い指標は対象の種類ごとに 1 行にまとめ、何の遅延かを書く（Issue #563）', () => {
    const facts: CollectionFacts = { ...healthy, catalog: [] }
    const metricKeys = symptomView(findSymptom('storage')!, 'Datastore').metricKeys
    expect(collectionNotes(facts, { ...scope, symptomId: 'storage', metricKeys })).toEqual([
      'ホストのディスク遅延を記録するコレクタは読み込まれていません。',
      'データストアの容量の使用率・読み取りの遅延・書き込みの遅延を記録するコレクタは読み込まれていません。',
    ])
    expect(collectionNotes(facts, { ...scope, metricKeys: ['plugin.a', 'vm.cpu.ready_pct', 'plugin.b'] })).toEqual([
      'VM の CPU Ready を記録するコレクタは読み込まれていません。',
      'plugin.a・plugin.b を記録するコレクタは読み込まれていません。',
    ])
  })

  it('同じ vCenter・コレクタの取りきった範囲が期間に 2 つ以上あれば、収集が途切れたと出す（1 つなら出さない）', () => {
    const span = (vcenter_id: string, vcenter_name: string) => ({ collector_id: 'builtin.vcenter.events', vcenter_id, vcenter_name })
    const facts: CollectionFacts = { ...healthy, spans: [span(VC_A, 'vc-a'), span(VC_A, 'vc-a'), span(VC_B, 'vc-b')], spansTotal: 3 }
    expect(collectionNotes(facts, scope)).toEqual(['vCenter Events（イベント）の収集が、期間の中で途切れています（vc-a）。'])
    expect(collectionNotes(facts, { ...scope, vcenterId: VC_B })).toEqual([])
  })

  it('取りきった範囲が多くて一部だけを読んだときは、そのことを添える', () => {
    const facts: CollectionFacts = { ...healthy, spans: [], spansTotal: 500 }
    expect(collectionNotes(facts, scope)).toEqual(['収集の記録が多いため、収集の途切れは一部の記録だけで確かめました。'])
  })

  it('VM が遅いでは、VM の指標の記録の仕方を常に添える', () => {
    const facts: CollectionFacts = {
      ...healthy,
      catalog: [{ key: 'vm.cpu.ready_pct', collector_id: 'builtin.vcenter.host_quickstats' }],
    }
    expect(collectionNotes(facts, { ...scope, symptomId: 'vm-slow', metricKeys: ['vm.cpu.ready_pct'] })).toEqual([
      'VM の指標は、既定では、負荷の高いホストの上位の VM だけを記録します。',
    ])
  })
})
