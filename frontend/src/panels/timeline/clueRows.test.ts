import { describe, expect, it } from 'vitest'

import {
  timelineConfigChangeSchema, timelineDetectedPatternGroupSchema, timelineDetectedPatternSchema, type TimelineViewItem,
} from '../../api/schemas'
import { timelineNewLogPatternSchema } from '../../api/schemas/logPatterns'
import { NEW_LOG_PATTERN_EXAMPLE } from '../../test/timelineViewFixtures'
import { clueRows, matchHighlight, pressedRows, timelineMergeKey, type HighlightRule, type HighlightScope, type TimelineClue } from './clueRows'
import { buildItemMarkers } from './timelineModel'

const START = '2026-03-22T00:30:00Z'
const END = '2026-03-22T01:30:00Z'
const VC = 'vc-a'
const TARGET = { vcenter_id: VC, entity_moid: 'host-1', entity_name: 'esx01' }
const BAND = { low: 0, median: 1, high: 2, weeks: 3 }
const CHANGE = timelineConfigChangeSchema.parse({
  ...TARGET, kind: 'host_config', label: 'ホストの設定の変更', first_utc: START, last_utc: END, event_ids: [4, 5],
})

function row(id: string, overrides: Partial<TimelineViewItem> = {}): TimelineViewItem {
  return {
    id, kind: 'event', timestamp_utc: '2026-03-22T00:25:00', end_utc: '2026-03-22T00:31:00Z',
    level: 'warning', title: 'イベント', vcenter_id: VC, entity_name: 'esx01', count: 2,
    ref: { entity_moid: 'host-1', event_type: 'HostEvent' }, ...overrides,
  }
}

function match(
  clue: TimelineClue,
  items: TimelineViewItem[],
  limits: Partial<Parameters<typeof clueRows>[1]> = {},
  options?: Parameters<typeof clueRows>[2],
) {
  return clueRows(clue, {
    items, from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T03:00:00Z',
    truncated: false, config_change_items_truncated: false, ...limits,
  }, options)
}

const later = { timestamp_utc: '2026-03-22T01:45:00Z', end_utc: null }
const otherTarget = { entity_name: 'esx01', ref: { entity_moid: 'host-2', event_type: 'HostEvent' } }
const otherCenter = { vcenter_id: 'vc-b' }

describe('clueRows', () => {
  it('最初の兆候は ID を優先し、無ければ同じ種類・対象で発生時刻を含むまとめた行を返す', () => {
    const signal = row('event:2', { timestamp_utc: START, end_utc: null })
    const merged = row('event:1')
    const atStart = row('event:3', { timestamp_utc: START, end_utc: null })
    const atEnd = row('event:4', { end_utc: START })
    const candidates = [
      row('alert:1', { kind: 'alert' }), row('event:7', otherCenter),
      row('event:8', otherTarget), row('event:9', later), row('event:10', { end_utc: null }),
      merged, atStart, atEnd,
    ]
    const clue = { kind: 'signal', data: signal } as const
    expect(match(clue, [...candidates, signal]).primary).toEqual([signal])
    expect(match(clue, candidates, { truncated: true })).toEqual({
      primary: [merged, atStart, atEnd], related: [], missingAtLimit: false,
    })
    expect(match({ kind: 'signal', data: { ...signal, ref: { event_type: 'HostEvent' } } }, [merged]).primary).toEqual([merged])
  })

  it.each([
    ['event', 'HostEvent', 'HostEvent', { event_type: 'HostEvent' }, { event_type: 'OtherEvent' }],
    ['log', 'esx01 vmkernel', 'esx01 hostd', {}, {}],
    ['metric', '超過', '超過', { metric_key: 'cpu' }, { metric_key: 'mem' }],
    ['alert', '発火', '発火', { alert_rule_id: 1 }, { alert_rule_id: 2 }],
  ] as const)('最初の兆候 %s は同じ対象・時刻でも内部の種別が違う行には当たらない', (kind, title, otherTitle, ref, otherRef) => {
    const signal = row(`${kind}:2`, { kind, title, ref, timestamp_utc: START })
    const exactType = row(`${kind}:1`, { kind, title, ref })
    const wrongType = row(`${kind}:3`, { kind, title: otherTitle, ref: otherRef })
    const clue = { kind: 'signal', data: signal } as const
    expect(match(clue, [wrongType, exactType]).primary).toEqual([exactType])
    expect(match(clue, [wrongType], { truncated: true }).missingAtLimit).toBe(true)
  })

  it.each(['event', 'log'] as const)('最初の兆候 %s はまとめるときのレベルも一致させる', (kind) => {
    const signal = row(`${kind}:2`, { kind, timestamp_utc: START })
    const differentLevel = row(`${kind}:1`, { kind, level: 'error' })
    expect(match({ kind: 'signal', data: signal }, [differentLevel]).primary).toEqual([])
  })

  it('障害パターンでは ID の行を主、対象と期間で合うイベントだけを従として重複なく返す', () => {
    const pattern = timelineDetectedPatternSchema.parse({
      ...TARGET, pattern_id: 'pdl', title: 'PDL', description: 'PDL', level: 'critical',
      first_utc: START, last_utc: END, event_count: 3, event_ids: [2, 3, 4],
    })
    const primary = row('event:2', otherTarget)
    const primaryInScope = row('event:4')
    const merged = row('event:1')
    const atEnd = row('event:6', { timestamp_utc: END, end_utc: null, count: 1 })
    const clue = { kind: 'pattern', data: pattern } as const
    expect(match(clue, [
      row('event:5', otherCenter), row('event:3', { kind: 'metric' }),
      row('event:8', otherTarget), row('event:9', later), row('metric:10', { kind: 'metric' }), primary, primaryInScope, merged, atEnd,
    ])).toEqual({ primary: [primary, primaryInScope, merged], related: [atEnd], missingAtLimit: false })
    expect(match(clue, [merged], { truncated: true })).toEqual({
      primary: [], related: [merged], missingAtLimit: true,
    })
    const otherType = row('event:7', { ref: { entity_moid: 'host-1', event_type: 'OtherType' } })
    expect(match(clue, [merged, atEnd, otherType], { truncated: true }, { patternEventTypes: new Set(['HostEvent']) })).toEqual({
      primary: [merged], related: [atEnd, otherType], missingAtLimit: false,
    })
    expect(match({ ...clue, data: { ...pattern, event_ids: [4], event_count: 1 } },
      [primaryInScope, merged], {}, { patternEventTypes: new Set(['HostEvent']) })).toEqual({
      primary: [primaryInScope], related: [merged], missingAtLimit: false,
    })
  })

  it('まとまりは、メンバーごとの ID の行と、メンバーの対象と期間の行を合わせて返す（Issue #573 の PR D）', () => {
    const base = { ...TARGET, pattern_id: 'pdl', title: 'PDL', description: 'PDL', level: 'critical', first_utc: START, last_utc: END }
    const first = timelineDetectedPatternSchema.parse({ ...base, event_count: 1, event_ids: [2] })
    const second = timelineDetectedPatternSchema.parse({ ...base, entity_moid: 'host-2', event_count: 1, event_ids: [3] })
    const group = timelineDetectedPatternGroupSchema.parse({
      group_id: 'g', pattern_id: 'pdl', title: 'PDL', description: 'PDL', level: 'critical', vcenter_id: VC,
      scope: { kind: 'device', device_id: 'naa.1' }, host_count: 2, first_utc: START, last_utc: END, event_count: 2,
      members: [first, second], members_total: 2,
    })
    const own = row('event:2', { count: 1 })
    const otherMember = row('event:3', { ...otherTarget, count: 1 })
    const sameHostInPeriod = row('event:6', { timestamp_utc: END, end_utc: null, count: 1 })
    const secondHostInPeriod = row('event:7', { ...otherTarget, timestamp_utc: END, end_utc: null, count: 1 })
    const thirdHost = row('event:8', { ref: { entity_moid: 'host-3', event_type: 'HostEvent' } })
    const clue = { kind: 'patternGroup', data: group } as const
    expect(match(clue, [own, otherMember, sameHostInPeriod, secondHostInPeriod, thirdHost, row('event:9', later)])).toEqual({
      primary: [own, otherMember], related: [sameHostInPeriod, secondHostInPeriod], missingAtLimit: false,
    })
    expect(match(clue, [thirdHost], { truncated: true })).toEqual({ primary: [], related: [], missingAtLimit: true })
    // 一覧が上限で切れ、片方のホストの行だけが残っているときも、強調が全ホストに届かないことを知らせる
    // （PR #633 の Codex の指摘）。
    expect(match(clue, [own], { truncated: true })).toEqual({ primary: [own], related: [], missingAtLimit: true })
    expect(match(clue, [own, otherMember], { truncated: true }).missingAtLimit).toBe(false)
  })

  it('構成変更は ID または同じ変更の種類・対象・時間帯でまとめたイベントを返す', () => {
    const merged = row('event:1', { config_change_kind: CHANGE.kind })
    const exact = row('event:4', otherTarget)
    const clue = { kind: 'change', data: CHANGE } as const
    expect(match(clue, [
      merged, exact,
      row('event:7', { ...otherCenter, config_change_kind: CHANGE.kind }),
      row('event:8', { ...otherTarget, config_change_kind: CHANGE.kind }),
      row('event:9', { ...later, config_change_kind: CHANGE.kind }),
      row('event:10', { config_change_kind: 'storage' }),
      row('metric:11', { kind: 'metric', config_change_kind: CHANGE.kind }),
    ], { config_change_items_truncated: true })).toEqual({
      primary: [merged, exact], related: [], missingAtLimit: false,
    })
    expect(match(clue, [], { config_change_items_truncated: true }).missingAtLimit).toBe(true)
  })

  it('影響の大きい対象は種別と時刻を問わず vCenter と moid、moid が無ければ対象名で当てる', () => {
    const data = { ...TARGET, item_count: 3, first_seen_utc: START }
    const event = row('event:1', { entity_name: '旧名' })
    const log = row('log:1', { ...later, kind: 'log', ref: {} })
    const metric = row('metric:1', { ...later, kind: 'metric' })
    const items = [event, log, metric, row('event:8', otherTarget), row('event:7', otherCenter)]
    expect(match({ kind: 'target', data }, items).primary).toEqual([event, metric])
    expect(match({ kind: 'target', data: { ...data, entity_moid: null } }, items).primary).toEqual([log])
    expect(match({ kind: 'target', data }, [items[4]], { truncated: true }).missingAtLimit).toBe(true)
  })

  it('影響の大きい対象は名前が一意なときにだけ moid の無い行を合算する', () => {
    const data = { ...TARGET, item_count: 4, first_seen_utc: START }
    const oldName = row('event:1', { entity_name: 'ESX-OLD' })
    const byName = row('log:1', { kind: 'log', entity_name: 'esx-old', ref: {} })
    const byCardName = row('log:2', { kind: 'log', entity_name: 'ESX01', ref: {} })
    const otherVC = row('log:3', { ...otherCenter, kind: 'log', entity_name: 'ESX01', ref: {} })
    const ambiguous = row('event:2', { entity_name: 'Esx-Old', ref: { entity_moid: 'host-2' } })
    const clue = { kind: 'target', data } as const
    expect(match(clue, [oldName, byName, byCardName, otherVC]).primary).toEqual([oldName, byName, byCardName])
    expect(match(clue, [oldName, byName, ambiguous]).primary).toEqual([oldName])
    expect(match({ kind: 'target', data: { ...data, entity_moid: null, entity_name: 'ESX-OLD' } },
      [oldName, byName, ambiguous]).primary).toEqual([byName])
    expect(match(clue, [oldName, byName], { highlights: {
      top_entities: [{ ...data, entity_moid: null, entity_name: 'esx-old' }],
    } }).primary).toEqual([oldName])
  })

  it('アラームの初出種別は vCenter・対象・窓を絞り、最初の兆候と構成変更の ID にも同じ制約を使う', () => {
    const alarm = { ...TARGET, from_utc: START, to_utc: END }
    const valid = row('event:1')
    const legacy = row('event:2', { entity_name: 'ESX01', ref: { event_type: 'HostEvent' } })
    const wrongName = row('event:3', { entity_name: 'esx02', ref: { event_type: 'HostEvent' } })
    const wrongMoid = row('event:4', otherTarget)
    const wrongVC = row('event:5', otherCenter)
    const outside = row('event:6', { timestamp_utc: END, end_utc: null })
    const items = [valid, legacy, wrongName, wrongMoid, wrongVC, outside]
    const firstSeen = { event_type: 'HostEvent', count: 3, first_seen_utc: START, max_score: 50 }
    expect(match({ kind: 'newEvent', data: firstSeen }, items, {}, { alarm }).primary).toEqual([valid, legacy])
    expect(match({ kind: 'newEvent', data: firstSeen }, items, {}, { alarm: { ...alarm, entity_moid: '' } }).primary)
      .toEqual([valid, legacy, wrongMoid])
    const signal = { ...wrongMoid, timestamp_utc: START }
    expect(match({ kind: 'signal', data: signal }, items, {}, { alarm }).primary).toEqual([])
    expect(match({ kind: 'change', data: { ...CHANGE, event_ids: [1, 4, 5, 6] } }, items, {}, { alarm }).primary).toEqual([valid])
  })
  it('初出イベント種別は vCenter と時刻を問わず同じイベント種別の行を返す', () => {
    const event = row('event:1')
    const elsewhere = row('event:2', { ...later, ...otherCenter })
    const clue = { kind: 'newEvent', data: { event_type: 'HostEvent', count: 3, first_seen_utc: START, max_score: 50 } } as const
    expect(match(clue, [
      event, elsewhere, row('alert:1', { kind: 'alert' }), row('event:3', { ref: { event_type: 'OtherEvent' } }),
    ]).primary).toEqual([event, elsewhere])
    expect(match(clue, [], { truncated: true }).missingAtLimit).toBe(true)
  })

  it('平常より多いイベント種別は vCenter とイベント種別が同じ 1 時間の行を返す', () => {
    const data = { vcenter_id: VC, event_type: 'HostEvent', hour_start_utc: START, count: 3, band: BAND }
    const overlap = row('event:1')
    const outside = row('event:2', { timestamp_utc: END, end_utc: null })
    const items = [overlap, outside, row('event:3', otherCenter), row('log:1', { kind: 'log' }),
      row('event:5', { ref: { event_type: 'OtherEvent' } })]
    expect(match({ kind: 'unusualEvent', data }, items).primary).toEqual([overlap])
    expect(match({ kind: 'unusualEvent', data: { ...data, hour_start_utc: null } }, items).primary).toEqual([overlap, outside])
  })

  it('平常から外れた指標は vCenter・moid・メトリクスのキーが同じ行を返す', () => {
    const data = { ...TARGET, metric_key: 'cpu', hour_start_utc: START, value: 10, direction: 'high' as const, band: BAND }
    const metric = row('metric:1', { ...later, kind: 'metric', ref: { entity_moid: 'host-1', metric_key: 'cpu' } })
    expect(match({ kind: 'unusualMetric', data }, [
      metric, { ...metric, id: 'metric:2', ...otherCenter }, { ...metric, id: 'metric:3', ref: { ...metric.ref, metric_key: 'memory' } },
      { ...metric, id: 'metric:4', ref: { ...metric.ref, entity_moid: 'host-2' } }, { ...metric, id: 'event:1', kind: 'event' },
    ]).primary).toEqual([metric])
  })

  it('エラーログが多いホストは vCenter とホスト名が同じ 1 時間のログ行を返す', () => {
    const data = { vcenter_id: VC, host: 'esx01', hour_start_utc: START, error_count: 3, band: BAND }
    const overlap = row('log:1', { kind: 'log' })
    const outside = row('log:2', { ...later, kind: 'log' })
    const items = [overlap, outside, row('log:3', { ...otherCenter, kind: 'log' }),
      row('log:4', { entity_name: 'esx02', kind: 'log' }), row('event:1')]
    expect(match({ kind: 'unusualLog', data }, items).primary).toEqual([overlap])
    expect(match({ kind: 'unusualLog', data: { ...data, hour_start_utc: null } }, items).primary).toEqual([overlap, outside])
  })

  it('エラーログが多いホストは、対象名がホストの表記と違う行も log_host で選ぶ（Issue #569）', () => {
    const data = { vcenter_id: VC, host: '10.0.0.5', hour_start_utc: START, error_count: 3, band: BAND }
    const ref = { log_host: '10.0.0.5', log_kind: 'vmkernel' }
    const renamed = row('log:1', { kind: 'log', entity_name: 'esx01', ref: { ...ref, entity_moid: 'host-1' } })
    const saved = row('log:2', { kind: 'log', entity_name: '10.0.0.5', ref: {} })
    const otherHost = row('log:3', { kind: 'log', entity_name: '10.0.0.5', ref: { ...ref, log_host: '10.0.0.6' } })
    expect(match({ kind: 'unusualLog', data }, [renamed, saved, otherHost]).primary).toEqual([renamed, saved])
  })

  it('ログの最初の兆候は、押した後にホストの対応が付いて対象が変わった行にも当てる（Issue #569）', () => {
    const ref = { log_host: '10.0.0.5', log_kind: 'vmkernel' }
    const log = (id: string, overrides: Parameters<typeof row>[1] = {}) =>
      row(id, { kind: 'log', title: '10.0.0.5 vmkernel', entity_name: '10.0.0.5', ref, ...overrides })
    const linked = log('log:1', { entity_name: 'esx01', ref: { ...ref, entity_moid: 'host-1' } })
    const items = [linked, log('log:2', { title: '10.0.0.6 vmkernel' }), log('log:3', otherCenter)]
    expect(match({ kind: 'signal', data: log('log:9') }, items).primary).toEqual([linked])
    expect(match({ kind: 'signal', data: { ...linked, id: 'log:9' } }, [log('log:1')]).primary).toEqual([log('log:1')])
  })

  it('一覧の上限で行が落ちた兆候と、期間外や上限に達していないときの不一致を区別する', () => {
    const clue = { kind: 'signal', data: row('event:2', { timestamp_utc: START }) } as const
    expect(match(clue, [], { truncated: true }).missingAtLimit).toBe(true)
    expect(match(clue, []).missingAtLimit).toBe(false)
    expect(match({ ...clue, data: { ...clue.data, timestamp_utc: '2026-03-21T23:00:00Z' } }, [], { truncated: true })
      .missingAtLimit).toBe(false)
  })

  it('初めて警告以上で出たログの型は一覧のログ行に当てない', () => {
    const data = timelineNewLogPatternSchema.parse(NEW_LOG_PATTERN_EXAMPLE)
    expect(match({ kind: 'newLog', data }, [row('log:1', { kind: 'log' })], { truncated: true })).toEqual({
      primary: [], related: [], missingAtLimit: false,
    })
  })
})

describe('matchHighlight', () => {
  const listing = (items: TimelineViewItem[]) => ({
    items, from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T03:00:00Z',
    truncated: false, config_change_items_truncated: false,
  })
  const ids = (rows: readonly TimelineViewItem[]) => rows.map(({ id }) => id)
  const marker = (overrides: Partial<Extract<HighlightRule, { kind: 'marker' }>> = {}): HighlightRule => ({
    kind: 'marker', lane: 'event', fromUtc: '2026-03-22T00:10:00Z', toUtc: '2026-03-22T00:20:00Z',
    scope: {}, pressed: [], ...overrides,
  })
  const PERIOD = { fromUtc: '2026-03-22T00:00:00Z', toUtc: '2026-03-22T03:00:00Z' }

  it('マーカーの当て方は、同じ一覧では印が持つ行とちょうど同じ行に当たる', () => {
    const buckets = ['00:00', '00:10', '00:20'].map((time) => ({
      bucket_start_utc: `2026-03-22T${time}:00Z`, event_total: 0, event_notable: 0, alert: 0, metric_breach: 0, log_error: 0,
    }))
    // まとめていない行は end_utc を持たない（実際の一覧と同じ）。
    const at = (id: string, timestamp_utc: string, overrides: Partial<TimelineViewItem> = {}) =>
      row(id, { timestamp_utc, end_utc: null, ...overrides })
    const items = [
      // event:1 と event:5 は同じまとめ方の鍵の別のまとまり（間に別の行があり、区間は重ならない）。
      at('event:1', '2026-03-22T00:00:00Z'),
      at('event:2', '2026-03-22T00:09:59Z', { level: 'error' }),
      // 情報の行は印にしないが、構成変更なら印にする
      at('event:3', '2026-03-22T00:05:00Z', { level: 'info' }),
      at('event:4', '2026-03-22T00:06:00Z', { level: 'info', config_change_kind: 'vm_reconfigure' }),
      // 前のバケットから続くまとめた行（始まりで印に載る）
      at('event:5', '2026-03-22T00:10:00Z', { end_utc: '2026-03-22T00:22:00Z' }),
      at('alert:1', '2026-03-22T00:12:00Z', { kind: 'alert', level: 'critical' }),
      at('metric:1', '2026-03-22T00:12:00Z', { kind: 'metric', level: 'critical' }),
      at('log:1', '2026-03-22T00:24:00Z', { kind: 'log', level: 'error' }),
      // 同じ鍵の別のまとまり（印の範囲の後）
      at('event:7', '2026-03-22T00:23:00Z'),
      // 期間の終わり以降は印にしない
      at('event:6', '2026-03-22T00:25:00Z'),
    ]
    const toUtc = '2026-03-22T00:25:00Z'
    const lanes = buildItemMarkers(items, buckets, 600, toUtc)
    expect(lanes.flatMap(({ markers }) => markers)).toHaveLength(6)
    for (const { kind, markers } of lanes) {
      for (const { bucketIndex, bucketCount, itemIds } of markers) {
        const from = Date.parse(buckets[bucketIndex].bucket_start_utc)
        const to = new Date(Math.min(from + bucketCount * 600_000, Date.parse(toUtc))).toISOString()
        const pressed = items.filter(({ id }) => itemIds.includes(id)).flatMap((item) => {
          const key = timelineMergeKey(item)
          return key ? [{ id: item.id, fromUtc: item.timestamp_utc, toUtc: item.end_utc ?? item.timestamp_utc, key }] : []
        })
        const rule = marker({ lane: kind, fromUtc: new Date(from).toISOString(), toUtc: to, pressed })
        expect(ids(matchHighlight({ ids: new Set(), rule }, listing(items))).sort()).toEqual([...itemIds].sort())
      }
    }
  })

  it('マーカーの強調は、まとめた行の ID が期間で変わってもレーンと時刻の範囲で当たり、ID の行も残す', () => {
    // 1200 秒のバケットで押した。拡大して 300 秒になると行が分かれ、戻すと別の ID の行になる。
    const description = { ids: new Set(['event:11']), rule: marker() }
    const split = [
      row('event:11', { timestamp_utc: '2026-03-22T00:11:00Z', end_utc: null }),
      row('event:12', { timestamp_utc: '2026-03-22T00:15:00Z', end_utc: null }),
      row('event:13', { timestamp_utc: '2026-03-22T00:20:00Z', end_utc: null }),
      row('alert:1', { kind: 'alert', timestamp_utc: '2026-03-22T00:12:00Z' }),
    ]
    expect(ids(matchHighlight(description, listing(split, 300)))).toEqual(['event:11', 'event:12'])
    const regrouped = [row('event:10', { timestamp_utc: '2026-03-22T00:14:00Z', end_utc: '2026-03-22T00:18:00Z' })]
    expect(ids(matchHighlight(description, listing(regrouped, 1200)))).toEqual(['event:10'])
    // 当て方から外れた行でも、ID が同じなら当てる（並びは渡した一覧のまま）。
    const moved = [row('event:9', { level: 'info' }), row('event:11', { timestamp_utc: '2026-03-22T00:30:00Z', level: 'info' })]
    expect(ids(matchHighlight(description, listing(moved), { items: [...moved].reverse() }))).toEqual(['event:11'])
    expect(matchHighlight(description, listing([row('event:99', { timestamp_utc: '2026-03-22T00:40:00Z' })]))).toEqual([])
  })

  it('拡大して押した印は、戻したときに範囲の前から始まり押した行を含むまとめた行に当たる', () => {
    // 拡大中に 00:10〜00:15 の印を押した。押した行は 00:12 の単独のイベント。
    const pressedRow = row('event:12', { timestamp_utc: '2026-03-22T00:12:00Z', end_utc: null })
    const rule = marker({
      toUtc: '2026-03-22T00:15:00Z',
      pressed: [{ id: pressedRow.id, fromUtc: pressedRow.timestamp_utc, toUtc: pressedRow.timestamp_utc, key: timelineMergeKey(pressedRow)! }],
    })
    const description = { ids: new Set(['event:12']), rule }
    // 戻した一覧では、00:05 から 00:14 までが 1 行にまとまり、先頭の ID が違う。
    const merged = row('event:7', { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:14:00Z' })
    // 押した行の前で終わる同じ鍵のまとまりと、範囲にまたがるだけの別の鍵のまとまりには当てない。
    const before = row('event:6', { timestamp_utc: '2026-03-22T00:01:00Z', end_utc: '2026-03-22T00:09:00Z' })
    const across = row('event:8', { timestamp_utc: '2026-03-22T00:04:00Z', end_utc: '2026-03-22T00:30:00Z', ref: { entity_moid: 'host-1', event_type: 'Other' } })
    expect(ids(matchHighlight(description, listing([before, across, merged])))).toEqual(['event:7'])
  })

  it('種別を外して前の行とまとまった行に、押した行の区間とまとめ方の鍵で当たる', () => {
    // 押したときの一覧: 同じ鍵の 2 つのイベントの間にログの行があり、別の行だった。00:10〜00:20 の印で後ろの行を押した。
    const pressedRow = row('event:2', { timestamp_utc: '2026-03-22T00:12:00Z', end_utc: null, count: 1 })
    const atPress = [
      row('event:1', { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: null, count: 1 }),
      row('log:1', { kind: 'log', timestamp_utc: '2026-03-22T00:08:00Z', end_utc: null, title: 'esx01 hostd' }),
      pressedRow,
    ]
    const rule = marker({ pressed: pressedRows(atPress, ['event:2']) })
    expect(rule.kind === 'marker' && rule.pressed[0].previous).toEqual({ id: 'event:1', count: 1 })
    const description = { ids: new Set(['event:2']), rule }
    // ログを外して読み直すと（幅は同じ）、前のイベントの ID の 1 行にまとまる（件数が増える）。始まりは印の範囲の前で、
    // 終わりは押した行の時刻（始まりの端で接する）。
    const merged = row('event:1', { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:12:00Z', count: 2 })
    // 同じ鍵でも別のまとまり（区間が重ならない）と、区間に重なる別の鍵の行には当てない。
    const laterGroup = row('event:9', { timestamp_utc: '2026-03-22T00:30:00Z', end_utc: '2026-03-22T00:35:00Z' })
    const otherType = row('event:3', { timestamp_utc: '2026-03-22T00:06:00Z', end_utc: null, ref: { entity_moid: 'host-1', event_type: 'Other' } })
    expect(ids(matchHighlight(description, listing([merged, otherType, laterGroup])))).toEqual(['event:1'])
  })

  it('同じ鍵の別のまとまりが同時刻で接していても、元の一覧では印の行だけに当たる', () => {
    const buckets = ['00:00', '00:10'].map((time) => ({
      bucket_start_utc: `2026-03-22T${time}:00Z`, event_total: 0, event_notable: 0, alert: 0, metric_breach: 0, log_error: 0,
    }))
    // 同じ鍵のイベントが 00:09:59〜00:10:00 の 1 行にまとまり、そのあとに別種のイベントと同じ鍵のイベントが 00:10:00 に並ぶ。
    const earlier = row('event:1', { timestamp_utc: '2026-03-22T00:09:59Z', end_utc: '2026-03-22T00:10:00Z' })
    const otherType = row('event:3', { timestamp_utc: '2026-03-22T00:10:00Z', end_utc: null, ref: { entity_moid: 'host-1', event_type: 'Other' } })
    const sameKey = row('event:4', { timestamp_utc: '2026-03-22T00:10:00Z', end_utc: null })
    const items = [earlier, otherType, sameKey]
    const [lane] = buildItemMarkers(items, buckets, 600, '2026-03-22T00:20:00Z')
    const marker10 = lane.markers.find(({ bucketIndex }) => bucketIndex === 1)!
    expect(marker10.itemIds).toEqual(['event:3', 'event:4'])
    const pressed = items.filter(({ id }) => marker10.itemIds.includes(id)).map((item) => ({
      id: item.id, fromUtc: item.timestamp_utc, toUtc: item.end_utc ?? item.timestamp_utc, key: timelineMergeKey(item)!,
    }))
    const rule = marker({ pressed })
    expect(ids(matchHighlight({ ids: new Set(marker10.itemIds), rule }, listing(items)))).toEqual(['event:3', 'event:4'])
  })

  it('拡大したあと、押した行の終わりちょうどに始まる同じ鍵の別のまとまりには当てず、分かれた最後の項目には当てる', () => {
    // 1200 秒の幅で 00:00〜00:20 の印を押した。押した event:1 は 00:15〜00:28 のまとまり。
    const pressedRow = row('event:1', { timestamp_utc: '2026-03-22T00:15:00Z', end_utc: '2026-03-22T00:28:00Z' })
    const rule = marker({
      fromUtc: '2026-03-22T00:00:00Z',
      pressed: [{ id: pressedRow.id, fromUtc: pressedRow.timestamp_utc, toUtc: pressedRow.end_utc!, key: timelineMergeKey(pressedRow)! }],
    })
    const description = { ids: new Set(['event:1']), rule }
    // 00:28 に別種の event:3 と、同じ鍵の event:4 が並ぶ（別のまとまり）。300 秒の幅に拡大する。
    const head = row('event:1', { timestamp_utc: '2026-03-22T00:15:00Z', end_utc: '2026-03-22T00:20:00Z' })
    const otherType = row('event:3', { timestamp_utc: '2026-03-22T00:28:00Z', end_utc: null, ref: { entity_moid: 'host-1', event_type: 'Other' } })
    const separate = row('event:4', { timestamp_utc: '2026-03-22T00:28:00Z', end_utc: null })
    expect(ids(matchHighlight(description, listing([head, otherType, separate])))).toEqual(['event:1'])
    // 拡大で分かれ、押した行の最後の項目が 00:28 の単独の行になったときは、その行に当てる。
    const last = row('event:2', { timestamp_utc: '2026-03-22T00:28:00Z', end_utc: null })
    expect(ids(matchHighlight(description, listing([head, last, otherType, separate])))).toEqual(['event:1', 'event:2'])
  })

  it('印の範囲の始まりちょうどで終わる範囲の前のまとまりには、押した行を含むときだけ当てる', () => {
    // 00:10〜00:20 の印を押した。押した行は 00:10 の単独のイベントで、前に同じ鍵の event:1（00:05〜00:08、2 件）があった。
    const pressedRow = row('event:2', { timestamp_utc: '2026-03-22T00:10:00Z', end_utc: null, count: 1 })
    const pressed = pressedRows([
      row('event:1', { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:08:00Z', count: 2 }),
      row('event:7', { timestamp_utc: '2026-03-22T00:09:00Z', end_utc: null, level: 'info', ref: { entity_moid: 'host-1', event_type: 'Other' } }),
      pressedRow,
    ], ['event:2'])
    // 読み直すと、event:1 が押した行を吸収して 00:05〜00:10 の 3 件になる。
    const before = row('event:1', { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:10:00Z', count: 3 })
    // 押した行が一覧に残っていれば、00:10 で終わる前のまとまりは別の出来事。
    const otherType = row('event:5', { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:10:00Z', ref: { entity_moid: 'host-1', event_type: 'Other' } })
    expect(ids(matchHighlight({ ids: new Set(['event:2']), rule: marker({ pressed }) }, listing([otherType, pressedRow]))))
      .toEqual(['event:2'])
    // 同じ鍵の前のまとまりが押した行の始まりちょうどで終わっていても（間に別の行が挟まる）、押した行が残っていれば当てない。
    // 間の行は情報のレベルで、印のレーンには載らない。
    const breaker = row('event:6', { timestamp_utc: '2026-03-22T00:10:00Z', end_utc: null, level: 'info', ref: { entity_moid: 'host-1', event_type: 'Other' } })
    expect(ids(matchHighlight({ ids: new Set(['event:2']), rule: marker({ pressed }) }, listing([before, breaker, pressedRow]))))
      .toEqual(['event:2'])
    // 押した行が前のまとまりに入って消えたときは、そのまとまりに当てる。
    expect(ids(matchHighlight({ ids: new Set(['event:2']), rule: marker({ pressed }) }, listing([before]))))
      .toEqual(['event:1'])
    // 押した行と関係のない、範囲の始まりちょうどで終わるまとまりには当てない。
    expect(matchHighlight({ ids: new Set(['event:2']), rule: marker({ pressed }) }, listing([otherType]))).toEqual([])
  })

  it('種別を足して押した行が ID を残したまま分かれても（期間の長さは同じ）、後半に当たる', () => {
    // イベントだけの一覧で、00:15・00:20・00:28 の event:1 のまとまりを、00:00〜00:20 の印から押した。
    const pressedRow = row('event:1', { timestamp_utc: '2026-03-22T00:15:00Z', end_utc: '2026-03-22T00:28:00Z', count: 3 })
    const rule = marker({
      fromUtc: '2026-03-22T00:00:00Z',
      pressed: [{ id: pressedRow.id, fromUtc: pressedRow.timestamp_utc, toUtc: pressedRow.end_utc!, key: timelineMergeKey(pressedRow)! }],
    })
    // 00:22 のログを表示対象に足すと、まとまりは 00:15〜00:20 の event:1 と、00:28 の行に分かれる。
    const head = row('event:1', { timestamp_utc: '2026-03-22T00:15:00Z', end_utc: '2026-03-22T00:20:00Z', count: 2 })
    const log = row('log:1', { kind: 'log', timestamp_utc: '2026-03-22T00:22:00Z', end_utc: null, level: 'error', title: 'esx01 hostd' })
    const tail = row('event:3', { timestamp_utc: '2026-03-22T00:28:00Z', end_utc: null, count: 1 })
    expect(ids(matchHighlight({ ids: new Set(['event:1']), rule }, listing([head, log, tail])))).toEqual(['event:1', 'event:3'])
  })

  it('押した行が消えても、その時刻に鍵の違う行が挟まれば、始まりの端で接する前のまとまりには当てない', () => {
    // 鍵 A のまとまり event:1（00:05〜00:10）、鍵 B の event:3（00:10）、鍵 A の event:4（00:10）。全行 warning。
    const earlier = row('event:1', { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:10:00Z', score: 55 })
    const keyB = row('event:3', { timestamp_utc: '2026-03-22T00:10:00Z', end_utc: null, score: 55, ref: { entity_moid: 'host-1', event_type: 'Other' } })
    const keyA = row('event:4', { timestamp_utc: '2026-03-22T00:10:00Z', end_utc: null, score: 40 })
    // 00:10〜00:20 の印（event:3・event:4 を持つ）を押した。
    const pressed = [keyB, keyA].map((item) => ({
      id: item.id, fromUtc: item.timestamp_utc, toUtc: item.timestamp_utc, key: timelineMergeKey(item)!,
    }))
    const description = { ids: new Set(['event:3', 'event:4']), rule: marker({ pressed }) }
    expect(ids(matchHighlight(description, listing([earlier, keyB, keyA])))).toEqual(['event:3', 'event:4'])
    // 最小スコアを 50 に上げると event:4 は除かれる。event:3 が残るので、event:4 は前のまとまりにはまとまっていない。
    expect(ids(matchHighlight(description, listing([earlier, keyB])))).toEqual(['event:3'])
  })

  it('押した行と区切りが一緒に除かれても、件数の増えていない前のまとまりには始まりの端で当てない', () => {
    // 鍵 A の event:1（00:05〜00:10、スコア 55）、鍵 B の event:3（00:10、スコア 40）、鍵 A の event:4（00:10、スコア 40）。全行 warning。
    const earlier = row('event:1', { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:10:00Z', score: 55, count: 2 })
    const keyB = row('event:3', { timestamp_utc: '2026-03-22T00:10:00Z', end_utc: null, score: 40, count: 1, ref: { entity_moid: 'host-1', event_type: 'Other' } })
    const keyA = row('event:4', { timestamp_utc: '2026-03-22T00:10:00Z', end_utc: null, score: 40, count: 1 })
    // 00:10〜00:20 の印（event:3・event:4）を押した。
    const rule = marker({ pressed: pressedRows([earlier, keyB, keyA], ['event:3', 'event:4']) })
    const description = { ids: new Set(['event:3', 'event:4']), rule }
    // 最小スコアを 50 に上げると event:1 だけが残る。押した ID も区切りも消えるが、event:1 は押した行を吸収していない。
    expect(matchHighlight(description, listing([earlier]))).toEqual([])
  })

  it('始まりの端で接する前の行には、押したときの直前の同じ鍵の行で、件数が増えたときだけ当てる', () => {
    const pressedRow = row('event:4', { timestamp_utc: '2026-03-22T00:10:00Z', end_utc: null, count: 1 })
    const atPress = [row('event:1', { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:07:00Z', count: 2 }), pressedRow]
    const rule = marker({ pressed: pressedRows(atPress, ['event:4']) })
    const description = { ids: new Set(['event:4']), rule }
    const grown = (id: string, count: number) => row(id, { timestamp_utc: '2026-03-22T00:05:00Z', end_utc: '2026-03-22T00:10:00Z', count })
    // 件数が増えた同じ行（押した行を吸収した）には当てる。
    expect(ids(matchHighlight(description, listing([grown('event:1', 3)])))).toEqual(['event:1'])
    // 件数が同じなら、押した行は吸収されていない。
    expect(matchHighlight(description, listing([grown('event:1', 2)]))).toEqual([])
    // 押したときの直前の行と違う行には当てない（見分けられない）。
    expect(matchHighlight(description, listing([grown('event:0', 5)]))).toEqual([])
    // 押したときに前の同じ鍵の行が無ければ、記録が無いので当てない。
    const alone = marker({ pressed: pressedRows([pressedRow], ['event:4']) })
    expect(matchHighlight({ ids: new Set(['event:4']), rule: alone }, listing([grown('event:1', 3)]))).toEqual([])
  })

  it('広い期間で押したまとめた行の後半は、拡大して分かれても、同じまとめ方の鍵の行にだけ当たる', () => {
    // 1200 秒で 00:00〜00:20 の印を押した。押した行は 00:15 から 00:28 まで続く。
    const pressedRow = row('event:1', { timestamp_utc: '2026-03-22T00:15:00Z', end_utc: '2026-03-22T00:28:00Z' })
    const rule = marker({
      fromUtc: '2026-03-22T00:00:00Z',
      pressed: [{ id: pressedRow.id, fromUtc: pressedRow.timestamp_utc, toUtc: pressedRow.end_utc!, key: timelineMergeKey(pressedRow)! }],
    })
    const description = { ids: new Set(['event:1']), rule }
    const later = row('event:3', { timestamp_utc: '2026-03-22T00:24:00Z', end_utc: '2026-03-22T00:28:00Z' })
    const outside = row('event:4', { timestamp_utc: '2026-03-22T00:29:00Z', end_utc: null })
    // 押した行の区間の中でも、別の種類・別の対象・別のレベルの行はまとめた行の一部ではない。
    const otherType = row('event:5', { timestamp_utc: '2026-03-22T00:25:00Z', end_utc: null, ref: { entity_moid: 'host-1', event_type: 'Other' } })
    const otherTarget = row('event:6', { timestamp_utc: '2026-03-22T00:25:00Z', end_utc: null, entity_name: 'esx02', ref: { entity_moid: 'host-2', event_type: 'HostEvent' } })
    const otherLevel = row('event:7', { timestamp_utc: '2026-03-22T00:26:00Z', end_utc: null, level: 'error' })
    expect(ids(matchHighlight(description, listing([later, outside, otherType, otherTarget, otherLevel])))).toEqual(['event:3'])
  })

  it('長くまとまった行を含む印を押してから、その途中を拡大しても、レーンの行をすべては強調しない', () => {
    // 24 時間の期間（3600 秒のバケット）で 00:00〜01:00 の印を押した。押した行は 00:00 から 12:00 までまとまっている。
    const longRow = row('event:1', { timestamp_utc: '2026-03-22T00:00:00Z', end_utc: '2026-03-22T12:00:00Z' })
    const rule = marker({
      fromUtc: '2026-03-22T00:00:00Z', toUtc: '2026-03-22T01:00:00Z',
      pressed: [{ id: longRow.id, fromUtc: longRow.timestamp_utc, toUtc: longRow.end_utc!, key: timelineMergeKey(longRow)! }],
    })
    // 06:00〜07:00 に拡大すると、まとめた行は分かれ、同じレーンに別の種類・対象の行も並ぶ。
    const part = row('event:40', { timestamp_utc: '2026-03-22T06:10:00Z', end_utc: '2026-03-22T06:20:00Z' })
    const others = [
      row('event:41', { timestamp_utc: '2026-03-22T06:15:00Z', end_utc: null, ref: { entity_moid: 'host-1', event_type: 'Other' } }),
      row('event:42', { timestamp_utc: '2026-03-22T06:30:00Z', end_utc: null, vcenter_id: 'vc-b' }),
      row('event:43', { timestamp_utc: '2026-03-22T06:40:00Z', end_utc: null, entity_name: 'esx02', ref: { entity_moid: 'host-2', event_type: 'HostEvent' } }),
    ]
    expect(ids(matchHighlight({ ids: new Set(['event:1']), rule }, listing([part, ...others])))).toEqual(['event:40'])
  })

  it('まとめ方の鍵は、イベントは種別・対象・vCenter・moid・レベル、ログは vCenter・ホストとログの種類・レベルで、ほかの行はまとめない', () => {
    const event = row('event:1')
    expect(timelineMergeKey(event)).toBe(timelineMergeKey(row('event:2', { title: '別の表示名', count: 5 })))
    for (const changed of [
      { ref: { entity_moid: 'host-1', event_type: 'Other' } }, { entity_name: 'esx02' }, { vcenter_id: 'vc-b' },
      { ref: { entity_moid: 'host-2', event_type: 'HostEvent' } }, { level: 'error' as const },
    ]) {
      expect(timelineMergeKey(row('event:3', changed))).not.toBe(timelineMergeKey(event))
    }
    // vCenter の無いイベントは moid をまとめる鍵に使わない（バックエンドと同じ）。
    expect(timelineMergeKey(row('event:4', { vcenter_id: null }))).toBe(timelineMergeKey(row('event:5', { vcenter_id: null, ref: { event_type: 'HostEvent' } })))
    const log = row('log:1', { kind: 'log', title: 'esx01 hostd' })
    expect(timelineMergeKey(log)).not.toBe(timelineMergeKey(row('log:2', { kind: 'log', title: 'esx01 vpxa' })))
    expect(timelineMergeKey(row('alert:1', { kind: 'alert' }))).toBeNull()
    expect(timelineMergeKey(row('metric:1', { kind: 'metric' }))).toBeNull()
  })

  it('マーカーの強調は、押したときの vCenter・対象の指定だけを照合で要求する', () => {
    const vm = (id: string, overrides: Partial<TimelineViewItem>) => row(id, { timestamp_utc: '2026-03-22T00:12:00Z', end_utc: null, ...overrides })
    const items = [
      vm('event:1', {}),
      vm('event:2', { ref: { entity_moid: 'host-2', event_type: 'HostEvent' }, entity_name: 'esx02' }),
      vm('event:3', { vcenter_id: 'vc-b' }),
      // moid の無い行は名前で照合する
      vm('event:4', { ref: { event_type: 'HostEvent' }, entity_name: 'ESX01' }),
      vm('event:5', { ref: { event_type: 'HostEvent' }, entity_name: 'esx02' }),
      // moid で絞ったときの名前の照合は完全一致（大文字・小文字は区別しない）。名前だけのときは部分一致。
      vm('event:6', { ref: { event_type: 'HostEvent' }, entity_name: 'esx01-b' }),
    ]
    const match = (scope: HighlightScope) => ids(matchHighlight({ ids: new Set(), rule: marker({ scope }) }, listing(items)))
    expect(match({})).toEqual(['event:1', 'event:2', 'event:3', 'event:4', 'event:5', 'event:6'])
    expect(match({ vcenterId: VC })).toEqual(['event:1', 'event:2', 'event:4', 'event:5', 'event:6'])
    expect(match({ vcenterId: VC, entityMoid: 'host-1', entity: 'esx01' })).toEqual(['event:1', 'event:4'])
    expect(match({ entity: 'esx0' })).toEqual(['event:1', 'event:2', 'event:3', 'event:4', 'event:5', 'event:6'])
    expect(match({ entity: 'esx01' })).toEqual(['event:1', 'event:3', 'event:4', 'event:6'])
    expect(match({ entity: 'esx02' })).toEqual(['event:2', 'event:5'])
  })

  it('vCenter で絞って押しても、vCenter にまたがる event_score のアラートは条件を満たす', () => {
    const alert = (id: string, overrides: Partial<TimelineViewItem>) => row(id, {
      kind: 'alert', timestamp_utc: '2026-03-22T00:12:00Z', end_utc: null, vcenter_id: null, entity_name: null, ...overrides,
    })
    const items = [
      alert('alert:1', { ref: { alert_rule_type: 'event_score', event_type: 'HostEvent' } }),
      alert('alert:2', { vcenter_id: 'vc-b', ref: { alert_rule_type: 'metric_threshold', entity_moid: 'host-1' } }),
      alert('alert:3', { ref: { alert_rule_type: 'metric_threshold' } }),
      alert('alert:4', { vcenter_id: VC, ref: { alert_rule_type: 'metric_threshold', entity_moid: 'host-1' } }),
    ]
    const rule = marker({ lane: 'alert', scope: { vcenterId: VC } })
    expect(ids(matchHighlight({ ids: new Set(), rule }, listing(items)))).toEqual(['alert:1', 'alert:4'])
  })

  it('対象を列に持つ event_score のアラート（Issue #576）は、vCenter と moid の絞り込みに従う', () => {
    const alert = (id: string, vcenterId: string | null, moid?: string) => row(id, {
      kind: 'alert', timestamp_utc: '2026-03-22T00:12:00Z', end_utc: null, vcenter_id: vcenterId, entity_name: null,
      ref: { alert_rule_type: 'event_score', event_type: 'HostEvent', entity_moid: moid ?? null },
    })
    const items = [
      alert('alert:1', VC, 'host-1'), alert('alert:2', VC, 'host-2'), alert('alert:3', 'vc-b', 'host-1'),
      alert('alert:4', VC), alert('alert:5', null),
    ]
    const match = (scope: HighlightScope) => ids(matchHighlight({ ids: new Set(), rule: marker({ lane: 'alert', scope }) }, listing(items)))
    // 種別だけの event_score（vcenter_id が null）だけが、別の vCenter で絞っても残る
    expect(match({ vcenterId: VC })).toEqual(['alert:1', 'alert:2', 'alert:4', 'alert:5'])
    expect(match({ vcenterId: VC, entityMoid: 'host-1' })).toEqual(['alert:1'])
  })

  it('対応を使わないログの行（log_link_unused）は、同名でも moid の対象に当てない（バックエンドと同じ。Issue #569）', () => {
    const log = (id: string, unused: boolean) => row(id, {
      kind: 'log', level: 'error', timestamp_utc: '2026-03-22T00:12:00Z', end_utc: null, entity_name: 'esx01',
      ref: { log_host: 'esx01', log_kind: 'vmkernel', log_link_unused: unused || null },
    })
    const named = row('event:2', { ref: { event_type: 'HostEvent' } })
    const items = [row('event:1'), named, log('log:1', true), log('log:2', false)]
    const target = { ...TARGET, vcenter_name: null, item_count: 1, first_seen_utc: START }
    const clue = (data: typeof target | (Omit<typeof target, 'entity_moid'> & { entity_moid: null }), rows = items) => clueRows(
      { kind: 'target', data },
      { ...listing(rows), highlights: { top_entities: [target, { ...target, entity_moid: null }] } },
    ).primary.map(({ id }) => id)
    // 名前だけの対象が並ぶのは、使わない対応の行を別に数えたから。ほかの同名の行は、今までどおり moid の対象に入る
    expect(clue(target)).toEqual(['event:1', 'event:2', 'log:2'])
    expect(clue({ ...target, entity_moid: null })).toEqual(['log:1'])
    const scoped = (scope: HighlightScope) => ids(matchHighlight({ ids: new Set(), rule: marker({ lane: 'log', scope }) }, listing(items)))
    expect(scoped({ vcenterId: VC, entityMoid: 'host-1', entity: 'esx01' })).toEqual(['log:2'])
    expect(scoped({ entity: 'esx01' })).toEqual(['log:1', 'log:2'])
    const alarm = { ...TARGET, from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T01:00:00Z' }
    const signal = (data: TimelineViewItem) => clueRows({ kind: 'signal', data }, listing([data]), { alarm }).primary.map(({ id }) => id)
    expect(signal(items[2])).toEqual([])
    expect(signal(items[3])).toEqual(['log:2'])
  })

  it('名前だけの絞り込みは、ログの行ではホストの表記に当てる（バックエンドと同じ。Issue #569）', () => {
    const log = (id: string, name: string, ref: Partial<TimelineViewItem['ref']>) => row(id, {
      kind: 'log', level: 'error', timestamp_utc: '2026-03-22T00:12:00Z', end_utc: null, entity_name: name, ref,
    })
    const items = [
      log('log:1', 'esx01', { entity_moid: 'host-1', log_host: '10.0.0.5', log_kind: 'vmkernel' }),
      log('log:2', '10.0.0.5', {}),
      log('log:3', '10.0.0.5', { log_host: '10.0.0.6', log_kind: 'vmkernel' }),
    ]
    const match = (scope: HighlightScope) => ids(matchHighlight({ ids: new Set(), rule: marker({ lane: 'log', scope }) }, listing(items)))
    expect(match({ entity: '10.0.0.5' })).toEqual(['log:1', 'log:2'])
    expect(match({ entity: 'esx01' })).toEqual([])
    expect(match({ vcenterId: VC, entityMoid: 'host-1', entity: 'esx01' })).toEqual(['log:1'])
  })

  it('クラスタの moid で絞ると、そのクラスタの共通の対象の鍵のアラートも当てる（バックエンドと同じ）', () => {
    const alert = (id: string, ref: Partial<TimelineViewItem['ref']>) => row(id, {
      kind: 'alert', timestamp_utc: '2026-03-22T00:12:00Z', end_utc: null, vcenter_id: VC, entity_name: null,
      ref: { alert_rule_type: 'event_pattern', ...ref },
    })
    const items = [
      alert('alert:1', { scope_kind: 'cluster', scope_value: 'domain-c1' }),
      alert('alert:2', { scope_kind: 'cluster', scope_value: 'domain-c9' }),
      // デバイスの値がたまたま同じでも、クラスタの絞り込みには当てない。
      alert('alert:3', { scope_kind: 'device', scope_value: 'domain-c1' }),
      alert('alert:4', { entity_moid: 'domain-c1' }),
    ]
    const match = (scope: HighlightScope) => ids(matchHighlight({ ids: new Set(), rule: marker({ lane: 'alert', scope }) }, listing(items)))
    expect(match({ vcenterId: VC, entityMoid: 'domain-c1' })).toEqual(['alert:1', 'alert:4'])
    expect(match({ vcenterId: VC, entityMoid: 'host-1' })).toEqual([])
  })

  it('手掛かりの強調は 5.1 の当て方で照らし合わせ、従の行は加えたときだけ当てる', () => {
    const pattern = timelineDetectedPatternSchema.parse({
      ...TARGET, pattern_id: 'p', title: 'パターン', description: '', level: 'error', entity_type: 'HostSystem',
      first_utc: START, last_utc: END, event_count: 1, event_ids: [1], subject: null, device_id: null,
    })
    const primary = row('event:1', { timestamp_utc: START, end_utc: null })
    const related = row('event:2', { timestamp_utc: '2026-03-22T00:40:00Z', end_utc: null, ref: { entity_moid: 'host-1', event_type: 'Other' } })
    const items = [primary, related, row('event:3', { ...otherCenter, timestamp_utc: START })]
    const rule = (includeRelated: boolean): HighlightRule => ({ kind: 'clue', clue: { kind: 'pattern', data: pattern }, includeRelated, period: PERIOD })
    expect(ids(matchHighlight({ ids: new Set(), rule: rule(false) }, listing(items)))).toEqual(['event:1'])
    expect(ids(matchHighlight({ ids: new Set(), rule: rule(true) }, listing(items)))).toEqual(['event:1', 'event:2'])
    // アラームの範囲は押したときのものを持ち、範囲の外の行には当てない。
    const alarm = { vcenter_id: VC, entity_moid: 'host-1', entity_name: 'esx01', from_utc: '2026-03-22T00:35:00Z', to_utc: END }
    const newEvent: HighlightRule = { kind: 'clue', clue: { kind: 'newEvent', data: { event_type: 'Other', first_seen_utc: '2026-03-22T00:40:00Z', count: 1 } }, includeRelated: false, alarm, period: PERIOD }
    expect(ids(matchHighlight({ ids: new Set(), rule: newEvent }, listing([...items, { ...related, id: 'event:4', timestamp_utc: '2026-03-22T00:31:00Z' }]))))
      .toEqual(['event:2'])
  })

  it('障害パターンの定義のイベント種別は、押したときではなく照らし合わせるときの定義を引く', () => {
    // 主の ID の行が一覧に無く、まとめた行を定義のイベント種別で主に加える（5.1）。
    const pattern = timelineDetectedPatternSchema.parse({
      ...TARGET, pattern_id: 'p', title: 'パターン', description: '', level: 'error', entity_type: 'HostSystem',
      first_utc: START, last_utc: END, event_count: 3, event_ids: [1], subject: null, device_id: null,
    })
    const merged = row('event:8', { timestamp_utc: '2026-03-22T00:40:00Z', end_utc: '2026-03-22T00:45:00Z', ref: { entity_moid: 'host-1', event_type: 'HostDown' } })
    const rule: HighlightRule = { kind: 'clue', clue: { kind: 'pattern', data: pattern }, includeRelated: false, period: PERIOD }
    expect(matchHighlight({ ids: new Set(), rule }, listing([merged]))).toEqual([])
    expect(ids(matchHighlight({ ids: new Set(), rule }, listing([merged]), {
      patternEventTypes: new Map([['p', new Set(['HostDown'])]]),
    }))).toEqual(['event:8'])
  })

  it('手掛かりの強調は、押したときの一覧の期間の外の行には当てない', () => {
    const target = { kind: 'target', data: { ...TARGET, vcenter_name: null, item_count: 1, first_seen_utc: START } } as const
    const inside = row('event:1', { timestamp_utc: '2026-03-22T00:40:00Z', end_utc: null })
    const outside = row('event:2', { timestamp_utc: '2026-03-22T02:10:00Z', end_utc: null })
    const across = row('event:3', { timestamp_utc: '2026-03-22T00:50:00Z', end_utc: '2026-03-22T01:40:00Z' })
    const rule: HighlightRule = { kind: 'clue', clue: target, includeRelated: false, period: { fromUtc: START, toUtc: END } }
    expect(ids(matchHighlight({ ids: new Set(), rule }, listing([inside, outside, across])))).toEqual(['event:1', 'event:3'])
  })
})

describe('アラームの配下の手掛かり（Issue #573 の PR E）', () => {
  const alarm = { vcenter_id: VC, entity_moid: 'domain-c1', entity_name: 'cl01', from_utc: START, to_utc: END }
  const limits = { truncated: true, config_change_items_truncated: true }
  const memberSignal = {
    ...row('event:9'), entity_name: 'esx02', entity_match: 'member' as const, timestamp_utc: '2026-03-22T00:40:00Z',
    ref: { entity_moid: 'host-2', event_type: 'HostEvent' },
  }

  it('一覧はアラームの対象で絞るので、配下の兆候・配下だけの種別・配下の構成変更は上限のせいにしない', () => {
    expect(match({ kind: 'signal', data: memberSignal }, [], limits, { alarm }).missingAtLimit).toBe(false)
    const memberOnly = { event_type: 'HostEvent', first_seen_utc: '2026-03-22T00:40:00Z', count: 2, member_count: 2, max_score: 70 }
    expect(match({ kind: 'newEvent', data: memberOnly }, [], limits, { alarm }).missingAtLimit).toBe(false)
    const memberChange = { ...CHANGE, entity_moid: 'host-2', entity_name: 'esx02' }
    expect(match({ kind: 'change', data: memberChange }, [], limits, { alarm }).missingAtLimit).toBe(false)
  })

  it('アラームの対象の分と、一部が配下の種別は、今までどおり上限で無いと示す', () => {
    const mixed = { event_type: 'HostEvent', first_seen_utc: '2026-03-22T00:40:00Z', count: 3, member_count: 1, max_score: 70 }
    expect(match({ kind: 'newEvent', data: mixed }, [], limits, { alarm }).missingAtLimit).toBe(true)
    const own = { ...CHANGE, entity_moid: 'domain-c1', entity_name: 'cl01' }
    expect(match({ kind: 'change', data: own }, [], limits, { alarm }).missingAtLimit).toBe(true)
    const ownSignal = { ...memberSignal, entity_match: 'primary' as const }
    expect(match({ kind: 'signal', data: ownSignal }, [], limits, { alarm }).missingAtLimit).toBe(true)
  })
})
