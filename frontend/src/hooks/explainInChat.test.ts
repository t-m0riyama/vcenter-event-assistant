import { describe, expect, it } from 'vitest'

import { buildExplainHandoff, EXPLAIN_HALF_WIDTH_MS, explainDraft } from './explainInChat'
import { TIMELINE_ENTRY_HALF_WIDTH_MS } from '../routing/timelineHash'

describe('buildExplainHandoff', () => {
  it('前後の幅は、他のタブからタイムラインを開くときの既定（前後 30 分）と同じ', () => {
    expect(EXPLAIN_HALF_WIDTH_MS).toBe(TIMELINE_ENTRY_HALF_WIDTH_MS)
    expect(EXPLAIN_HALF_WIDTH_MS).toBe(30 * 60_000)
  })

  it('時刻の前後 30 分・vCenter・下書きを入れ、引き継ぎ元を「説明」にする', () => {
    const handoff = buildExplainHandoff(
      { kind: 'イベント', typeName: 'vim.event.HostConnectionLostEvent', entityName: 'esx-01', at: '2026-12-09T10:00:00Z', vcenterId: 'vc-1' },
      'UTC',
    )
    expect(handoff).toMatchObject({
      from: '2026-12-09T09:30:00.000Z',
      to: '2026-12-09T10:30:00.000Z',
      vcenterId: 'vc-1',
      narrowedBy: [],
      fromSavedSnapshot: false,
      origin: 'explain',
    })
    expect(handoff?.draft).toContain('vim.event.HostConnectionLostEvent')
    expect(handoff?.draft).toContain('esx-01')
  })

  it('終わりのある出来事は、始まりの 30 分前から終わりの 30 分後までにする', () => {
    const handoff = buildExplainHandoff(
      { kind: '障害パターン', typeName: 'PDL', at: '2026-12-09T10:00:00Z', endAt: '2026-12-09T11:00:00Z', vcenterId: null },
      'UTC',
    )
    expect(handoff).toMatchObject({ from: '2026-12-09T09:30:00.000Z', to: '2026-12-09T11:30:00.000Z', vcenterId: null })
  })

  it('Z の無い時刻は UTC として読む', () => {
    const handoff = buildExplainHandoff({ kind: 'イベント', typeName: 'X', at: '2026-12-09T10:00:00' }, 'UTC')
    expect(handoff?.from).toBe('2026-12-09T09:30:00.000Z')
  })

  it('時刻が読めないとき、期間が 90 日を超えるときは null（操作を出さない）', () => {
    expect(buildExplainHandoff({ kind: 'イベント', typeName: 'X', at: 'not-a-time' }, 'UTC')).toBeNull()
    expect(buildExplainHandoff({ kind: 'イベント', typeName: 'X', at: '' }, 'UTC')).toBeNull()
    expect(
      buildExplainHandoff({ kind: '障害パターン', typeName: 'X', at: '2026-01-01T00:00:00Z', endAt: '2026-06-01T00:00:00Z' }, 'UTC'),
    ).toBeNull()
  })
})

describe('explainDraft', () => {
  it('種類・種別・対象・時刻（タイムゾーン付き）と前後の幅を書く', () => {
    const draft = explainDraft(
      { kind: 'イベント', typeName: 'vim.event.VmPoweredOffEvent', entityName: 'vm-app-01', at: '2026-12-09T10:00:00Z' },
      'Asia/Tokyo',
    )
    expect(draft).toContain('説明してください')
    expect(draft).toContain('- 種類: イベント')
    expect(draft).toContain('- 種別: vim.event.VmPoweredOffEvent')
    expect(draft).toContain('- 対象: vm-app-01')
    // 書式は画面の表示（formatIsoInTimeZone）と同じで、ロケールに従う
    expect(draft).toMatch(/- 時刻: .*\b(19|7):00:00.*（Asia\/Tokyo）/)
    expect(draft).toContain('前後 30 分')
  })

  it('対象が無ければ対象の行を書かない。終わりがあれば「～」で範囲を書く', () => {
    const draft = explainDraft(
      { kind: '障害パターン', typeName: 'PDL', entityName: '  ', at: '2026-12-09T10:00:00Z', endAt: '2026-12-09T11:00:00Z' },
      'UTC',
    )
    expect(draft).not.toContain('- 対象:')
    expect(draft).toMatch(/- 時刻: .*10:00:00.* ～ .*11:00:00.*（UTC）/)
  })

  it('終わりが始まりと同じなら範囲にしない', () => {
    const draft = explainDraft(
      { kind: 'イベント', typeName: 'X', at: '2026-12-09T10:00:00Z', endAt: '2026-12-09T10:00:00Z' },
      'UTC',
    )
    expect(draft).not.toContain('～')
  })
})
