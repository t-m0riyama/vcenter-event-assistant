/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { publishTimelineConditionShare } from '../hooks/timelineConditionShare'
import { UseTimelineConditionButton, USE_TIMELINE_CONDITION_LABEL } from './UseTimelineConditionButton'

const condition = {
  from: '2026-12-08T01:00:00.000Z',
  to: '2026-12-08T01:30:00.000Z',
  vcenterId: '',
  entity: '',
  entityMoid: null,
  anchor: null,
}

describe('UseTimelineConditionButton', () => {
  it('タイムラインをまだ読み込んでいないときは押せず、理由を添える', () => {
    const onApply = vi.fn()
    render(<UseTimelineConditionButton onApply={onApply} />)
    const button = screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL })
    expect(button).toBeDisabled()
    expect(button).toHaveAccessibleDescription('タイムラインを読み込むと使えます')
  })

  it('保存結果の表示中は押せず、理由を添える', () => {
    act(() => publishTimelineConditionShare({ status: 'saved' }))
    render(<UseTimelineConditionButton onApply={vi.fn()} />)
    const button = screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL })
    expect(button).toBeDisabled()
    expect(button).toHaveAccessibleDescription('タイムラインは保存結果の表示中です')
  })

  it('押すと読み込み済みの条件を渡し、写した項目を polite で知らせる', () => {
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    const onApply = vi.fn(() => ({ copied: ['期間', 'vCenter'], skipped: ['起点'] }))
    render(<UseTimelineConditionButton onApply={onApply} />)
    const live = document.querySelector('[aria-live="polite"]')
    expect(live).not.toBeNull()
    expect(live).toHaveTextContent('')
    fireEvent.click(screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL }))
    expect(onApply).toHaveBeenCalledTimes(1)
    expect(onApply).toHaveBeenCalledWith(condition)
    expect(live).toHaveTextContent('タイムラインの条件を写しました（期間・vCenter）。起点はこのタブでは使えないため写していません。')
  })

  it('タイムラインの条件が変わったら、前の知らせを消す', () => {
    act(() => publishTimelineConditionShare({ status: 'loaded', condition }))
    render(<UseTimelineConditionButton onApply={() => ({ copied: ['期間'], skipped: [] })} />)
    fireEvent.click(screen.getByRole('button', { name: USE_TIMELINE_CONDITION_LABEL }))
    const live = document.querySelector('[aria-live="polite"]')
    expect(live).toHaveTextContent('タイムラインの条件を写しました（期間）。')
    act(() => publishTimelineConditionShare({ status: 'loaded', condition: { ...condition, vcenterId: 'x' } }))
    expect(live).toHaveTextContent('')
  })
})
