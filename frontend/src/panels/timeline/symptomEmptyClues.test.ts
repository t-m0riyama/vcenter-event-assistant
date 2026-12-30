import { describe, expect, it } from 'vitest'

import { incidentTimelineViewResponseSchema } from '../../api/schemas'
import { emptyViewResponse } from '../../test/timelineViewFixtures'
import { emptyClueNotes } from './symptomEmptyClues'

const ALL = ['event', 'alert', 'metric', 'log'] as const

function view(highlights: Record<string, unknown> = {}, overrides: Record<string, unknown> = {}) {
  return incidentTimelineViewResponseSchema.parse(emptyViewResponse({
    highlights: {
      first_signal: null, top_entities: [], new_event_types: [],
      config_changes: [], new_log_patterns: [], baseline_status: 'ok',
      unusual_event_types: [], unusual_metrics: [], unusual_log_hosts: [],
      ...highlights,
    },
    ...overrides,
  }))
}

const base = { settled: true, sources: ALL, logsNotCollected: null }

describe('症状の案内の「手掛かりが 0 件」（Issue #554 の PR2）', () => {
  it('期間全体の手掛かりがどれも 0 件で、判定をすべて済ませていれば、注記なしの 0 件', () => {
    expect(emptyClueNotes({ ...base, data: view() })).toEqual({ notes: [] })
  })

  it('自動で見つけた手掛かり（障害パターン・構成変更・初出・平常比較）が 1 件でもあれば 0 件と扱わない', () => {
    const one = [
      { new_event_types: [{ event_type: 'X', count: 1, first_seen_utc: '2026-03-22T00:10:00Z', max_score: 10 }] },
      { detected_patterns_total: 1 },
      { detected_pattern_rows_total: 1 },
      { config_changes_total: 1 },
      { new_log_patterns_total: 1 },
      { unusual_event_types_total: 1 },
      { unusual_metrics_total: 1 },
      { unusual_log_hosts_total: 1 },
    ]
    for (const highlights of one) expect(emptyClueNotes({ ...base, data: view(highlights) })).toBeNull()
  })

  it('最初の兆候と影響の大きい対象は数えない', () => {
    expect(emptyClueNotes({
      ...base,
      data: view({
        first_signal: { id: 'event:1', kind: 'event', timestamp_utc: '2026-03-22T00:10:00Z', level: 'warning', title: 'x', count: 1, ref: {} },
        top_entities: [{ entity_name: 'esx01', item_count: 1, first_seen_utc: '2026-03-22T00:10:00Z' }],
      }),
    })).toEqual({ notes: [] })
  })

  it('読み込み中・失敗・今の条件と違う結果・保存結果（settled が偽）と、結果が無いときは 0 件と扱わない', () => {
    expect(emptyClueNotes({ ...base, settled: false, data: view() })).toBeNull()
    expect(emptyClueNotes({ ...base, data: null })).toBeNull()
  })

  it('一部だけ取得した結果（行の打ち切り・省いた種別・判定を省いたパターン）は 0 件と扱わない', () => {
    expect(emptyClueNotes({ ...base, data: view({}, { truncated: true }) })).toBeNull()
    expect(emptyClueNotes({ ...base, data: view({}, { omitted_sources: [{ source: 'metric', reason: 'too_many' }] }) })).toBeNull()
    expect(emptyClueNotes({ ...base, data: view({ omitted_patterns: ['pdl'] }) })).toBeNull()
  })

  it('読み込んでいない種別・集計していないログ・判定していない欄を、事実だけで並べる', () => {
    expect(emptyClueNotes({ ...base, sources: ['event', 'alert'], data: view() })?.notes).toEqual([
      'この条件ではメトリクス・ログを読み込んでいません',
    ])
    expect(emptyClueNotes({ ...base, logsNotCollected: 'nameMissing', data: view({ new_log_patterns: null }) })?.notes).toEqual([
      'ログは対象名が無いため集計していません',
    ])
    expect(emptyClueNotes({ ...base, logsNotCollected: 'noName', data: view({ new_log_patterns: null }) })?.notes).toEqual([
      'ログは対象名と使える対応が無く集計していません',
    ])
    expect(emptyClueNotes({ ...base, logsNotCollected: 'linkCheck', data: view({ new_log_patterns: null }) })?.notes).toEqual([
      'ログはホストの対応を使えないため集計していません',
    ])
    expect(emptyClueNotes({
      ...base,
      data: view({ config_changes: null, baseline_status: 'warming_up', new_log_patterns: null }),
    })?.notes).toEqual([
      '構成変更は判定していません',
      '平常との比較はならし中',
      '初出のログの型は判定していません',
    ])
    expect(emptyClueNotes({ ...base, data: view({ log_patterns_warming_up_total: 2 }) })?.notes).toEqual([
      '初出のログの型は、判定の範囲に制限があります',
    ])
    expect(emptyClueNotes({ ...base, data: view({ baseline_status: 'disabled' }) })?.notes).toEqual([
      '平常との比較は無効',
    ])
  })

  it('イベントを読み込んでいないときは、構成変更の未判定を重ねて書かない', () => {
    expect(emptyClueNotes({ ...base, sources: ['alert', 'metric', 'log'], data: view({ config_changes: null }) })?.notes).toEqual([
      'この条件ではイベントを読み込んでいません',
    ])
  })
})
