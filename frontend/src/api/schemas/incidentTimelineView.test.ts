import { describe, expect, it } from 'vitest'

import { VIEW_RESPONSE_EXAMPLE } from '../../test/timelineViewFixtures'
import { eventPatternsResponseSchema } from './eventPatterns'
import { incidentTimelineAlarmCluesSchema } from './incidentTimelineAlarmClues'
import { incidentTimelineViewResponseSchema } from './incidentTimelineView'

describe('incidentTimelineViewResponseSchema', () => {
  it('API の応答例を受け付け、Z の無い時刻もそのまま保つ', () => {
    const parsed = incidentTimelineViewResponseSchema.parse(VIEW_RESPONSE_EXAMPLE)
    expect(parsed.items).toHaveLength(2)
    expect(parsed.items[0].timestamp_utc).toBe('2026-03-22T00:10:00')
    expect(parsed.items[1].detail).toBeUndefined()
  })

  it('任意の項目が欠けていても受け付ける（旧サーバや None の省略）', () => {
    const parsed = incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE,
      anchor_utc: undefined,
      items: [{ id: 'log:1', kind: 'log', timestamp_utc: '2026-03-22T00:01:00Z', level: 'error', title: 't' }],
      highlights: {},
    })
    expect(parsed.items[0].count).toBe(1)
    expect(parsed.config_change_items_shown).toBe(0)
    expect(parsed.highlights.top_entities).toEqual([])
    expect(parsed.highlights.detected_patterns).toEqual([])
    expect(parsed.highlights.detected_patterns_total).toBe(0)
    expect(parsed.highlights.omitted_patterns).toEqual([])
    expect(parsed.highlights).toMatchObject({
      new_log_patterns: null,
      new_log_patterns_total: 0,
      log_patterns_backfill_pending: false,
      log_patterns_warming_up: [],
      log_patterns_warming_up_total: 0,
      new_log_patterns_out_of_retention: false,
    })
  })

  it('ログの行のホストの表記と種類を読み、項目の無い保存済みの結果も受け付ける（Issue #569）', () => {
    const log = { id: 'log:1', kind: 'log', timestamp_utc: '2026-03-22T00:01:00Z', level: 'error', title: '10.0.0.5 vmkernel' }
    const parsed = incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE,
      items: [
        { ...log, ref: { log_id: 1, log_host: '10.0.0.5', log_kind: 'vmkernel' } },
        { ...log, id: 'log:2', ref: { log_id: 2, log_host: null, log_kind: null } },
        { ...log, id: 'log:3', ref: { log_id: 3 } },
      ],
    })
    expect(parsed.items.map(({ ref }) => [ref.log_host, ref.log_kind])).toEqual([
      ['10.0.0.5', 'vmkernel'], [null, null], [undefined, undefined],
    ])
  })

  it('平常との比較の項目が無い旧スナップショットは未判定として読める', () => {
    const parsed = incidentTimelineViewResponseSchema.parse({ ...VIEW_RESPONSE_EXAMPLE, highlights: {} })
    expect(parsed.highlights.baseline_status).toBeUndefined()
    expect(parsed.highlights.baseline_weeks).toBeUndefined()
    expect(parsed.highlights.unusual_event_types).toBeUndefined()
    expect(parsed.highlights.unusual_metrics).toBeUndefined()
    expect(parsed.highlights.unusual_log_hosts).toBeUndefined()
    expect(parsed.highlights.unusual_event_types_total).toBe(0)
    expect(parsed.highlights.unusual_metrics_total).toBe(0)
    expect(parsed.highlights.unusual_log_hosts_total).toBe(0)
  })

  it('平常との比較が ok の結果を読める', () => {
    const band = { low: 1, median: 2.5, high: 4, weeks: 4 }
    const parsed = incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE,
      highlights: {
        baseline_status: 'ok',
        baseline_weeks: 4,
        unusual_event_types: [
          { vcenter_id: 'vc-1', vcenter_name: null, event_type: 'VmPoweredOffEvent', count: 12, band, hour_start_utc: null },
        ],
        unusual_event_types_total: 3,
        unusual_metrics: [
          {
            vcenter_id: 'vc-1',
            entity_moid: 'host-1',
            entity_name: 'esx01',
            metric_key: 'host.cpu.usage_pct',
            value: 93.4,
            direction: 'high',
            band,
            hour_start_utc: '2026-03-22T00:00:00Z',
          },
        ],
        unusual_metrics_total: 1,
        unusual_log_hosts: [],
        unusual_log_hosts_total: 0,
      },
    })
    expect(parsed.highlights.baseline_status).toBe('ok')
    expect(parsed.highlights.unusual_event_types?.[0].band.median).toBe(2.5)
    expect(parsed.highlights.unusual_event_types_total).toBe(3)
    expect(parsed.highlights.unusual_metrics?.[0].direction).toBe('high')
    expect(parsed.highlights.unusual_log_hosts).toEqual([])
  })

  it('平常との比較の未知の状態は拒否する', () => {
    expect(() =>
      incidentTimelineViewResponseSchema.parse({ ...VIEW_RESPONSE_EXAMPLE, highlights: { baseline_status: 'x' } }),
    ).toThrow()
  })

  it('未知のレベルは拒否する', () => {
    expect(() =>
      incidentTimelineViewResponseSchema.parse({
        ...VIEW_RESPONSE_EXAMPLE,
        items: [{ ...VIEW_RESPONSE_EXAMPLE.items[0], level: 'fatal' }],
      }),
    ).toThrow()
  })

  it('保存済みの検知でデバイス項目を省略しても読める', () => {
    const parsed = incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE,
      highlights: {
        detected_patterns: [{
          pattern_id: 'apd-timeout',
          title: 'APD のタイムアウト',
          description: '',
          level: 'critical',
          vcenter_id: 'vc-1',
          entity_moid: 'host-1',
          first_utc: '2026-03-22T00:00:00Z',
          last_utc: '2026-03-22T00:00:00Z',
          event_count: 1,
          event_ids: [1],
        }],
      },
    })
    expect(parsed.highlights.detected_patterns[0]).toMatchObject({ subject: null, device_id: null })
  })

  // Issue #573: 行の項目が無い（保存済みの古い結果）・null（イベントを取得していない）を、空の配列（0 件）と区別する。
  it.each([
    ['項目が無い', {}],
    ['null の', { detected_pattern_rows: null, detected_pattern_rows_total: null }],
  ])('検知の行が%sときは null のまま読む', (_, rows) => {
    const parsed = incidentTimelineViewResponseSchema.parse({ ...VIEW_RESPONSE_EXAMPLE, highlights: rows })
    expect(parsed.highlights.detected_pattern_rows ?? null).toBeNull()
    expect(parsed.highlights.detected_pattern_rows_total ?? null).toBeNull()
  })

  it('単独の検知とまとまりの行を読み、空の配列は空のまま保つ', () => {
    const detection = {
      pattern_id: 'pdl', title: 'PDL', description: '', level: 'critical', vcenter_id: 'vc-1',
      entity_moid: 'host-1', first_utc: '2026-03-22T00:00:00Z', last_utc: '2026-03-22T00:00:00Z',
      event_count: 1, event_ids: [1], subject: 'device', device_id: 'naa.1',
    }
    const parsed = incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE,
      highlights: {
        detected_pattern_rows: [
          { kind: 'detection', detection },
          { kind: 'group', group: {
            group_id: '0123456789abcdef', pattern_id: 'pdl', title: 'PDL', description: '', level: 'critical',
            vcenter_id: 'vc-1', vcenter_name: 'vc', scope: { kind: 'device', moid: null, name: null, device_id: 'naa.1' },
            host_count: 2, first_utc: '2026-03-22T00:00:00Z', last_utc: '2026-03-22T00:01:00Z', event_count: 2,
            members: [detection, { ...detection, entity_moid: 'host-2' }], members_total: 2,
          } },
        ],
        detected_pattern_rows_total: 2,
      },
    })
    const [single, group] = parsed.highlights.detected_pattern_rows ?? []
    expect(single).toMatchObject({ kind: 'detection', detection: { entity_moid: 'host-1' } })
    expect(group).toMatchObject({ kind: 'group', group: { host_count: 2, scope: { kind: 'device', device_id: 'naa.1' } } })
    const empty = incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE, highlights: { detected_pattern_rows: [], detected_pattern_rows_total: 0 },
    })
    expect(empty.highlights.detected_pattern_rows).toEqual([])
    expect(empty.highlights.detected_pattern_rows_total).toBe(0)
    expect(() => incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE, highlights: { detected_pattern_rows: [{ kind: 'unknown' }] },
    })).toThrow()
    // 件数の上限（メンバー 50 件、2 台以上）はサーバーが決める。上限を変えても応答全体は読める。
    const wide = incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE,
      highlights: { detected_pattern_rows: [{ kind: 'group', group: {
        group_id: 'x', pattern_id: 'pdl', title: 'PDL', description: '', level: 'critical', vcenter_id: 'vc-1',
        scope: { kind: 'device', device_id: 'naa.1' }, host_count: 1, first_utc: '2026-03-22T00:00:00Z',
        last_utc: '2026-03-22T00:00:00Z', event_count: 0,
        members: Array.from({ length: 60 }, (_, i) => ({ ...detection, entity_moid: `host-${i}` })), members_total: 60,
      } }] },
    })
    expect(wide.highlights.detected_pattern_rows).toHaveLength(1)
  })

  it('過去の回数（history）を読み、キーの無い保存済みの結果も読める（Issue #574）', () => {
    const detection = {
      pattern_id: 'flap', title: 'F', description: '', level: 'warning', vcenter_id: 'vc-1',
      entity_moid: 'host-1', first_utc: '2026-03-22T00:00:00Z', last_utc: '2026-03-22T00:05:00Z',
      event_count: 3, event_ids: [1, 2, 3],
    }
    const group = {
      group_id: 'g', pattern_id: 'flap', title: 'F', description: '', level: 'warning', vcenter_id: 'vc-1',
      scope: { kind: 'cluster', moid: 'domain-c1' }, host_count: 2, first_utc: '2026-03-22T00:00:00Z',
      last_utc: '2026-03-22T00:05:00Z', event_count: 6, members: [detection, { ...detection, entity_moid: 'host-2' }],
      members_total: 2,
    }
    // キーそのものが無い（history を足す前に保存したスナップショット）。
    const old = incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE,
      highlights: {
        detected_patterns: [detection],
        detected_pattern_rows: [{ kind: 'detection', detection }, { kind: 'group', group }],
      },
    })
    expect(old.highlights.detected_patterns[0].history).toBeUndefined()
    const [oldSingle, oldGroup] = old.highlights.detected_pattern_rows ?? []
    expect(oldSingle.kind === 'detection' && oldSingle.detection.history).toBeUndefined()
    expect(oldGroup.kind === 'group' && oldGroup.group.history).toBeUndefined()
    expect(oldGroup.kind === 'group' && oldGroup.group.members[0].history).toBeUndefined()
    const history = {
      status: 'recorded', reason: null, count: 2, last_first_utc: '2026-03-01T00:00:00Z',
      last_last_utc: '2026-03-01T00:10:00Z', recorded_since: '2026-02-01T00:00:00Z', window_days: 90,
    }
    const parsed = incidentTimelineViewResponseSchema.parse({
      ...VIEW_RESPONSE_EXAMPLE,
      highlights: {
        detected_patterns: [{ ...detection, history }],
        detected_pattern_rows: [
          { kind: 'detection', detection: { ...detection, history } },
          // 知らない状態・理由でも、応答全体は読める。
          { kind: 'group', group: { ...group, history: { ...history, status: 'later', reason: 'new', count: null } } },
        ],
      },
    })
    expect(parsed.highlights.detected_patterns[0].history).toMatchObject({ status: 'recorded', count: 2 })
    const [, newGroup] = parsed.highlights.detected_pattern_rows ?? []
    expect(newGroup.kind === 'group' && newGroup.group.history?.status).toBe('later')
  })

  it('ログの絞り方（log_scope）を読み、項目の無い保存済みの結果も読める（Issue #569）', () => {
    const clues = {
      alarm_interval_id: '11111111-1111-4111-8111-111111111111', vcenter_id: '22222222-2222-4222-8222-222222222222',
      alarm_name: 'A', entity_moid: 'host-1', entity_name: '', entity_type: 'HostSystem',
      from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T01:00:00Z', anchor_utc: '2026-03-22T00:30:00Z',
    }
    for (const [schema, body] of [
      [incidentTimelineViewResponseSchema, VIEW_RESPONSE_EXAMPLE], [incidentTimelineAlarmCluesSchema, clues],
    ] as const) {
      expect(schema.parse(body).log_scope).toBeUndefined()
      expect(schema.parse({ ...body, log_scope: null }).log_scope).toBeNull()
      expect(schema.parse({ ...body, log_scope: 'linked' }).log_scope).toBe('linked')
    }
  })

  it('パターン一覧でデバイスの発生を読める', () => {
    const [pattern] = eventPatternsResponseSchema.parse([{
      id: 'pdl',
      title: 'PDL',
      description: '',
      level: 'critical',
      kind: 'occurrence',
      steps: [{ event_types: ['esx.problem.scsi.device.state.permanentloss'] }],
      within_minutes: 5,
      min_count: null,
      subject: 'device',
    }])
    expect(pattern).toMatchObject({ kind: 'occurrence', subject: 'device' })
  })

  it('知らない kind のパターンがあっても、一覧の全体を読める', () => {
    const base = {
      title: '', description: '', level: 'error', steps: [{ event_types: ['x'] }], within_minutes: 30, min_count: null,
    }
    const patterns = eventPatternsResponseSchema.parse([
      { ...base, id: 'known', kind: 'sequence' },
      { ...base, id: 'later', kind: 'absence' },
    ])
    expect(patterns.map((p) => [p.id, p.kind])).toEqual([['known', 'sequence'], ['later', 'absence']])
  })
})
