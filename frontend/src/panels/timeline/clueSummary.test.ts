import { describe, expect, it } from 'vitest'

import { timelineHighlightsSchema, type TimelineDetectedPattern } from '../../api/schemas'
import { clueSummaryText, summarizeDetectedPatterns } from './clueSummary'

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
