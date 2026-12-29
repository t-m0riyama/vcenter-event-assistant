import { describe, expect, it } from 'vitest'

import { incidentTimelineViewResponseSchema } from '../../api/schemas'
import { emptyViewResponse } from '../../test/timelineViewFixtures'
import { buildClueLinks, findClueLink, patternGroupClueId } from './clueLinks'

const VC = 'vc-a'
const AT = '2026-03-22T00:10:00Z'

function member(moid: string, id: number) {
  return {
    pattern_id: 'pdl', title: 'PDL', description: '', level: 'critical', vcenter_id: VC, entity_moid: moid,
    entity_name: `esx-${moid}`, first_utc: AT, last_utc: AT, event_count: 1, event_ids: [id], subject: 'device', device_id: 'naa.1',
  }
}

function eventRow(id: number, moid: string) {
  return {
    id: `event:${id}`, kind: 'event', timestamp_utc: AT, level: 'error', title: 'PDL', vcenter_id: VC,
    entity_name: `esx-${moid}`, count: 1, ref: { entity_moid: moid, event_type: 'esx.problem.scsi.device.state.permanentloss', event_id: id },
  }
}

const members = [member('host-1', 1), member('host-2', 2), member('host-3', 3)]
const view = incidentTimelineViewResponseSchema.parse(emptyViewResponse({
  items: [eventRow(1, 'host-1'), eventRow(2, 'host-2'), eventRow(3, 'host-3')],
  total_items: 3,
  highlights: {
    first_signal: null, top_entities: [], new_event_types: [],
    // 今の検知の 20 件には 1 台目しか入っていない（B1 の限界の再現）。
    detected_patterns: [members[0]], detected_patterns_total: 3,
    detected_pattern_rows: [{
      kind: 'group',
      group: {
        group_id: 'g1', pattern_id: 'pdl', title: 'PDL', description: '', level: 'critical', vcenter_id: VC,
        scope: { kind: 'device', device_id: 'naa.1' }, host_count: 3, first_utc: AT, last_utc: AT, event_count: 3,
        members, members_total: 3,
      },
    }],
    detected_pattern_rows_total: 1,
  },
}))

const options = {
  alarmId: undefined, alarm: null, includesEvents: true, changesWithTarget: false, logsNotCollected: false,
  timeZone: 'UTC', patternEventTypes: new Map(),
}

describe('buildClueLinks の最初の兆候がログの行のとき（Issue #569）', () => {
  it.each([
    ['対象名と表記が同じ', '10.0.0.5', { log_host: '10.0.0.5', log_kind: 'vmkernel' }, '10.0.0.5 vmkernel・vc-a'],
    ['項目の無い保存済みの結果', '10.0.0.5', {}, '10.0.0.5 vmkernel・vc-a'],
    ['対象名と表記が違う', 'esx01', { log_host: '10.0.0.5', log_kind: 'vmkernel' }, 'vmkernel（10.0.0.5）・esx01・vc-a'],
  ])('説明に対象名と表記を重ねずに添える: %s', (_, name, ref, expected) => {
    const first = {
      id: 'log:1', kind: 'log', timestamp_utc: AT, level: 'error', title: '10.0.0.5 vmkernel', vcenter_id: VC,
      entity_name: name, count: 1, ref: { log_id: 1, ...ref },
    }
    const parsed = incidentTimelineViewResponseSchema.parse(emptyViewResponse({
      items: [first], total_items: 1,
      highlights: { first_signal: first, top_entities: [], new_event_types: [] },
    }))
    const link = findClueLink(buildClueLinks(parsed, options), parsed.highlights.first_signal!)
    expect(link?.primary.map(({ id }) => id)).toEqual(['log:1'])
    expect(link?.description).toContain(expected)
  })
})

describe('buildClueLinks のまとまり（Issue #573 の PR D）', () => {
  it('まとまりの手掛かりは、全メンバーの行を選び、行からはまとまりの手掛かりだけを引く', () => {
    const links = buildClueLinks(view, options)
    const row = view.highlights.detected_pattern_rows![0]
    if (row.kind !== 'group') throw new Error('group expected')
    const link = findClueLink(links, row.group)
    expect(link?.kind).toBe('patternGroup')
    expect(link?.primary.map(({ id }) => id)).toEqual(['event:1', 'event:2', 'event:3'])
    expect(link?.description).toContain('デバイス naa.1 のホスト 3 台')
    // 一覧の行に付く手掛かりは、まとまりの 1 つだけ（メンバーの分を重ねない）。
    expect(links.byRow.get('event:2')?.map(({ kind }) => kind)).toEqual(['patternGroup'])
  })

  it('今の検知の 20 件に入らないメンバーにも、手掛かりのリンクが付く', () => {
    const links = buildClueLinks(view, options)
    const third = { ...members[2] }
    const link = findClueLink(links, incidentTimelineViewResponseSchema.shape.highlights.parse({
      first_signal: null, top_entities: [], new_event_types: [], detected_patterns: [third],
    }).detected_patterns[0])
    expect(link?.kind).toBe('pattern')
    expect(link?.primary.map(({ id }) => id)).toEqual(['event:3'])
  })

  it('行の項目が無い古い結果は、今の検知から手掛かりを作る', () => {
    const legacy = incidentTimelineViewResponseSchema.parse({
      ...view, highlights: { ...view.highlights, detected_pattern_rows: null, detected_pattern_rows_total: null },
    })
    const links = buildClueLinks(legacy, options)
    expect(findClueLink(links, legacy.highlights.detected_patterns[0])?.kind).toBe('pattern')
    expect(links.byRow.get('event:1')?.map(({ kind }) => kind)).toEqual(['pattern'])
  })
})

describe('patternGroupClueId（Issue #573 の PR D のレビュー）', () => {
  const group = (overrides: Record<string, unknown> = {}) => incidentTimelineViewResponseSchema.parse(emptyViewResponse({
    highlights: {
      first_signal: null, top_entities: [], new_event_types: [], detected_patterns: [], detected_patterns_total: 0,
      detected_pattern_rows: [{
        kind: 'group',
        group: {
          group_id: 'g1', pattern_id: 'pdl', title: 'PDL', description: '', level: 'critical', vcenter_id: VC,
          scope: { kind: 'device', device_id: 'naa.1' }, host_count: 3, first_utc: AT, last_utc: AT, event_count: 3,
          members, members_total: 3, ...overrides,
        },
      }],
      detected_pattern_rows_total: 1,
    },
  })).highlights.detected_pattern_rows![0]

  const idOf = (row: ReturnType<typeof group>) => {
    if (row.kind !== 'group') throw new Error('group expected')
    return patternGroupClueId(row.group)
  }

  it('メンバーが増えても、終わりの時刻が延びても、デバイス ID の大文字と小文字が変わっても同じ', () => {
    const later = { ...member('host-4', 4), first_utc: '2026-03-22T00:20:00Z', last_utc: '2026-03-22T00:20:00Z' }
    expect(idOf(group({
      group_id: 'g2', last_utc: '2026-03-22T00:20:00Z', host_count: 4, members: [later, ...members], members_total: 4,
      scope: { kind: 'device', device_id: 'NAA.1' },
    }))).toBe(idOf(group()))
  })

  it('同じパターン・同じ対象でも、期間（最初の時刻）が違うまとまりは見分ける', () => {
    expect(idOf(group({ first_utc: '2026-03-22T01:10:00Z', last_utc: '2026-03-22T01:10:00Z' }))).not.toBe(idOf(group()))
  })
})
