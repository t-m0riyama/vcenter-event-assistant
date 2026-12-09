import { describe, expect, it } from 'vitest'

import { timelineHighlightsSchema, type TimelineDetectedPattern } from '../../api/schemas'
import { clueSummaryText, detectedPatternRows, summarizeDetectedPatterns } from './clueSummary'

const pattern = (title: string): TimelineDetectedPattern => ({
  pattern_id: title, title, description: '', level: 'critical',
  vcenter_id: 'vc', vcenter_name: null, entity_moid: 'host-1', entity_name: 'esx-1', entity_type: null,
  first_utc: '2026-03-22T00:10:00Z', last_utc: '2026-03-22T00:12:00Z', event_count: 1, event_ids: [1],
  subject: null, device_id: null,
})
const highlights = (extra: Record<string, unknown> = {}) => timelineHighlightsSchema.parse(extra)
const opts = { includesEvents: true, showingSaved: false }

describe('summarizeDetectedPatterns', () => {
  it('判定した件数を返す。一覧より合計が多ければ合計を使う', () => {
    expect(summarizeDetectedPatterns(highlights({ detected_patterns: [pattern('A')], detected_patterns_total: 3 }), opts))
      .toMatchObject({ count: 3, evaluated: true, noSavedRecord: false })
  })

  it('判定して 0 件なら 0 を返す', () => {
    expect(summarizeDetectedPatterns(highlights(), opts)).toMatchObject({ count: 0, evaluated: true })
  })

  it('判定を省いたパターンがあり 0 件なら未判定、イベントを取得していなければ未取得', () => {
    expect(summarizeDetectedPatterns(highlights({ omitted_patterns: ['p'] }), opts).count).toBe('未判定')
    expect(summarizeDetectedPatterns(highlights(), { ...opts, includesEvents: false }).count).toBe('未取得')
  })

  it('保存結果で 0 件なら検知記録なし', () => {
    expect(summarizeDetectedPatterns(highlights(), { ...opts, showingSaved: true }))
      .toMatchObject({ count: '未判定', evaluated: false, noSavedRecord: true })
  })
})

describe('clueSummaryText', () => {
  const format = (iso: string) => `T(${iso})`
  it('障害パターンの名前と件数、最初の兆候の時刻、影響の大きい対象の先頭を並べる', () => {
    const h = highlights({
      detected_patterns: [pattern('ホストの切断'), pattern('PDL')], detected_patterns_total: 2,
      first_signal: {
        id: 'event:1', kind: 'event', timestamp_utc: '2026-03-22T00:05:00Z', level: 'warning', title: 'X', count: 1,
        ref: { event_id: 1, event_type: 'X' },
      },
      top_entities: [{ entity_name: 'esx-1', item_count: 6, first_seen_utc: '2026-03-22T00:05:00Z' }],
    })
    expect(clueSummaryText(h, opts, format)).toEqual({
      patterns: '障害パターン 2 件',
      patternNames: 'ホストの切断・PDL',
      firstSignal: '最初の兆候 T(2026-03-22T00:05:00Z)',
      topEntity: '影響の大きい対象 esx-1（6 件）',
    })
  })

  it('一覧に出ていない分は「ほか N 件」と添える', () => {
    const h = highlights({ detected_patterns: [pattern('A')], detected_patterns_total: 3 })
    expect(clueSummaryText(h, opts, format).patternNames).toBe('A ほか 2 件')
  })

  it('0 件・未判定・未取得・検知記録なしで、無いことと判定していないことを分けて書く', () => {
    expect(clueSummaryText(highlights(), opts, format).patterns).toBe('障害パターンは検知していません')
    expect(clueSummaryText(highlights({ omitted_patterns: ['p'] }), opts, format).patterns).toBe('障害パターンは未判定')
    expect(clueSummaryText(highlights(), { ...opts, includesEvents: false }, format).patterns)
      .toBe('障害パターンは未取得（イベントを選んでいません）')
    expect(clueSummaryText(highlights(), { ...opts, showingSaved: true }, format).patterns).toBe('障害パターンの検知記録なし')
  })

  it('最初の兆候は、判定してないときは出さず、判定して無いときは「なし」と書く', () => {
    expect(clueSummaryText(highlights(), opts, format).firstSignal).toBeNull()
    expect(clueSummaryText(highlights({ first_signal: null }), opts, format).firstSignal).toBe('最初の兆候なし')
    // 取得した種別が無い（どの種別も集めていない）ときは、無いとは言わず判定していないとする（手掛かりの区画と同じ）。
    expect(clueSummaryText(highlights({ first_signal: null }), { ...opts, hasCollectedSources: false }, format).firstSignal)
      .toBe('最初の兆候は未判定')
    expect(clueSummaryText(highlights(), opts, format).topEntity).toBeNull()
  })
})

describe('検知の行（Issue #573）', () => {
  const format = (iso: string) => iso
  const group = (title: string, hosts: number) => ({
    kind: 'group' as const,
    group: {
      group_id: title, pattern_id: title, title, description: '', level: 'critical' as const,
      vcenter_id: 'vc', vcenter_name: null, scope: { kind: 'device' as const, moid: null, name: null, device_id: 'naa.1' },
      host_count: hosts, first_utc: '2026-03-22T00:10:00Z', last_utc: '2026-03-22T00:12:00Z', event_count: hosts,
      members: Array.from({ length: hosts }, (_, i) => ({ ...pattern(title), entity_moid: `host-${i}` })),
      members_total: hosts,
    },
  })

  it('行があれば、まとまりを 1 件と数え、名前と「ほか N 件」も行から作る', () => {
    const h = highlights({
      detected_patterns: Array.from({ length: 16 }, () => pattern('PDL')).concat([pattern('APD')]),
      detected_patterns_total: 30,
      detected_pattern_rows: [group('PDL', 16), { kind: 'detection', detection: pattern('APD') }],
      detected_pattern_rows_total: 5,
    })
    expect(detectedPatternRows(h)).toMatchObject({ total: 5 })
    expect(summarizeDetectedPatterns(h, opts)).toMatchObject({ total: 5, count: 5 })
    expect(clueSummaryText(h, opts, format)).toMatchObject({ patterns: '障害パターン 5 件', patternNames: 'PDL・APD ほか 3 件' })
  })

  it('行が無い（保存済みの古い結果など）ときは、今の検知を 1 件ずつの行にする', () => {
    const h = highlights({ detected_patterns: [pattern('A'), pattern('B')], detected_patterns_total: 3 })
    const { rows, total } = detectedPatternRows(h)
    expect(rows).toEqual([{ kind: 'detection', detection: pattern('A') }, { kind: 'detection', detection: pattern('B') }])
    expect(total).toBe(3)
    expect(summarizeDetectedPatterns(h, opts).count).toBe(3)
  })

  it('行が空の配列なら、まとめた結果の 0 件として扱う（今の検知に戻らない）', () => {
    const h = highlights({ detected_pattern_rows: [], detected_pattern_rows_total: 0 })
    expect(detectedPatternRows(h)).toEqual({ rows: [], total: 0 })
  })
})
