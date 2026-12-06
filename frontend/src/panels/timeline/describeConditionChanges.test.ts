import { describe, expect, it } from 'vitest'

import { DEFAULT_TIMELINE_CONDITIONS, type TimelineConditions } from '../../routing/timelineHash'
import {
  applyConditionDraft,
  describeConditionChanges,
  isEmptyConditionDraft,
  normalizeConditionDraft,
} from './describeConditionChanges'

const NOW = Date.parse('2026-12-04T00:00:00Z')
const HOUR = 3_600_000
const context = { timeZone: 'UTC', nowMs: NOW, vcenterName: (id: string) => (id === 'vc-1' ? 'vcsa01' : id) }
const fixed: TimelineConditions = {
  ...DEFAULT_TIMELINE_CONDITIONS,
  range: { mode: 'fixed', from: '2026-12-02T22:00:00Z', to: '2026-12-03T06:00:00Z' },
}

describe('describeConditionChanges', () => {
  it('期間を、確定した期間と下書きの期間の「→」で書く', () => {
    expect(describeConditionChanges(fixed, { range: { kind: 'rolling', durationMs: 6 * HOUR } }, context))
      .toEqual(['期間: 固定期間 12/02 22:00 〜 06:00 → 直近 6 時間'])
  })

  it('起点の前後は、読み込むときの起点から計算することを書く', () => {
    const committed = { ...fixed, anchor: '2026-12-03T02:00:00.000Z' }
    expect(describeConditionChanges(committed, { range: { kind: 'anchorWindow', halfWidthMs: HOUR } }, context))
      .toEqual([expect.stringMatching(/^期間: 固定期間 12\/02 22:00 〜 06:00 → 起点の前後 1 時間（読み込むときの起点 .*2:00.* から計算）$/)])
  })

  it('「この期間にする」の固定期間を書く', () => {
    const committed = { ...DEFAULT_TIMELINE_CONDITIONS, range: { mode: 'rolling' as const, durationMs: HOUR } }
    expect(describeConditionChanges(committed, {
      range: { kind: 'fixed', from: '2026-12-03T01:00:00Z', to: '2026-12-03T03:00:00Z' },
    }, context)).toEqual(['期間: 直近 1 時間 → 固定期間 12/03 01:00 〜 03:00'])
  })

  it('vCenter・対象・種別・最小スコア・しきい値を、この順に 1 項目 1 行で書く', () => {
    expect(describeConditionChanges(DEFAULT_TIMELINE_CONDITIONS, {
      memoryThresholdPct: 95,
      cpuThresholdPct: 90,
      minScore: 40,
      sources: ['event', 'alert'],
      target: { entity: 'db-01', entityMoid: null },
      vcenterId: 'vc-1',
    }, context)).toEqual([
      'vCenter: すべて → vcsa01',
      '対象: 指定なし → db-01',
      '種別: すべて → イベント・アラート',
      '最小スコア: 1 → 40',
      expect.stringMatching(/^CPU 使用率のしきい値: .+ → 90%$/),
      expect.stringMatching(/^メモリ使用率のしきい値: .+ → 95%$/),
    ])
  })

  it('moid で決めた対象は moid も書き、vCenter を替えて moid が外れることも書く', () => {
    const committed = { ...DEFAULT_TIMELINE_CONDITIONS, vcenterId: 'vc-1', entity: 'db-01', entityMoid: 'vm-1' }
    expect(describeConditionChanges(committed, { vcenterId: 'vc-2' }, context)).toEqual([
      'vCenter: vcsa01 → vc-2',
      '対象: db-01（moid vm-1） → db-01',
    ])
  })

  it('確定した条件と同じ値に戻した項目は書かない', () => {
    expect(describeConditionChanges(DEFAULT_TIMELINE_CONDITIONS, {
      range: { kind: 'rolling', durationMs: DEFAULT_TIMELINE_CONDITIONS.range.mode === 'rolling' ? DEFAULT_TIMELINE_CONDITIONS.range.durationMs : HOUR },
      minScore: DEFAULT_TIMELINE_CONDITIONS.minScore,
      sources: [...DEFAULT_TIMELINE_CONDITIONS.sources].reverse(),
    }, context)).toEqual([])
  })
})

describe('normalizeConditionDraft と applyConditionDraft', () => {
  it('同じ値の項目を除き、空になったら下書きなしとして扱う', () => {
    const draft = normalizeConditionDraft(fixed, { minScore: fixed.minScore, target: { entity: '', entityMoid: null } })
    expect(isEmptyConditionDraft(draft)).toBe(true)
  })

  it('起点の前後は、重ねるときの起点から計算する（下書きの間に起点が替わっても新しい起点を使う）', () => {
    const draft = { range: { kind: 'anchorWindow' as const, halfWidthMs: HOUR } }
    const before = applyConditionDraft({ ...fixed, anchor: '2026-12-03T02:00:00.000Z' }, draft)
    const after = applyConditionDraft({ ...fixed, anchor: '2026-12-03T04:00:00.000Z' }, draft)
    expect(before.range).toEqual({ mode: 'fixed', from: '2026-12-03T01:00:00.000Z', to: '2026-12-03T03:00:00.000Z' })
    expect(after.range).toEqual({ mode: 'fixed', from: '2026-12-03T03:00:00.000Z', to: '2026-12-03T05:00:00.000Z' })
  })

  it('起点が無いときの起点の前後は、計算できないので除く', () => {
    expect(normalizeConditionDraft(fixed, { range: { kind: 'anchorWindow', halfWidthMs: HOUR } })).toEqual({})
  })

  it('下書きにない項目は、確定した条件（下書きの間に拡大した期間など）のまま重ねる', () => {
    const zoomed = { ...fixed, range: { mode: 'fixed' as const, from: '2026-12-03T01:00:00Z', to: '2026-12-03T02:00:00Z' } }
    expect(applyConditionDraft(zoomed, { minScore: 40 })).toEqual({ ...zoomed, minScore: 40 })
  })
})
