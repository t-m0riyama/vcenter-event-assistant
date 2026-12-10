import { describe, expect, it } from 'vitest'

import type { IncidentTimelineViewResponse } from '../../api/schemas'
import { emptyViewResponse } from '../../test/timelineViewFixtures'
import { alarmObservationText, SAVED_CONTEXT_TEXT, savedContextSection } from './timelineSavedContext'

const impact = (entityType: string | null) => ({
  target: { moid: 'host-1', entity_type: entityType, name: 'esx-1' },
  at: '2026-03-10T00:10:00+00:00',
  status: 'ok' as const,
  recorded_since: null,
  last_success_at: null,
  observed_before: null,
  observed_after: null,
  groups: [],
})

const result = (extra: Partial<IncidentTimelineViewResponse>): IncidentTimelineViewResponse => ({
  ...emptyViewResponse(),
  ...extra,
} as IncidentTimelineViewResponse)

describe('保存した結果の 3 つの節の出し分け（Issue #578 の PR G2）', () => {
  it('保存した結果でなければ、今までどおり引き直す', () => {
    expect(savedContextSection(null, 'impact')).toEqual({ kind: 'live' })
  })

  it('欄が無い保存は、今までどおり引き直し、どちらとも取れる理由を添える', () => {
    expect(savedContextSection(result({}), 'alarm_intervals')).toEqual({ kind: 'legacy' })
    expect(SAVED_CONTEXT_TEXT.legacy).toBe('この機能の前の保存、または大きさの上限のため、保存した結果に入っていません。')
  })

  it('外した節は大きさの上限、入っていれば保存した値を使う', () => {
    const saved = result({ impact: impact('HostSystem'), omitted_sections: ['top_vms'] })
    expect(savedContextSection(saved, 'top_vms')).toEqual({ kind: 'omitted' })
    expect(savedContextSection(saved, 'impact')).toMatchObject({ kind: 'saved' })
  })

  it('原因 VM が無い理由は、影響範囲の対象の種類から決める', () => {
    expect(savedContextSection(result({ impact: impact('VirtualMachine'), omitted_sections: [] }), 'top_vms'))
      .toEqual({ kind: 'not_host' })
    expect(savedContextSection(result({ impact: impact(null), omitted_sections: [] }), 'top_vms'))
      .toEqual({ kind: 'absent', text: '対象の種類が分からないため入れていません。' })
    // 影響範囲を外した結果では種類が分からない
    expect(savedContextSection(result({ omitted_sections: ['impact'] }), 'top_vms'))
      .toEqual({ kind: 'absent', text: '対象の種類が分からないため入れていません。' })
    expect(savedContextSection(result({ omitted_sections: [] }), 'impact'))
      .toEqual({ kind: 'absent', text: '登録されていない vCenter のため入れていません。' })
    // 期間のアラームが無い理由は分からないので、報告書と同じく「入れていません」とだけ書く
    expect(savedContextSection(result({ omitted_sections: [] }), 'alarm_intervals'))
      .toEqual({ kind: 'absent', text: '入れていません。' })
  })

  it('区間が 0 件のとき、観測の状態を書き、観測していなければ無かったとは言わない', () => {
    expect(alarmObservationText([{ vcenter_id: 'v1', vcenter_name: 'vc-1', status: 'ready' }])).toEqual([
      '記録された区間はありません（アラームの観測（保存の時点）: vc-1 は観測中）。',
    ])
    expect(alarmObservationText([
      { vcenter_id: 'v1', vcenter_name: 'vc-1', status: 'ready' },
      { vcenter_id: 'v2', vcenter_name: 'vc-2', status: 'pending' },
    ])).toEqual([
      '記録された区間はありません（アラームの観測（保存の時点）: vc-1 は観測中、vc-2 はまだ観測していない）。',
      '観測していないため、アラームが無かったとは言えません。',
    ])
    expect(alarmObservationText([])).toEqual([
      '記録された区間はありません（アラームの観測（保存の時点）: 観測する vCenter がありません）。',
      '観測していないため、アラームが無かったとは言えません。',
    ])
  })

  it('出す文に「異常なし」と読める文が無い', () => {
    const texts = [
      ...Object.values(SAVED_CONTEXT_TEXT),
      ...alarmObservationText([]),
      ...alarmObservationText([{ vcenter_id: 'v1', vcenter_name: 'vc-1', status: 'ready' }]),
    ]
    for (const text of texts) {
      expect(text).not.toMatch(/異常(は)?(なし|ありません)|問題(は)?(なし|ありません)|^なし。?$|発生していたアラームはありません/)
    }
  })
})
