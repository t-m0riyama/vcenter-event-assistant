import { validateApiRange } from '../../datetime/apiRangeLimit'
import { describe, expect, it } from 'vitest'

import type { TimelineViewItem } from '../../api/schemas'
import { DEFAULT_TIMELINE_CONDITIONS } from '../../routing/timelineHash'
import {
  anchorWindow,
  bucketRange,
  bucketStartContaining,
  buildItemMarkers,
  buildViewRequest,
  conditionsFromViewRequest,
  correlationHashForItem,
  metricsFocusForItem,
  dragRange,
  entityCandidates,
  formatDurationMs,
  groupTimelineItemsByFilter,
  isMetricOmitted,
  metricIntervalText,
  omittedKindLabels,
  nearestItemIdToAnchor,
  omittedSourceMessages,
  resolveTimelineRange,
  sortTimelineItems,
  unknownTimelineItemSources,
  widenRange,
  widenRangeBackward,
} from './timelineModel'

function item(id: string, ts: string, extra: Partial<TimelineViewItem> = {}): TimelineViewItem {
  return { id, kind: 'event', timestamp_utc: ts, level: 'info', title: id, count: 1, ref: {}, ...extra }
}

describe('entityCandidates（対象が未確定のときの候補）', () => {
  const at = (id: string, extra: Partial<TimelineViewItem>) => item(id, '2026-03-22T00:00:00Z', extra)
  const vm = (id: string, name: string, vcenter: string | null, moid: string | null, extra: Partial<TimelineViewItem> = {}) => at(id, {
    entity_name: name, entity_type: 'VirtualMachine', vcenter_id: vcenter, vcenter_name: vcenter && `vc-${vcenter}`,
    ref: { entity_moid: moid }, ...extra,
  })

  it('対象名に入力が含まれ（大文字と小文字は区別しない）、vCenter と moid を持つ行の対象を、重ならないように先に出た順で並べる', () => {
    const items = [
      vm('1', 'DB-01', 'a', 'vm-1'),
      vm('2', 'web-01', 'a', 'vm-3'),
      vm('3', 'db-02', 'a', 'vm-2'),
      vm('4', 'DB-01', 'a', 'vm-1', { kind: 'alert' }),
      // 同じ moid でも vCenter が違えば別の対象
      vm('5', 'db-01', 'b', 'vm-1', { entity_type: null, vcenter_name: null }),
    ]
    expect(entityCandidates(items, ' db ')).toEqual([
      { entityName: 'DB-01', entityType: 'VirtualMachine', vcenterId: 'a', vcenterName: 'vc-a', entityMoid: 'vm-1' },
      { entityName: 'db-02', entityType: 'VirtualMachine', vcenterId: 'a', vcenterName: 'vc-a', entityMoid: 'vm-2' },
      { entityName: 'db-01', entityType: null, vcenterId: 'b', vcenterName: null, entityMoid: 'vm-1' },
    ])
  })

  it('vCenter か moid の無い行と、入力が空のときは候補にしない', () => {
    const items = [vm('1', 'db-01', null, 'vm-1'), vm('2', 'db-02', 'a', null), vm('3', 'db-03', 'a', '  ')]
    expect(entityCandidates(items, 'db')).toEqual([])
    expect(entityCandidates([vm('4', 'db-04', 'a', 'vm-4')], '  ')).toEqual([])
  })

  it('ログの行は、集めたホストの表記に入力が含まれるときも、対象名で候補にする（Issue #569）', () => {
    const log = (id: string, ref: Partial<TimelineViewItem['ref']>, name = 'esx01') => vm(id, name, 'a', null, {
      kind: 'log', entity_type: 'HostSystem', title: '10.0.0.5 vmkernel', ref,
    })
    const linked = { entity_moid: 'host-1', log_host: '10.0.0.5', log_kind: 'vmkernel' }
    const candidate = { entityName: 'esx01', entityType: 'HostSystem', vcenterId: 'a', vcenterName: 'vc-a', entityMoid: 'host-1' }
    const items = [log('1', linked), log('2', linked)]
    expect(entityCandidates(items, '10.0.0.5')).toEqual([candidate])
    expect(entityCandidates(items, 'ESX01')).toEqual([candidate])
    expect(entityCandidates(items, '10.0.0.6')).toEqual([])
    // moid の無い行（対応の無いホスト）は、今と同じく候補にしない
    expect(entityCandidates([log('3', { log_host: '10.0.0.5', log_kind: 'vmkernel' }, '10.0.0.5')], '10.0.0.5')).toEqual([])
    // 項目の無い行は対象名だけで見る。ログでない行の log_host は使わない
    expect(entityCandidates([log('4', { entity_moid: 'host-1' })], '10.0.0.5')).toEqual([])
    expect(entityCandidates([log('5', { entity_moid: 'host-1' })], 'esx01')).toEqual([candidate])
    expect(entityCandidates([{ ...log('6', linked), kind: 'event' }], '10.0.0.5')).toEqual([])
  })
})

describe('一覧の絞り込み', () => {
  it('種別によらずレベルと構成変更の印で絞り、まとめた行も 1 行と数える', () => {
    const at = (id: string, extra: Partial<TimelineViewItem>) => item(id, '2026-03-22T00:00:00Z', extra)
    const event = at('event', { level: 'warning' })
    const change = at('change', { config_change_kind: 'vm_reconfigure', count: 3 })
    const metric = at('metric', { kind: 'metric', level: 'warning' })
    const log = at('log', { kind: 'log', level: 'error', count: 8 })
    const firing = at('firing', { kind: 'alert', level: 'critical' })
    const recovered = at('recovered', { kind: 'alert', level: 'info' })
    const info = at('info', { config_change_kind: null })
    const items = [event, change, metric, log, firing, recovered, info]

    const grouped = groupTimelineItemsByFilter(items)
    expect(grouped.all).toEqual(items)
    expect(grouped.notable).toEqual([event, change, metric, log, firing])
    expect(grouped.config).toEqual([change])
    expect(Object.values(grouped).map((rows) => rows.length)).toEqual([7, 5, 1])
  })

  it('取得対象外、上限で省いた種別、対象名がなく集計できないログを不明にする', () => {
    const { sources } = DEFAULT_TIMELINE_CONDITIONS
    expect(unknownTimelineItemSources(sources, [], false)).toEqual([])
    expect(unknownTimelineItemSources(['alert', 'metric'], [], false)).toEqual(['event', 'log'])
    expect(unknownTimelineItemSources(sources, [{ source: 'log', reason: 'limit' }], false)).toEqual(['log'])
    expect(unknownTimelineItemSources(sources, [], true)).toEqual(['log'])
    expect(unknownTimelineItemSources(['event', 'metric'], [{ source: 'metric', reason: 'limit' }], true))
      .toEqual(['alert', 'metric', 'log'])
  })
})

describe('buildItemMarkers', () => {
  const buckets = ['00:30', '00:40', '00:50'].map((time) => ({
    bucket_start_utc: `2026-03-22T${time}:00`,
    event_total: 0,
    event_notable: 0,
    alert: 0,
    metric_breach: 0,
    log_error: 0,
  }))
  const toUtc = '2026-03-22T00:55:00Z'
  const at = (id: string, time: string, extra: Partial<TimelineViewItem> = {}) =>
    item(id, `2026-03-22T${time}`, { level: 'error', ...extra })
  const build = (...items: TimelineViewItem[]) => buildItemMarkers(items, buckets, 600, toUtc)

  it('イベント・構成変更・通知・ログの順で振り分け、構成変更をイベントに重ねない', () => {
    const lanes = build(
      at('log', '00:31:00', { kind: 'log', level: 'critical' }),
      at('change-info', '00:31:00', { level: 'info', config_change_kind: 'vm_reconfigure' }),
      at('alert', '00:31:00', { kind: 'alert' }),
      at('change-error', '00:31:00', { config_change_kind: 'vm_reconfigure' }),
      at('event', '00:31:00'),
    )
    expect(lanes.map(({ kind, markers }) => [kind, markers.map(({ itemIds }) => itemIds)])).toEqual([
      ['event', [['event']]],
      ['configChange', [['change-info', 'change-error']]],
      ['alert', [['alert']]],
      ['log', [['log']]],
    ])
  })

  it('メトリクスのほか、構成変更以外の情報と印のない行を省く', () => {
    expect(build(
      at('metric', '00:31:00', { kind: 'metric', level: 'critical' }),
      at('metric-warning', '00:31:00', { kind: 'metric', level: 'warning' }),
      at('metric-with-config-kind', '00:31:00', { kind: 'metric', level: 'critical', config_change_kind: 'vm_reconfigure' }),
      at('info', '00:31:00', { level: 'info' }),
      at('log-info', '00:31:00', { kind: 'log', level: 'info' }),
      at('log', '00:31:00', { kind: 'log' }),
    ).map(({ kind, markers }) => [kind, markers[0].itemIds])).toEqual([['log', ['log']]])
  })

  it('警告の行も印にし、同じ時間帯の重大度の内訳に数える', () => {
    const lanes = build(
      at('event-warning', '00:31:00', { level: 'warning' }),
      at('alert-warning', '00:31:00', { kind: 'alert', level: 'warning' }),
      at('log-warning', '00:31:00', { kind: 'log', level: 'warning', count: 6 }),
      at('log-error', '00:32:00', { kind: 'log', level: 'error' }),
    )
    expect(lanes.map(({ kind, markers }) => [kind, markers[0].itemIds])).toEqual([
      ['event', ['event-warning']],
      ['alert', ['alert-warning']],
      ['log', ['log-warning', 'log-error']],
    ])
    expect(lanes[0].markers[0]).toMatchObject({ level: 'warning', levelCounts: { critical: 0, error: 0, warning: 1, info: 0 } })
    expect(lanes[2].markers[0]).toMatchObject({ count: 7, level: 'error', levelCounts: { critical: 0, error: 1, warning: 6, info: 0 } })
  })

  it('同じ時間帯の行をまとめ、最大の重大度と件数を出す。最新は開始時刻、同時刻は後の要素で選ぶ', () => {
    const [lane] = build(
      at('tied-first', '00:35:00.123900Z', { count: 7 }),
      at('tied-last', '01:35:00.123100+01:00', { title: '最新のタイトル' }),
      at('slightly-older', '00:35:00.122999Z', { level: 'critical' }),
      at('older', '00:32:00', { end_utc: '2026-03-22T00:52:00Z', level: 'critical', count: 2 }),
    )
    expect(lane.markers).toHaveLength(1)
    expect(lane.markers[0]).toMatchObject({
      bucketIndex: 0,
      count: 11,
      levelCounts: { critical: 3, error: 8, warning: 0, info: 0 },
      level: 'critical',
      latest: { id: 'tied-last', title: '最新のタイトル' },
      itemIds: ['tied-first', 'tied-last', 'slightly-older', 'older'],
    })
  })

  it('全行で共通の幅でバケットをまとめ、短い端は手前の組に含める', () => {
    const grid = Array.from({ length: 9 }, (_, i) => ({
      ...buckets[0], bucket_start_utc: `2026-03-22T00:${30 + i}:00Z`,
    }))
    const [events, alerts] = buildItemMarkers([
      at('first', '00:30:30', { level: 'critical' }),
      at('latest', '00:32:59', { count: 2 }),
      at('older', '00:31:50'),
      at('next', '00:33:00'),
      at('alert', '00:31:40', { kind: 'alert' }),
    ], grid, 60, '2026-03-22T00:39:00Z', 80)
    expect(events.markers.map(({ bucketIndex, bucketCount, count, latest, levelCounts }) => (
      [bucketIndex, bucketCount, count, latest.id, levelCounts]
    ))).toEqual([
      [0, 3, 4, 'latest', { critical: 1, error: 3, warning: 0, info: 0 }],
      [3, 3, 1, 'next', { critical: 0, error: 1, warning: 0, info: 0 }],
    ])
    expect(alerts.markers[0]).toMatchObject({ bucketIndex: 0, bucketCount: 3 })

    const [tail] = buildItemMarkers([at('tail', '00:38:00')], grid, 60, '2026-03-22T00:39:00Z', 60)
    expect(tail.markers[0]).toMatchObject({ bucketIndex: 4, bucketCount: 5 })
  })

  it('開始とバケットの境界を含み、期間の終わりとその前後の期間外を除く', () => {
    const [lane] = build(
      at('last', '00:54:59.999999Z'),
      at('before', '00:29:59.999999Z', { end_utc: '2026-03-22T00:32:00Z' }),
      at('start', '00:30:00'),
      at('next', '00:40:00'),
      at('end', '00:55:00'),
      at('after', '00:56:00'),
    )
    expect(lane.markers.map(({ bucketIndex, itemIds }) => [bucketIndex, itemIds])).toEqual([
      [0, ['start']], [1, ['next']], [2, ['last']],
    ])
  })

  it('値のない時間帯に印を伸ばさず、バケットがなければ行を返さない', () => {
    const entries = [at('first', '00:31:00'), at('last', '00:51:00')]
    expect(build(...entries)[0].markers.map(({ bucketIndex }) => bucketIndex)).toEqual([0, 2])
    expect(buildItemMarkers(entries, [], 600, toUtc)).toEqual([])
  })
})

describe('timelineModel', () => {
  it('直近 N 時間は今を終わりに解決し、固定はそのまま', () => {
    const now = Date.parse('2026-03-22T01:00:00Z')
    expect(resolveTimelineRange({ mode: 'rolling', durationMs: 3_600_000 }, now)).toEqual({
      from: '2026-03-22T00:00:00.000Z',
      to: '2026-03-22T01:00:00.000Z',
    })
    expect(resolveTimelineRange({ mode: 'fixed', from: 'a', to: 'b' }, now)).toEqual({ from: 'a', to: 'b' })
  })

  it('期間の検証: 逆順・同じ秒・90 日超を断る', () => {
    expect(validateApiRange({ from: '2026-03-22T00:00:00Z', to: '2026-03-22T00:00:00.900Z' })).toMatch('前')
    expect(validateApiRange({ from: '2026-03-22T01:00:00Z', to: '2026-03-22T00:00:00Z' })).toMatch('前')
    expect(validateApiRange({ from: '2026-01-01T00:00:00Z', to: '2026-04-02T00:00:00Z' })).toMatch('90')
    expect(validateApiRange({ from: '2026-03-22T00:00:00Z', to: '2026-03-22T00:00:01Z' })).toBeNull()
  })

  it('棒の範囲は開始 + バケット幅。最後の棒は期間の終わりで切る', () => {
    expect(bucketRange('2026-03-22T00:10:00Z', 60, '2026-03-22T01:00:00Z')).toEqual({
      from: '2026-03-22T00:10:00.000Z',
      to: '2026-03-22T00:11:00.000Z',
    })
    expect(bucketRange('2026-03-22T00:59:00Z', 120, '2026-03-22T01:00:30Z').to).toBe('2026-03-22T01:00:30.000Z')
  })

  it('ドラッグの範囲は始点・終点の順不同で、終点の棒の終わりまで', () => {
    const r = dragRange('2026-03-22T00:30:00Z', '2026-03-22T00:10:00Z', 300, '2026-03-22T01:00:00Z')
    expect(r).toEqual({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:35:00.000Z' })
  })

  it('起点を中心にした前後の範囲', () => {
    expect(anchorWindow('2026-03-22T01:00:00Z', 900_000)).toEqual({
      from: '2026-03-22T00:45:00.000Z',
      to: '2026-03-22T01:15:00.000Z',
    })
  })

  it('期間を広げる: 直近は終わりを保って前へ、固定は前後へ、上限は 90 日', () => {
    const cur = { from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T01:00:00.000Z' }
    expect(widenRange(cur, { mode: 'rolling', durationMs: 3_600_000 })).toEqual({
      from: '2026-03-21T23:00:00.000Z',
      to: '2026-03-22T01:00:00.000Z',
    })
    expect(widenRange(cur, { mode: 'fixed', ...cur })).toEqual({
      from: '2026-03-21T23:30:00.000Z',
      to: '2026-03-22T01:30:00.000Z',
    })
    const huge = widenRange({ from: '2026-01-01T00:00:00.000Z', to: '2026-03-30T00:00:00.000Z' }, { mode: 'fixed', from: '', to: '' })
    expect(validateApiRange(huge)).toBeNull()
  })

  it('期間を前へ広げる（症状の案内）: 直近は次のプリセット、ほかは終わりを保って始まりだけを 2 倍の幅へ', () => {
    const now = Date.parse('2026-03-22T12:00:00.000Z')
    expect(widenRangeBackward({ mode: 'rolling', durationMs: 3_600_000 }, now)).toEqual({ mode: 'rolling', durationMs: 6 * 3_600_000 })
    expect(widenRangeBackward({ mode: 'rolling', durationMs: 24 * 3_600_000 }, now)).toEqual({
      mode: 'fixed', from: '2026-03-20T12:00:00.000Z', to: '2026-03-22T12:00:00.000Z',
    })
    const fixed = { mode: 'fixed', from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T01:00:00.000Z' } as const
    expect(widenRangeBackward(fixed, now)).toEqual({ mode: 'fixed', from: '2026-03-21T23:00:00.000Z', to: '2026-03-22T01:00:00.000Z' })
  })

  it('期間を前へ広げる: 上限の 90 日で止め、上限に達していれば null', () => {
    const now = Date.parse('2026-03-22T12:00:00.000Z')
    const sixtyDays = { mode: 'fixed', from: '2026-01-21T00:00:00.000Z', to: '2026-03-22T00:00:00.000Z' } as const
    const capped = widenRangeBackward(sixtyDays, now)
    expect(capped).toMatchObject({ mode: 'fixed', to: '2026-03-22T00:00:00.000Z' })
    expect(capped && capped.mode === 'fixed' && validateApiRange(capped)).toBeNull()
    expect(capped && capped.mode === 'fixed' && Date.parse(capped.to) - Date.parse(capped.from)).toBe(90 * 86_400_000)
    expect(widenRangeBackward(capped!, now)).toBeNull()
  })

  it('起点に最も近い行（区間は区間までの距離）。起点が無ければ null', () => {
    const items = [
      item('a', '2026-03-22T00:10:00Z'),
      item('b', '2026-03-22T00:20:00Z', { end_utc: '2026-03-22T00:40:00Z', count: 3 }),
      item('c', '2026-03-22T00:55:00Z'),
    ]
    expect(nearestItemIdToAnchor(items, '2026-03-22T00:30:00Z')).toBe('b')
    expect(nearestItemIdToAnchor(items, '2026-03-22T00:50:00Z')).toBe('c')
    expect(nearestItemIdToAnchor(items, null)).toBeNull()
    expect(nearestItemIdToAnchor([], '2026-03-22T00:30:00Z')).toBeNull()
  })

  it('起点を含む棒を探す', () => {
    const buckets = ['00:00', '00:10', '00:20'].map((t) => ({
      bucket_start_utc: `2026-03-22T${t}:00Z`,
      event_total: 0,
      event_notable: 0,
      alert: 0,
      metric_breach: 0,
      log_error: 0,
    }))
    expect(bucketStartContaining(buckets, 600, '2026-03-22T00:14:59Z')).toBe('2026-03-22T00:10:00Z')
    expect(bucketStartContaining(buckets, 600, '2026-03-22T01:00:00Z')).toBeNull()
  })

  it('並び順: asc は API のまま、desc は反転（元の配列は変えない）', () => {
    const items = [item('a', '2026-03-22T00:00:00Z'), item('b', '2026-03-22T00:01:00Z')]
    expect(sortTimelineItems(items, 'asc').map((i) => i.id)).toEqual(['a', 'b'])
    expect(sortTimelineItems(items, 'desc').map((i) => i.id)).toEqual(['b', 'a'])
    expect(items.map((i) => i.id)).toEqual(['a', 'b'])
  })

  it('API 本文は設定した条件だけを載せる', () => {
    const range = { from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T01:00:00.000Z' }
    expect(buildViewRequest(DEFAULT_TIMELINE_CONDITIONS, range)).toEqual({
      ...range,
      min_score: 1,
      sources: ['event', 'alert', 'metric', 'log'],
      metric_threshold_cpu_pct: 80,
      metric_threshold_memory_pct: 85,
    })
    expect(
      buildViewRequest({ ...DEFAULT_TIMELINE_CONDITIONS, cpuThresholdPct: 95, memoryThresholdPct: 60.5 }, range),
    ).toMatchObject({ metric_threshold_cpu_pct: 95, metric_threshold_memory_pct: 60.5 })
    expect(
      buildViewRequest(
        { ...DEFAULT_TIMELINE_CONDITIONS, anchor: '2026-03-22T00:30:00.000Z', vcenterId: 'vc', entity: 'esx', sources: ['alert'] },
        range,
      ),
    ).toMatchObject({ anchor: '2026-03-22T00:30:00.000Z', vcenter_id: 'vc', entity: 'esx', sources: ['alert'] })
  })

  it('moid は vCenter があるときだけ API 本文に載せる', () => {
    const range = { from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z' }
    const conditions = { ...DEFAULT_TIMELINE_CONDITIONS, entity: 'esx01', entityMoid: 'host-10' }
    expect(buildViewRequest(conditions, range)).not.toHaveProperty('entity_moid')
    expect(buildViewRequest({ ...conditions, vcenterId: 'vc' }, range)).toMatchObject({
      entity: 'esx01', entity_moid: 'host-10', vcenter_id: 'vc',
    })
  })

  it('保存済みの moid は前後の空白を除き、vCenter が null なら捨てる', () => {
    const request = { from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z', entity_moid: ' \thost-10  ' }
    const vcenterId = '11111111-1111-4111-8111-111111111111'
    expect(conditionsFromViewRequest({ ...request, vcenter_id: vcenterId }))
      .toMatchObject({ vcenterId, entityMoid: 'host-10' })
    expect(conditionsFromViewRequest({ ...request, vcenter_id: null }))
      .toMatchObject({ vcenterId: '', entityMoid: null })
  })

  it('イベント・ログで開くリンクは行の時刻の前後 5 分と vCenter。vCenter が無ければ null', () => {
    const it1 = item('e', '2026-03-22T00:10:00', { vcenter_id: 'vc-1' })
    const link = correlationHashForItem('events', it1)!
    expect(link.startsWith('#/events?')).toBe(true)
    const params = new URLSearchParams(link.split('?')[1])
    expect(params.get('vcenter_id')).toBe('vc-1')
    expect(params.get('from')).toBe('2026-03-22T00:05:00.000Z')
    expect(params.get('to')).toBe('2026-03-22T00:15:00.000Z')
    expect(correlationHashForItem('logs', item('x', '2026-03-22T00:10:00Z'))).toBeNull()
  })

  it('グラフで開く条件は行の時刻の前後 30 分と vCenter と起点の目印。vCenter が無い行・読めない時刻は null', () => {
    expect(metricsFocusForItem(item('e', '2026-03-22T00:10:00', { vcenter_id: 'vc-1' }))).toEqual({
      from: '2026-03-21T23:40:00.000Z',
      to: '2026-03-22T00:40:00.000Z',
      vcenterId: 'vc-1',
      markerUtc: '2026-03-22T00:10:00.000Z',
    })
    // まとめた行は最初の時刻の 30 分前から end_utc の 30 分後まで。目印は最初の時刻
    expect(
      metricsFocusForItem(
        item('m', '2026-03-22T00:10:00Z', { vcenter_id: 'vc-1', count: 3, end_utc: '2026-03-22T00:50:00' }),
      ),
    ).toMatchObject({ from: '2026-03-21T23:40:00.000Z', to: '2026-03-22T01:20:00.000Z', markerUtc: '2026-03-22T00:10:00.000Z' })
    // metric のアラートは指標、イベントはイベント種別を渡す（それ以外の種別・値は渡さない）
    expect(
      metricsFocusForItem(item('a', '2026-03-22T00:10:00Z', { kind: 'alert', vcenter_id: 'vc-1', ref: { metric_key: 'host.mem.usage_pct' } })),
    ).toMatchObject({ metricKey: 'host.mem.usage_pct' })
    expect(
      metricsFocusForItem(item('v', '2026-03-22T00:10:00Z', { kind: 'event', vcenter_id: 'vc-1', ref: { event_type: 'VmPoweredOffEvent' } })),
    ).toMatchObject({ chartEventType: 'VmPoweredOffEvent' })
    const plain = metricsFocusForItem(item('p', '2026-03-22T00:10:00Z', { vcenter_id: 'vc-1' }))!
    expect(plain.metricKey).toBeUndefined()
    expect(plain.chartEventType).toBeUndefined()
    expect(metricsFocusForItem(item('x', '2026-03-22T00:10:00Z'))).toBeNull()
    expect(metricsFocusForItem(item('y', 'broken', { vcenter_id: 'vc-1' }))).toBeNull()
  })

  it('グラフで開く条件（メトリクスの行）: 開始の 30 分前から終了の 30 分後、指標は ref.metric_key、縦線はピークの時刻', () => {
    const base = {
      kind: 'metric' as const,
      vcenter_id: 'vc-1',
      end_utc: '2026-03-22T00:15:00Z',
      ref: { metric_key: 'host.cpu.usage_pct', peak_at_utc: '2026-03-22T00:10:00Z' },
    }
    expect(metricsFocusForItem(item('m', '2026-03-22T00:05:00Z', base))).toEqual({
      from: '2026-03-21T23:35:00.000Z',
      to: '2026-03-22T00:45:00.000Z',
      vcenterId: 'vc-1',
      markerUtc: '2026-03-22T00:10:00.000Z',
      metricKey: 'host.cpu.usage_pct',
    })
    // ピークの時刻が無ければ区間の開始。単発（end_utc なし）は開始の前後 30 分
    expect(
      metricsFocusForItem(item('m', '2026-03-22T00:05:00Z', { ...base, end_utc: null, ref: { metric_key: 'host.mem.usage_pct' } })),
    ).toEqual({
      from: '2026-03-21T23:35:00.000Z',
      to: '2026-03-22T00:35:00.000Z',
      vcenterId: 'vc-1',
      markerUtc: '2026-03-22T00:05:00.000Z',
      metricKey: 'host.mem.usage_pct',
    })
    // 読めないピークの時刻は使わない
    expect(
      metricsFocusForItem(item('m', '2026-03-22T00:05:00Z', { ...base, ref: { metric_key: 'k', peak_at_utc: 'broken' } }))?.markerUtc,
    ).toBe('2026-03-22T00:05:00.000Z')
  })

  it('グラフで開く条件: ログの行は指標が無いので出さない（null）', () => {
    expect(metricsFocusForItem(item('l', '2026-03-22T00:10:00Z', { kind: 'log', vcenter_id: 'vc-1' }))).toBeNull()
  })

  it('ログで開くリンクは、最初の時刻の 5 分前から最後の時刻の 5 分後まで', () => {
    const link = correlationHashForItem(
      'logs',
      item('l', '2026-03-22T01:00:00Z', { kind: 'log', vcenter_id: 'vc-1', count: 2, end_utc: '2026-03-22T01:01:00Z' }),
    )!
    const params = new URLSearchParams(link.split('?')[1])
    expect(params.get('from')).toBe('2026-03-22T00:55:00.000Z')
    expect(params.get('to')).toBe('2026-03-22T01:06:00.000Z')
  })

  it('継続時間は秒・分・時間・日で人が読める形にする', () => {
    expect(formatDurationMs(0)).toBe('0 秒')
    expect(formatDurationMs(45_000)).toBe('45 秒')
    expect(formatDurationMs(60_000)).toBe('1 分')
    expect(formatDurationMs(10 * 60_000)).toBe('10 分')
    expect(formatDurationMs(65 * 60_000)).toBe('1 時間 5 分')
    expect(formatDurationMs(2 * 3_600_000)).toBe('2 時間')
    expect(formatDurationMs(27 * 3_600_000)).toBe('1 日 3 時間')
    expect(formatDurationMs(48 * 3_600_000)).toBe('2 日')
    expect(formatDurationMs(-5)).toBe('0 秒')
  })

  it('省いた種別の知らせで、ログの件数は件数の推移にあり、メトリクスはグラフにも出ないことが分かる', () => {
    expect(omittedSourceMessages([])).toEqual([])
    const [log] = omittedSourceMessages([{ source: 'log', reason: 'too_many_rows' }])
    expect(log).toContain('ログは件数が多すぎるため、一覧から省いています')
    expect(log).toContain('件数は「件数の推移」に出ています')
    const [metric] = omittedSourceMessages([{ source: 'metric', reason: 'too_many_rows' }])
    expect(metric).toContain('メトリクスの超過区間')
    expect(metric).toContain('グラフにも出ていません')
    // メトリクスは、超過しているサンプルが多いと省くので、しきい値を上げる対処も案内する
    expect(metric).toContain('しきい値を上げるか、期間を短くするか、対象を絞ってください')
    expect(
      omittedSourceMessages([
        { source: 'metric', reason: 'too_many_rows' },
        { source: 'log', reason: 'too_many_rows' },
      ]),
    ).toHaveLength(2)
    // 知らない種別・理由も黙って捨てず、種別名つきで知らせる
    expect(omittedSourceMessages([{ source: 'other', reason: 'x' }])[0]).toContain('other')
  })

  it('メトリクスを省いたかは omitted_sources から判定する', () => {
    expect(isMetricOmitted([])).toBe(false)
    expect(isMetricOmitted([{ source: 'log', reason: 'too_many_rows' }])).toBe(false)
    expect(isMetricOmitted([{ source: 'metric', reason: 'too_many_rows' }])).toBe(true)
  })

  describe('metricIntervalText: 期間の端で続く超過の文（4 通り × 終了あり・単発）', () => {
    const fmt = (iso: string) => (iso.startsWith('2026-03-22T00:05') ? 'S' : 'E')
    const base = { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:15:00Z' }
    const text = (extra: Partial<TimelineViewItem>, ref: TimelineViewItem['ref'] = {}) =>
      metricIntervalText({ ...base, ...extra, ref }, fmt)

    it('どちらも偽: 「S から E まで（継続 N 分）」、単発は「S（単発）」', () => {
      expect(text({})).toBe('超過区間: S から E まで（継続 10 分）')
      expect(text({ end_utc: null })).toBe('超過区間: S（単発）')
      expect(text({}, { continues_from_before: false, continues_after: false })).toBe('超過区間: S から E まで（継続 10 分）')
    })

    it('continues_from_before だけ真: 開始を言い切らず、継続は「N 分以上」', () => {
      expect(text({}, { continues_from_before: true })).toBe('超過区間: 期間の開始前から E まで（継続 10 分以上）')
      expect(text({ end_utc: null }, { continues_from_before: true })).toBe('超過区間: 期間の開始前から S まで（継続）')
    })

    it('continues_after だけ真: 終わりを言い切らず「期間の終わりでも継続中」、継続は「N 分以上」。単発とは言わない', () => {
      expect(text({}, { continues_after: true })).toBe('超過区間: S から（期間の終わり（E）でも継続中。継続 10 分以上）')
      expect(text({ end_utc: null }, { continues_after: true })).toBe('超過区間: S から（期間の終わりでも継続中）')
      expect(text({ end_utc: null }, { continues_after: true })).not.toContain('単発')
    })

    it('両方真: 期間の開始前から期間の終わりまで継続', () => {
      const both = { continues_from_before: true, continues_after: true }
      expect(text({}, both)).toBe('超過区間: 期間の開始前から（期間の終わり（E）でも継続中。継続 10 分以上）')
      expect(text({ end_utc: null }, both)).toBe('超過区間: 期間の開始前から（期間の終わりでも継続中）')
    })
  })

  it('省いた種別の名前（ログ・メトリクス）を並べる', () => {
    expect(omittedKindLabels([])).toEqual([])
    expect(
      omittedKindLabels([
        { source: 'metric', reason: 'too_many_rows' },
        { source: 'log', reason: 'too_many_rows' },
      ]),
    ).toEqual(['メトリクス', 'ログ'])
    expect(omittedKindLabels([{ source: 'other', reason: 'x' }])).toEqual(['other'])
  })
})
