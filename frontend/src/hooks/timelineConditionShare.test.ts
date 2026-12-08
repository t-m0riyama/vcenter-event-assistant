/**
 * @vitest-environment happy-dom
 */
import { act, renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import {
  clearedTargetNote,
  describeTimelineCopy,
  publishTimelineConditionShare,
  sharedConditionFromRequest,
  useTimelineConditionShare,
} from './timelineConditionShare'

const condition = {
  from: '2026-12-08T01:00:00.000Z',
  to: '2026-12-08T01:30:00.000Z',
  vcenterId: '11111111-1111-1111-1111-111111111111',
  entity: 'esx-01',
  entityMoid: 'host-1',
  anchor: null,
}

describe('タイムラインの読み込み済みの条件の共有', () => {
  it('はじめは未読み込みで、書いた値をほかの部品から読める', () => {
    const { result } = renderHook(() => useTimelineConditionShare())
    expect(result.current).toEqual({ status: 'none' })
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    expect(result.current).toEqual({ status: 'loaded', condition })
    act(() => publishTimelineConditionShare({ status: 'saved' }))
    expect(result.current).toEqual({ status: 'saved' })
  })

  it('同じ値を書いても参照を変えない（読む側を描き直さない）', () => {
    const { result } = renderHook(() => useTimelineConditionShare())
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    const first = result.current
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...condition } }))
    expect(result.current).toBe(first)
  })

  it('要求の本文から、期間の端点・vCenter・対象・起点を取り出す（UTC の ISO にそろえる）', () => {
    expect(sharedConditionFromRequest({
      from: '2026-12-08T01:00:00Z',
      to: '2026-12-08T01:30:00.500Z',
      vcenter_id: condition.vcenterId,
      entity: 'esx-01',
      entity_moid: 'host-1',
      anchor: '2026-12-08T01:15:00Z',
    })).toEqual({ ...condition, to: '2026-12-08T01:30:00.500Z', anchor: '2026-12-08T01:15:00.000Z' })
    expect(sharedConditionFromRequest({ from: condition.from, to: condition.to })).toEqual({
      from: condition.from, to: condition.to, vcenterId: '', entity: '', entityMoid: null, anchor: null,
    })
  })
})

describe('写した項目の知らせ', () => {
  it('写した項目と写していない項目を短く言い、必要な一言だけ添える', () => {
    expect(describeTimelineCopy({ copied: ['期間', 'vCenter'], notCopied: ['対象', '起点'] })).toBe(
      '写した: 期間・vCenter ／ 写していない: 対象・起点。',
    )
    expect(describeTimelineCopy({ copied: ['期間', 'vCenter', '対象'], notCopied: [] })).toBe('写した: 期間・vCenter・対象。')
    expect(describeTimelineCopy({ copied: ['期間', 'vCenter'], notCopied: [], notes: ['型の絞り込みを解除しました'] })).toBe(
      '写した: 期間・vCenter。型の絞り込みを解除しました。',
    )
  })

  it('対象を空にした理由を、タイムラインに対象が無いときと絞れないときで分ける', () => {
    const none = { ...condition, entity: '', entityMoid: null }
    expect(clearedTargetNote(none, { hadTarget: true })).toBe('タイムラインに対象がないため、対象の絞り込みを外しました')
    expect(clearedTargetNote(none, { hadTarget: false })).toBeUndefined()
    expect(clearedTargetNote(condition, { hadTarget: true })).toBe(
      'タイムラインの対象（esx-01）はこのタブでは絞れないため、対象の絞り込みを外しました',
    )
    expect(clearedTargetNote({ ...condition, entity: '' }, { hadTarget: false, reason: '今の指標では絞れない' })).toBe(
      'タイムラインの対象（host-1）は今の指標では絞れないため写していません',
    )
    // 長い名前は 18 文字までにして、知らせを 1 行に収める
    expect(clearedTargetNote({ ...condition, entity: 'a'.repeat(30) }, { hadTarget: false })).toBe(
      `タイムラインの対象（${'a'.repeat(17)}…）はこのタブでは絞れないため写していません`,
    )
  })
})
